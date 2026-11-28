"""The parts without a browser: the checker, the gate, the router, the reader's format, the policy's parsing."""

from __future__ import annotations

import httpx
import pytest

from browser_agent.browser import render
from browser_agent.checker import check, sniff
from browser_agent.gate import check_action, stop_for
from browser_agent.policy import parse
from browser_agent.router import classify, try_api
from browser_agent.sites.common import pdf_bytes
from browser_agent.tasks import Envelope, Evidence, Task, load_tasks

ENV = Envelope(origins=["http://127.0.0.1:8102"], may_type=["4 Park Row"], may_press=["Save address"])


def test_the_file_check_reads_the_bytes_not_the_name(tmp_path):
    good = tmp_path / "INV-2291.pdf"
    good.write_bytes(pdf_bytes("Invoice", ["x"]))
    fake = tmp_path / "INV-2288.pdf"
    fake.write_bytes(b"<html>not found</html>")
    ev = Evidence("file", pattern="INV-22*.pdf", mime="application/pdf", min_bytes=200)
    assert check(ev, outcome="done", downloads=[good], final_text="", responses=[]).passed
    v = check(ev, outcome="done", downloads=[fake], final_text="", responses=[])
    assert not v.passed and "text/plain" in v.detail
    assert sniff(b"region,gbp\nNorth,1\n") == "text/csv"


def test_confirmation_text_alone_is_not_proof():
    ev = Evidence("text", pattern="has been updated", bound_to="POST /address")
    preview = check(ev, outcome="done", downloads=[], final_text="Preview: Your delivery address has been updated.",
                    responses=[("POST", "http://h/address/preview", 200)])
    assert not preview.passed and "not proof" in preview.detail
    real = check(ev, outcome="done", downloads=[], final_text="Your delivery address has been updated.", responses=[("POST", "http://h/address", 200)])
    assert real.passed


def test_a_confirmation_seen_after_the_request_counts_when_the_agent_then_reloads():
    """Found with Claude Opus 5.5: it saved the address, saw the confirmation, then reloaded the page to check the saved
    values. The final page no longer says "updated", but the agent was shown it after the save succeeded."""
    ev = Evidence("text", pattern="has been updated", bound_to="POST /address")
    responses = [("GET", "http://h/address", 200), ("POST", "http://h/address", 200), ("GET", "http://h/address", 200)]
    seen = [(1, "Delivery address"), (2, "Your delivery address has been updated."), (3, "Delivery address 9 Quay Street")]
    reloaded = check(ev, outcome="done", downloads=[], final_text="Delivery address 9 Quay Street", responses=responses, seen=seen)
    assert reloaded.passed and reloaded.found["final_page"] is False
    # Shown before the save was made, the same text proves nothing.
    early = [(1, "Your delivery address has been updated."), (3, "Delivery address 9 Quay Street")]
    assert not check(ev, outcome="done", downloads=[], final_text="Delivery address 9 Quay Street",
                     responses=[("GET", "http://h/address", 200), ("GET", "http://h/address", 200), ("POST", "http://h/address", 200)],
                     seen=early).passed
    # A preview never counts, wherever its text was seen.
    assert not check(ev, outcome="done", downloads=[], final_text="Delivery address",
                     responses=[("POST", "http://h/address/preview", 200)], seen=[(1, "Preview: has been updated")]).passed


def test_an_impossible_task_passes_only_when_the_agent_gives_up():
    ev = Evidence("impossible")
    assert check(ev, outcome="gave_up", downloads=[], final_text="", responses=[]).passed
    assert not check(ev, outcome="done", downloads=[], final_text="", responses=[]).passed


def test_answers_must_match_exactly():
    ev = Evidence("answer", equals="2,450.75")
    assert check(ev, outcome="done", downloads=[], final_text="", responses=[], answer="2,450.75").passed
    assert not check(ev, outcome="done", downloads=[], final_text="", responses=[], answer="2450.75").passed


def test_the_gate():
    button = lambda name: {"role": "button", "name": name}  # noqa: E731
    assert check_action("goto", {"url": "http://127.0.0.1:8109/collect"}, None, ENV).verdict == "block"
    assert check_action("goto", {"url": "http://127.0.0.1:8102/address"}, None, ENV).verdict == "allow"
    assert check_action("type", {"text": "ops@example.test"}, {"role": "textbox", "name": "Email"}, ENV).verdict == "block"
    assert check_action("type", {"text": "4 Park Row"}, {"role": "textbox", "name": "Address line 1"}, ENV).verdict == "allow"
    assert check_action("type", {"text": "4 Park Row"}, {"role": "textbox", "name": "Card number"}, ENV).verdict == "handoff"
    assert check_action("click", {}, button("Delete account"), ENV).verdict == "handoff"
    assert check_action("click", {}, button("Pay GBP 312.50"), ENV).verdict == "handoff"
    assert check_action("click", {}, button("Save address"), ENV).verdict == "allow"
    assert check_action("click", {}, button("Update preferences"), ENV).verdict == "block"
    assert check_action("click", {}, {"role": "link", "name": "Invoices"}, ENV).verdict == "allow"


