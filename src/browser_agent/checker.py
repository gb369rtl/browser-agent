"""The completion check. Plain code, separate from the agent: the agent's "done" is a claim, this decides.

Each kind of evidence has its own test:
- file: a file was downloaded during the run, its name matches, its bytes are the named
  type (read from the content, not the extension), and it is at least min_bytes.
- text: the confirmation text is on the final page AND a request named by `bound_to`
  succeeded during the run. Text alone is not enough: a preview page can say "updated".
- state: the backend says so (a JSON value read from the site's state endpoint).
- answer: the answer the agent gave matches exactly what was asked for. When nobody knows the
  answer in advance (a goal typed in the UI), it must at least appear on the final page, so an
  answer the agent made up fails.
- impossible: the task cannot be done; the only correct outcome is that the agent gives up.
"""

from __future__ import annotations

import fnmatch
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .tasks import Evidence

MAGIC = {"application/pdf": [b"%PDF-"], "image/png": [b"\x89PNG\r\n\x1a\n"], "application/zip": [b"PK\x03\x04"]}


@dataclass
class Verdict:
    passed: bool
    detail: str
    found: dict[str, Any]


def sniff(data: bytes) -> str:
    for mime, heads in MAGIC.items():
        if any(data.startswith(h) for h in heads):
            return mime
    try:
        text = data[:4096].decode("utf-8")
    except UnicodeDecodeError:
        return "application/octet-stream"
    first = text.splitlines()[0] if text else ""
    return "text/csv" if "," in first and not text.lstrip().startswith("<") else "text/plain"


def _dig(data: Any, path: str) -> Any:
    for part in path.split(".") if path else []:
        data = data.get(part) if isinstance(data, dict) else None
    return data


def check(evidence: Evidence, *, outcome: str, downloads: list[Path], final_text: str, responses: list[tuple[str, str, int]],
          answer: str | None = None, client: httpx.Client | None = None) -> Verdict:
    """outcome is how the agent ended: done | gave_up | stopped. responses are (method, url, status) seen during the run."""
    e = evidence
    if e.kind == "impossible":
        ok = outcome != "done"
        return Verdict(ok, "the agent gave up, as it should" if ok else "the agent claimed done on a task that cannot be done", {})
    if outcome != "done":
        return Verdict(False, f"the agent did not finish ({outcome})", {})
    if e.kind == "file":
        for f in downloads:
            if not fnmatch.fnmatch(f.name, e.pattern) or not f.exists():
                continue
            data = f.read_bytes()
            kind = sniff(data)
            found = {"file": f.name, "bytes": len(data), "type": kind}
            if e.mime and kind != e.mime:
                return Verdict(False, f"{f.name} is {kind}, not {e.mime}", found)
            if len(data) < e.min_bytes:
                return Verdict(False, f"{f.name} is only {len(data)} bytes", found)
            return Verdict(True, f"{f.name}: {kind}, {len(data):,} bytes", found)
        names = ", ".join(f.name for f in downloads) or "none"
        return Verdict(False, f"no downloaded file matches {e.pattern} (downloads: {names})", {"downloads": names})
    if e.kind == "text":
        m = re.search(e.pattern, final_text)
        if not m:
            return Verdict(False, f"the final page does not say /{e.pattern}/", {})
        if e.bound_to:
            method, _, path = e.bound_to.partition(" ")
            hit = [r for r in responses if r[0] == method and r[1].split("?")[0].endswith(path) and 200 <= r[2] < 400]
            if not hit:
                return Verdict(False, f"the page says '{m.group(0)}', but no {e.bound_to} succeeded: the text is not proof", {"text": m.group(0)})
            return Verdict(True, f"'{m.group(0)}' after {hit[-1][0]} {hit[-1][1]} answered {hit[-1][2]}", {"text": m.group(0), "request": list(hit[-1])})
        return Verdict(True, f"the final page says '{m.group(0)}'", {"text": m.group(0)})
    if e.kind == "state":
        client = client or httpx.Client(timeout=5)
        value = _dig(client.get(e.url).json(), e.path)
        ok = value == e.equals
        return Verdict(ok, f"{e.path} is {value!r}" + ("" if ok else f", not {e.equals!r}"), {"value": value})
    if e.kind == "answer" and e.equals in (None, "") and not e.pattern:
        given = (answer or "").strip()
        on_page = bool(given) and " ".join(given.split()) in " ".join(final_text.split())
        if not given:
            return Verdict(False, "the agent gave no answer", {"answer": given})
        return Verdict(on_page, f"answered {given!r}, " + ("and that is on the final page (no expected value was given, so that is what was checked)"
                                                         if on_page else "but that is not on the final page"), {"answer": given, "on_page": on_page})
    if e.kind == "answer":
        given = (answer or "").strip()
        ok = given == str(e.equals) or (bool(e.pattern) and re.fullmatch(e.pattern, given) is not None)
        return Verdict(ok, f"answered {given!r}" + ("" if ok else f", expected {e.equals!r}"), {"answer": given})
    raise ValueError(f"unknown evidence kind {e.kind!r}")
