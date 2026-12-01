"""The run record: a tamper-evident, signed bundle of what a run did, and `browser-agent verify` to check one.

A step log in an application's own database is self-attested: the process that acted also wrote the only record, and
anyone with the file can change it afterwards. So when a run ends (an agent run, an MCP task, a recipe replay), its
record is sealed into `record.zip` in the run's folder:

- `record.jsonl`: one entry per line: the run (the task, its envelope and evidence, who drove it, the signing key),
  the first page, every step (the action, the gate's decision and why, the sites the network guard refused, the exact
  page text the driver was shown and the SHA-256 of its screenshot), the checker's verdict (with the SHA-256 of every
  downloaded file), and a seal. Each entry carries the SHA-256 of the one before it, so changing, removing or
  reordering any entry breaks every hash after it.
- `record.sig`: an Ed25519 signature over the last entry's hash, with the public key.
- `screenshots/`: the screenshots the steps name, so their hashes can be checked.

The signing key is made on first use and kept with the user's data (`record-key.pem`, readable by its owner only),
never in the repository and never a model provider's key. The hosted version signs with a key that lives in memory for
as long as the server runs, and shows its public half on its page.

`verify` recomputes the chain, checks the signature and every included file, and says whose key signed it: this
machine's, a key given with --key, or an unknown one (a bundle edited and signed again by someone else is intact under
their key, so the key is what tells the difference).
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import os
import time
import zipfile
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

FORMAT = "browser-agent run record 1"
KEY_FILE = "record-key.pem"
BUNDLE = "record.zip"
GENESIS = "0" * 64
log = logging.getLogger("browser_agent.record")


# ---- the signing key ------------------------------------------------------------------------------------------------
def key_id(public_raw: bytes) -> str:
    return "ed25519:" + hashlib.sha256(public_raw).hexdigest()[:16]


class Signer:
    """An Ed25519 key that signs run records."""

    def __init__(self, private: Ed25519PrivateKey, path: Path | None = None):
        self._private, self.path = private, path

    @classmethod
    def load_or_create(cls, path: Path) -> Signer:
        """The key in this file, made (readable by its owner only) the first time."""
        path = Path(path)
        if path.exists():
            key = serialization.load_pem_private_key(path.read_bytes(), password=None)
            if not isinstance(key, Ed25519PrivateKey):
                raise ValueError(f"{path} is not an Ed25519 key")
            return cls(key, path)
        path.parent.mkdir(parents=True, exist_ok=True)
        key = Ed25519PrivateKey.generate()
        pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption())
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(pem)
        return cls(key, path)

    @classmethod
    def ephemeral(cls) -> Signer:
        """A key held in memory only (the hosted version: nothing of a server's is kept past its restart)."""
        return cls(Ed25519PrivateKey.generate())

    @property
    def public_raw(self) -> bytes:
        return self._private.public_key().public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)

    @property
    def public_b64(self) -> str:
        return base64.b64encode(self.public_raw).decode()

    @property
    def id(self) -> str:
        return key_id(self.public_raw)

    def sign(self, data: bytes) -> bytes:
        return self._private.sign(data)


def local_public_keys(*folders: Path) -> dict[str, str]:
    """The record keys on this machine, in these data folders: key id -> where."""
    found = {}
    for folder in folders:
        path = Path(folder) / KEY_FILE
        if path.is_file():
            try:
                found[Signer.load_or_create(path).id] = str(path)
            except (ValueError, OSError):
                continue
    return found


# ---- the chain ------------------------------------------------------------------------------------------------------
def canonical(value: Any) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False, default=str).encode()


def entry_hash(seq: int, kind: str, data: Any, prev: str) -> str:
    return hashlib.sha256(canonical({"seq": seq, "kind": kind, "data": data, "prev": prev})).hexdigest()


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _json(value: Any) -> Any:
    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value


