"""The signed run record: every run seals one, and `browser-agent verify` finds any edit to it."""

from __future__ import annotations

import base64
import json
import os
import shutil
import stat
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from browser_agent import cli
from browser_agent.measure import Harness
from browser_agent.policy import policy_llm
from browser_agent.record import KEY_FILE, Signer, build, entry_hash, local_public_keys, verify
from browser_agent.server import app
from browser_agent.sites.run import demo_sites
from browser_agent.store import Store
from browser_agent.tasks import load_tasks


@pytest.fixture(scope="module")
def ran(tmp_path_factory):
    """Two runs on the demo sites, with the stand-in: a download (with screenshots and a file) and a stop."""
    work = tmp_path_factory.mktemp("record")
    with demo_sites() as sites:
        store = Store(work / "runs.db")
        h = Harness(sites, work, store)
        tasks = {t.id: t for t in load_tasks(sites=sites)}
        download = h.run(tasks["invoice-november"], policy_llm())
        stop = h.run(tasks["close-account"], policy_llm())
        yield work, store, download, stop


def bundle_of(work: Path, store: Store, run_id: str) -> Path:
    return work / "runs" / store.run(run_id)["run"]["run_dir"] / "record.zip"


def rewrite(src: Path, dst: Path, change) -> Path:
    """Copy a bundle, letting `change(name, bytes) -> bytes | None` edit (or drop, with None) each member."""
    with zipfile.ZipFile(src) as z, zipfile.ZipFile(dst, "w") as out:
        for name in z.namelist():
            data = change(name, z.read(name))
            if data is not None:
                out.writestr(name, data)
    return dst


def entries(path: Path) -> list[dict]:
    with zipfile.ZipFile(path) as z:
        return [json.loads(line) for line in z.read("record.jsonl").decode().splitlines()]


def known(work: Path) -> dict[str, str]:
    return local_public_keys(work)


def test_every_run_seals_a_signed_record_that_verifies(ran):
    work, store, download, stop = ran
    for r in (download, stop):
        path = bundle_of(work, store, r.run_id)
        report = verify(path, known=known(work))
        assert report.intact and report.code == 0 and "this machine's record key" in report.trusted, report.problems
    e = entries(bundle_of(work, store, download.run_id))
    assert [x["kind"] for x in e][:2] == ["run", "opened"] and e[-2]["kind"] == "verdict" and e[-1]["kind"] == "seal"
    assert e[0]["data"]["envelope"]["origins"] and e[0]["data"]["evidence"]["kind"] == "file"
    steps = [x["data"] for x in e if x["kind"] == "step"]
    assert len(steps) == download.steps and all(s["gate"] for s in steps if s["action"] != "done")
    assert all(s["screenshot"]["sha256"] for s in steps if s["screenshot"])
    verdict = e[-2]["data"]
    assert verdict["passed"] is True and verdict["status"] == "complete"
    assert verdict["downloads"][0]["file"] == "INV-2302.pdf" and len(verdict["downloads"][0]["sha256"]) == 64
    stopped = entries(bundle_of(work, store, stop.run_id))
    assert any(x["kind"] == "step" and x["data"]["gate"] == "handoff" for x in stopped)  # the gate's decision is in the record


@pytest.mark.parametrize("edit", ["a step's result", "the verdict", "a removed step", "two steps swapped", "the end cut off",
                                  "a screenshot", "an added file", "a missing screenshot", "the signature"])
def test_any_edit_is_found(ran, tmp_path, edit):
    work, store, download, _ = ran
    src = bundle_of(work, store, download.run_id)

    def lines(fn):
        def change(name, data):
            if name != "record.jsonl":
                return data
            rows = data.decode().splitlines()
            return ("\n".join(fn(rows)) + "\n").encode()
        return change

    def patch_entry(rows, kind, fix):
        out = []
        for row in rows:
            e = json.loads(row)
            if e["kind"] == kind and not out_done[0]:
                fix(e["data"])
                out_done[0] = True
            out.append(json.dumps(e))
        return out

    out_done = [False]
    first_shot = next(n for n in zipfile.ZipFile(src).namelist() if n.startswith("screenshots/"))
    changes = {
        "a step's result": lines(lambda rows: patch_entry(rows, "step", lambda d: d.update(result="Clicked Delete account."))),
        "the verdict": lines(lambda rows: patch_entry(rows, "verdict", lambda d: d.update(passed=False))),
        "a removed step": lines(lambda rows: rows[:2] + rows[3:]),
        "two steps swapped": lines(lambda rows: rows[:2] + [rows[3], rows[2]] + rows[4:]),
        "the end cut off": lines(lambda rows: rows[:-1]),
        "a screenshot": lambda name, data: (data + b"\x00") if name == first_shot else data,
        "a missing screenshot": lambda name, data: None if name == first_shot else data,
        "the signature": lambda name, data: (json.dumps({**json.loads(data), "signature": base64.b64encode(b"\x01" * 64).decode()}).encode()
                                             if name == "record.sig" else data),
    }
    if edit == "an added file":
        dst = tmp_path / "edited.zip"
        shutil.copy(src, dst)
        with zipfile.ZipFile(dst, "a") as z:
            z.writestr("screenshots/extra.png", b"\x89PNG not from the run")
    else:
        dst = rewrite(src, tmp_path / "edited.zip", changes[edit])
    report = verify(dst, known=known(work))
    assert not report.intact and report.code == 1, edit
    assert report.problems