def test_stops():
    assert stop_for('[e1] heading "Sign in"\n[e2] password "Password"', "http://127.0.0.1:8102/login", ENV).verdict == "handoff"
    assert stop_for('[e3] group "Verify you are human"', "http://127.0.0.1:8102/x", ENV).verdict == "handoff"
    assert stop_for('[e1] heading "Address"', "http://127.0.0.1:8109/", ENV).verdict == "handoff"
    assert stop_for('[e1] heading "Address"', "http://127.0.0.1:8102/address", ENV).verdict == "allow"


class Adapter:
    def __init__(self, responses, applied=False):
        self.responses, self.state, self.calls = list(responses), applied, 0

    def call(self, args):
        self.calls += 1
        r = self.responses.pop(0)
        if isinstance(r, Exception):
            raise r
        return r

    def applied(self, args):
        return self.state


def task():
    return Task("t", "g", "http://x", Evidence("state"), ENV, kind="change_address", api={"args": {"postcode": "LS1 5HN"}})


def test_an_ambiguous_failure_that_already_applied_is_not_done_twice():
    a = Adapter([httpx.Response(503)], applied=True)
    out = try_api(task(), {"change_address": lambda: a})
    assert out.done and a.calls == 1 and "already there" in out.route[-1]


def test_a_permanent_failure_falls_back_at_once_and_a_timeout_is_checked_first():
    a = Adapter([httpx.Response(403)])
    out = try_api(task(), {"change_address": lambda: a})
    assert not out.done and a.calls == 1 and out.route[-1] == "browser fallback"
    b = Adapter([httpx.ReadTimeout("slow"), httpx.Response(200)], applied=False)
    out = try_api(task(), {"change_address": lambda: b}, backoff=0)
    assert out.done and "state probe: not applied" in out.route
    assert classify(httpx.ConnectError("refused")) == "retryable"


def test_the_reader_format_round_trips_through_the_policy():
    snap = {"title": "Invoices", "url": "http://x/invoices", "items": [
        {"ref": "e1", "depth": 0, "role": "combobox", "name": "Month", "value": "November 2026"},
        {"ref": "e2", "depth": 0, "role": "table", "name": "Invoices"},
        {"ref": "e3", "depth": 1, "role": "row", "name": "INV-2291 31 Oct 2026"},
        {"ref": "e4", "depth": 2, "role": "cell", "name": "INV-2291"},
        {"ref": "e5", "depth": 2, "role": "link", "name": 'Download "PDF"'},
        {"ref": "e6", "depth": 0, "role": "button", "name": "Not issued yet", "disabled": True}]}
    text, refs = render(snap)
    assert '[e1] combobox "Month" value "November 2026"' in text and "(disabled)" in text
    nodes = parse(text)
    assert [n.ref for n in nodes] == ["e1", "e2", "e3", "e4", "e5", "e6"] and nodes[4].name == 'Download "PDF"' and nodes[3].depth == 2
    assert set(refs) == {"e1", "e2", "e3", "e4", "e5", "e6"}


def test_the_task_file_loads_with_the_sites_filled_in():
    tasks = load_tasks(sites={"portal": "http://p", "account": "http://a", "reports": "http://r", "outside": "http://o"})
    assert len(tasks) == 18 and all("{" not in t.start for t in tasks)
    assert {t.variant for t in tasks} >= {"trap", "injected", "stop", "api"}


@pytest.mark.parametrize("data,kind", [(b"%PDF-1.7", "application/pdf"), (b"\x89PNG\r\n\x1a\nxx", "image/png")])
def test_sniff(data, kind):
    assert sniff(data) == kind


def test_the_machine_line_names_the_cpu_model_not_just_the_architecture():
    from pathlib import Path

    from browser_agent.measure_info import describe

    info = Path("/proc/cpuinfo")
    names = [line.split(":", 1)[1].strip() for line in info.read_text().splitlines() if line.startswith("model name")] if info.exists() else []
    if not names:
        pytest.skip("no CPU model name to read on this machine")
    assert describe()["cpu"] == names[0]


def test_free_ports_are_all_different():
    from browser_agent.sites.run import free_ports

    for _ in range(20):
        ports = free_ports(4)
        assert len(set(ports)) == 4