def _page(text: str | None) -> dict[str, Any] | None:
    return None if text is None else {"sha256": hashlib.sha256(text.encode()).hexdigest(), "text": text}


class Chain:
    def __init__(self) -> None:
        self.lines: list[str] = []
        self.prev = GENESIS

    def add(self, kind: str, data: Any) -> None:
        seq = len(self.lines)
        h = entry_hash(seq, kind, data, self.prev)
        self.lines.append(json.dumps({"seq": seq, "kind": kind, "data": data, "prev": self.prev, "hash": h}, sort_keys=True,
                                     ensure_ascii=False, default=str))
        self.prev = h


def build(run: dict[str, Any], run_dir: Path | None, signer: Signer, *, version: str = "") -> bytes:
    """A run as the store returns it (store.run), sealed into the bytes of record.zip."""
    head, steps, evidence = run["run"], run["steps"], run["evidence"]
    run_dir = Path(run_dir) if run_dir else None
    files: dict[str, Path] = {}

    def shot(path: str | None) -> dict[str, Any] | None:
        """A screenshot named by a step ("<run_dir>/step-01.png"), with its hash, and the file to include."""
        if not path:
            return None
        name = Path(path).name
        f = run_dir / name if run_dir else None
        if f is None or not f.is_file():
            return {"file": None, "name": name, "sha256": None, "note": "not on disk when the record was sealed"}
        files[f"screenshots/{name}"] = f
        return {"file": f"screenshots/{name}", "sha256": sha256_file(f)}

    chain = Chain()
    chain.add("run", {"format": FORMAT, "tool": f"browser-agent {version}".strip(), "run_id": head["id"], "task": _json(head.get("task")),
                      "goal": head.get("goal"), "envelope": _json(head.get("envelope")), "evidence": _json(head.get("evidence")),
                      "driver": head.get("model"), "source": head.get("source"), "started": head.get("started"),
                      "route": _json(head.get("route")), "cap_usd": head.get("cap_usd"),
                      "signer": {"algorithm": "Ed25519", "key_id": signer.id, "public_key": signer.public_b64}})
    chain.add("opened", {"url": head.get("start_url"), "page": _page(head.get("start_snapshot")),
                         "screenshot": shot(head.get("start_screenshot")), "refused": _json(head.get("start_refused"))})
    for s in steps:
        chain.add("step", {"n": s["n"], "action": s["action"], "ref": s.get("ref"), "args": _json(s.get("args")), "target": _json(s.get("target")),
                           "url": s.get("url"), "gate": s.get("gate"), "gate_reason": s.get("guard"), "refused": _json(s.get("refused")),
                           "result": s.get("result"), "page_hash": s.get("page_hash"), "page": _page(s.get("snapshot")),
                           "screenshot": shot(s.get("screenshot")), "ms": s.get("ms"),
                           "tokens": [s.get("input_tokens"), s.get("output_tokens")]})
    downloads = []
    if run_dir and (run_dir / "downloads").is_dir():
        downloads = [{"file": f.name, "bytes": f.stat().st_size, "sha256": sha256_file(f)} for f in sorted((run_dir / "downloads").iterdir())
                     if f.is_file()]
    ev = evidence[-1] if evidence else None
    chain.add("verdict", {"status": head.get("status"), "outcome": head.get("outcome"), "claim": head.get("claim"),
                          "checked": ev is not None, "passed": bool(ev["passed"]) if ev else None, "detail": ev["detail"] if ev else None,
                          "found": _json(ev["found"]) if ev else None, "handoff": _json(head.get("handoff")), "error": head.get("error"),
                          "ended": head.get("ended"), "tokens": [head.get("tokens_in"), head.get("tokens_out")],
                          "cost_usd": head.get("cost_usd"), "downloads": downloads})
    chain.add("seal", {"entries": len(chain.lines) + 1, "sealed_at": time.time()})
    sig = {"algorithm": "Ed25519", "key_id": signer.id, "public_key": signer.public_b64, "signed": chain.prev,
           "signature": base64.b64encode(signer.sign(chain.prev.encode())).decode()}
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_STORED) as z:  # stored, not compressed: the text stays readable as it is
        z.writestr("record.jsonl", "\n".join(chain.lines) + "\n")
        z.writestr("record.sig", json.dumps(sig, indent=2) + "\n")
        z.writestr("README.txt", f"A browser-agent run record ({FORMAT}).\nCheck it with:  browser-agent verify {BUNDLE}\n"
                                 "record.jsonl is a hash chain of the run's entries; record.sig is an Ed25519 signature over the last hash.\n")
        for name, f in files.items():
            z.write(f, name)
    return out.getvalue()