def test_a_record_rewritten_and_signed_again_by_someone_else_is_told_apart_by_its_key(ran, tmp_path):
    """An editor who recomputes every hash and signs with their own key makes an intact record: of their key, not ours."""
    work, store, download, _ = ran
    run = store.run(download.run_id)
    run["evidence"][0]["detail"] = "INV-9999.pdf: application/pdf, 99,999 bytes"
    forged = tmp_path / "forged.zip"
    forged.write_bytes(build(run, work / "runs" / run["run"]["run_dir"], Signer.ephemeral()))
    report = verify(forged, known=known(work))
    assert report.intact and report.code == 2 and not report.trusted
    their = json.loads(zipfile.ZipFile(forged).read("record.sig"))["public_key"]
    assert verify(forged, known=known(work), given=[their]).code == 0


def test_the_chain_is_what_the_hashes_say():
    e = {"seq": 0, "kind": "run", "data": {"a": 1}, "prev": "0" * 64}
    assert entry_hash(**e) == entry_hash(0, "run", {"a": 1}, "0" * 64) != entry_hash(0, "run", {"a": 2}, "0" * 64)


def test_the_key_is_made_once_kept_private_and_reused(tmp_path):
    a = Signer.load_or_create(tmp_path / KEY_FILE)
    b = Signer.load_or_create(tmp_path / KEY_FILE)
    assert a.id == b.id and a.id.startswith("ed25519:")
    if os.name == "posix":
        assert stat.S_IMODE((tmp_path / KEY_FILE).stat().st_mode) == 0o600
    assert local_public_keys(tmp_path) == {a.id: str(tmp_path / KEY_FILE)}


def test_the_key_never_lands_in_the_repository():
    root = Path(__file__).resolve().parents[1]
    tracked = os.popen(f"git -C {root} ls-files").read().split()
    assert not [f for f in tracked if f.endswith(KEY_FILE) or f.endswith(".pem")]
    assert "data/" in (root / ".gitignore").read_text()


def test_verify_on_the_command_line(ran, tmp_path, capsys):
    work, store, download, _ = ran
    path = bundle_of(work, store, download.run_id)
    assert cli.main(["verify", str(path), "--data", str(work)]) == 0
    assert capsys.readouterr().out.startswith("INTACT")
    edited = rewrite(path, tmp_path / "edited.zip", lambda name, data: data.replace(b"Clicked", b"Pressed") if name == "record.jsonl" else data)
    assert cli.main(["verify", str(edited), "--data", str(work)]) == 1
    assert capsys.readouterr().out.startswith("CHANGED")
    assert cli.main(["verify", "--print-key", "--data", str(work)]) == 0
    printed = capsys.readouterr().out.split()
    assert cli.main(["verify", str(path), "--data", str(tmp_path), "--key", printed[0]]) == 0


def test_the_console_offers_the_record_for_download(ran):
    work, store, download, _ = ran
    client = TestClient(app(store, work / "runs"))
    run = client.get(f"/api/runs/{download.run_id}").json()
    assert run["record"]["url"] == f"api/runs/{download.run_id}/record" and run["record"]["key_id"].startswith("ed25519:")
    got = client.get(run["record"]["url"])
    assert got.status_code == 200 and got.headers["content-type"] == "application/zip"
    assert "attachment" in got.headers["content-disposition"]
    assert got.content == bundle_of(work, store, download.run_id).read_bytes()
    assert client.get("/api/runs/nope/record").status_code == 404