class Recorder:
    """Seals a run's record when it ends. Set on a Store as `store.recorder`; agent._finish calls it."""

    def __init__(self, store: Any, runs: Path, signer: Signer):
        self.store, self.runs, self.signer = store, Path(runs), signer

    def path(self, run_id: str) -> Path | None:
        try:
            head = self.store.run(run_id)["run"]
        except KeyError:
            return None
        folder = head.get("run_dir") or f"{run_id}-{head.get('task_id', 'task')}"[:96]
        return self.runs / folder / BUNDLE

    def __call__(self, run_id: str) -> Path | None:
        try:
            from importlib.metadata import version

            run = self.store.run(run_id)
            target = self.path(run_id)
            assert target is not None
            target.parent.mkdir(parents=True, exist_ok=True)
            data = build(run, target.parent if run["run"].get("run_dir") else None, self.signer, version=version("browser-agent"))
            tmp = target.with_suffix(".tmp")
            tmp.write_bytes(data)
            os.replace(tmp, target)
            return target
        except Exception as exc:  # a record that could not be written must not break the run; say so in the log
            log.error("the run record of %s could not be sealed: %s", run_id, exc)
            return None


# ---- verifying --------------------------------------------------------------------------------------------------------
@dataclass
class Report:
    intact: bool = True
    problems: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    key_id: str = ""
    trusted: str = ""  # whose key: "this machine (<path>)", "the key given", or "" when unknown
    entries: int = 0

    def fail(self, why: str) -> None:
        self.intact = False
        self.problems.append(why)

    @property
    def code(self) -> int:
        """0 intact and signed by a known key; 1 changed or broken; 2 intact, but signed by a key nobody vouched for."""
        return 1 if not self.intact else (0 if self.trusted else 2)


def read_key(value: str) -> bytes:
    """A public key given to --key: base64 of the 32 raw bytes, the key id, or a file holding either (or a PEM key)."""
    p = Path(value)
    text = p.read_text().strip() if p.is_file() else value.strip()
    if "BEGIN" in text:
        key = serialization.load_pem_public_key(text.encode()) if "PUBLIC" in text else serialization.load_pem_private_key(text.encode(), None).public_key()
        return key.public_bytes(serialization.Encoding.Raw, serialization.PublicFormat.Raw)
    return base64.b64decode(text)


def verify(bundle: Path, *, known: dict[str, str] | None = None, given: list[str] | None = None) -> Report:
    """Check a record. known: this machine's key ids (key id -> where it is); given: public keys the person vouches for."""
    r = Report()
    try:
        z = zipfile.ZipFile(bundle)
    except (OSError, zipfile.BadZipFile) as exc:
        r.fail(f"it is not a record bundle (a zip file): {exc}")
        return r
    with z:
        names = set(z.namelist())
        for need in ("record.jsonl", "record.sig"):
            if need not in names:
                r.fail(f"{need} is missing")
        if not r.intact:
            return r
        prev, last, signer_key, shots_named = GENESIS, None, None, {}
        lines = z.read("record.jsonl").decode().splitlines()
        for i, line in enumerate(lines):
            try:
                e = json.loads(line)
                seq, kind, data, at_prev, h = e["seq"], e["kind"], e["data"], e["prev"], e["hash"]
            except (ValueError, KeyError, TypeError):
                r.fail(f"line {i + 1} of record.jsonl is not an entry")
                return r
            what = f"entry {i} ({kind}{' ' + str(data.get('n')) if kind == 'step' and isinstance(data, dict) else ''})"
            if seq != i:
                r.fail(f"{what} is numbered {seq}: entries were removed or reordered")
            if at_prev != prev:
                r.fail(f"{what} does not follow the entry before it: an entry before it was changed, removed or reordered")
            if entry_hash(seq, kind, data, at_prev) != h:
                r.fail(f"{what} was changed after it was recorded: its content does not match its hash")
            if i == 0:
                if kind != "run" or data.get("format") != FORMAT:
                    r.fail("the first entry is not a run header of this format")
                signer_key = (data.get("signer") or {}).get("public_key")
            for part in ("screenshot",):
                ref = data.get(part) if isinstance(data, dict) else None
                if isinstance(ref, dict) and ref.get("file"):
                    shots_named[ref["file"]] = (ref.get("sha256"), what)
            prev, last = h, (kind, data)
        r.entries = len(lines)
        if last is None or last[0] != "seal":
            r.fail("the record does not end with its seal: entries were cut off the end")
        elif last[1].get("entries") != len(lines):
            r.fail(f"the seal counts {last[1].get('entries')} entries, and there are {len(lines)}")
        try:
            sig = json.loads(z.read("record.sig"))
            public = base64.b64decode(sig["public_key"])
            r.key_id = key_id(public)
            if sig["public_key"] != signer_key:
                r.fail("record.sig names a different key from the one in the record's first entry")
            if sig["signed"] != prev:
                r.fail("the signature is over a different last entry: the record was changed after it was signed")
            Ed25519PublicKey.from_public_bytes(public).verify(base64.b64decode(sig["signature"]), sig["signed"].encode())
        except InvalidSignature:
            r.fail("the signature does not match: the record was changed after it was signed, or signed with another key")
        except (ValueError, KeyError, TypeError) as exc:
            r.fail(f"record.sig cannot be read: {exc}")
        for name, (digest, what) in shots_named.items():
            if name not in names:
                r.fail(f"{name}, named by {what}, is missing from the bundle")
            elif hashlib.sha256(z.read(name)).hexdigest() != digest:
                r.fail(f"{name} was changed: it does not match the hash {what} recorded")
        extra = sorted(names - set(shots_named) - {"record.jsonl", "record.sig", "README.txt"})
        for name in extra:
            r.fail(f"{name} is in the bundle but no entry names it: a file was added")
    trusted = dict(known or {})
    for g in given or []:
        try:
            trusted[key_id(read_key(g))] = "the key given with --key"
        except (ValueError, OSError) as exc:
            r.notes.append(f"--key {g!r} could not be read: {exc}")
    if r.key_id in trusted:
        where = trusted[r.key_id]
        r.trusted = where if where.startswith("the key given") else f"this machine's record key ({where})"
    return r


def say(r: Report, bundle: Path) -> str:
    if not r.intact:
        return "\n".join([f"CHANGED: {bundle} is not the record that was sealed.", *(f"  - {p}" for p in r.problems), *r.notes])
    lines = [f"INTACT: {bundle}: {r.entries} entries, the hash chain is unbroken, every included screenshot matches, and the "
             f"Ed25519 signature is valid (key {r.key_id})."]
    if r.trusted:
        lines.append(f"Signed by {r.trusted}.")
    else:
        lines.append("Signed by a key that is not this machine's and was not given with --key. The signature shows the record is "
                     "unchanged since that key signed it, not who holds the key: compare the key id with the one the signer "
                     "published, or pass their key with --key.")
    return "\n".join([*lines, *r.notes])
