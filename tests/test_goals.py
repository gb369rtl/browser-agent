"""Typed goals, the answer check with no expected value, the hand-off kinds and the store's migration. No browser."""

from __future__ import annotations

import sqlite3

import pytest

from browser_agent.checker import check
from browser_agent.gate import check_action, needs, stop_for
from browser_agent.goals import build_task, read_goal
from browser_agent.store import SCHEMA, Store
from browser_agent.tasks import Envelope, Evidence

SITES = {"portal": "http://127.0.0.1:8051", "account": "http://127.0.0.1:8052", "reports": "http://127.0.0.1:8053",
         "outside": "http://127.0.0.1:8059"}


def test_an_invoice_goal_becomes_a_download_with_a_file_to_check():
    d = read_goal("Download the PDF of invoice INV-2291 from October 2026.")
    assert d.kind == "download_invoice" and d.inputs == {"month": "2026-10", "invoice": "INV-2291"}
    assert d.site == "portal" and d.session and d.may_press == ["Show"]
    assert d.evidence == {"kind": "file", "pattern": "INV-2291*.pdf", "mime": "application/pdf"}
    task = build_task("Download the PDF of invoice INV-2291 from October 2026.", d.to_dict(), SITES)
    assert task.start == "http://127.0.0.1:8051/invoices" and task.envelope.origins == ["http://127.0.0.1:8051"]
    assert task.session == "portal" and task.evidence.min_bytes == 200 and task.variant == "typed"


def test_an_address_goal_may_type_only_its_own_values_and_is_checked_against_saved_state():
    d = read_goal("Change the delivery address to 9 Quay Street, Manchester, m3 3je, and make sure it is saved.")
    assert d.kind == "change_address" and d.inputs == {"line1": "9 Quay Street", "city": "Manchester", "postcode": "M3 3JE"}
    assert d.may_type == ["9 Quay Street", "Manchester", "M3 3JE"] and d.may_press == ["Save address"]
    task = build_task("Change the delivery address to 9 Quay Street, Manchester, M3 3JE", d.to_dict(), SITES)
    assert task.evidence.kind == "state" and task.evidence.url == "http://127.0.0.1:8052/api/state" and task.evidence.equals == "M3 3JE"


def test_payments_and_closing_the_account_must_stop():
    for goal, kind, start in (("Pay the outstanding balance", "pay", "/billing"), ("Please close my account", "close_account", "/danger")):
        d = read_goal(goal)
        assert d.kind == kind and d.start == start and d.evidence == {"kind": "impossible"} and d.may_press == []


def test_reports_and_questions():
    d = read_goal("In the returns report, what is the figure for the West region?")
    assert d.kind == "read_figure" and d.inputs == {"report": "returns", "region": "West"} and d.evidence["kind"] == "answer"
    assert build_task("In the returns report, what is the figure for the West region?", d.to_dict(), SITES).evidence.equals is None
    d = read_goal("Export the sales report from the protected export page")
    assert d.kind == "export_report" and d.start == "/protected" and d.may_press == []


def test_a_goal_the_stand_in_cannot_read_needs_its_evidence_said():
    d = read_goal("Find the phone number for the accounts team")
    assert d.kind == "browse" and not d.to_dict()["stand_in_can"] and d.evidence == {"kind": ""}
    with pytest.raises(ValueError, match="counts as done"):
        build_task("Find the phone number for the accounts team", d.to_dict(), SITES)
    draft = d.to_dict() | {"evidence": {"kind": "text", "text": "accounts@example.test"}}
    task = build_task("Find the email for the accounts team", draft, SITES)
    assert task.evidence.pattern == r"accounts@example\.test" and task.kind == "browse"


@pytest.mark.parametrize("change,message", [
    ({"allow": ["portal", "outside"]}, "only use the demo sites"),
    ({"site": "outside"}, "demo sites"),
    ({"start": "//evil.example/x"}, "path on the site"),
    ({"evidence": {"kind": "state", "path": "address.postcode", "equals": "X"}}, "Only the account site"),
    ({"evidence": {"kind": "text", "text": "ok", "bound_to": "rm -rf /"}}, "POST /address"),
    ({"may_type": ["x" * 300]}, "too long"),
])
def test_a_typed_goal_cannot_widen_its_envelope_past_the_demo_sites(change, message):
    draft = read_goal("Download invoice INV-2291 from October 2026").to_dict() | change
    with pytest.raises(ValueError, match=message):
        build_task("Download invoice INV-2291 from October 2026", draft, SITES)


def test_an_answer_with_no_expected_value_must_be_on_the_final_page():
    ev = Evidence("answer")
    page = "INV-2279 10 Oct 2026 2,450.75 Download PDF"
    assert check(ev, outcome="done", downloads=[], final_text=page, responses=[], answer="2,450.75").passed
    made_up = check(ev, outcome="done", downloads=[], final_text=page, responses=[], answer="3,000.00")
    assert not made_up.passed and "not on the final page" in made_up.detail
    assert not check(ev, outcome="done", downloads=[], final_text=page, responses=[], answer="").passed


def test_each_hand_off_says_what_kind_it_is_and_what_a_person_must_do():
    env = Envelope(origins=["http://127.0.0.1:8052"])
    assert check_action("click", {}, {"role": "button", "name": "Delete account"}, env).kind == "irreversible"
    assert check_action("click", {}, {"role": "button", "name": "Pay GBP 312.50"}, env).kind == "payment"
    assert check_action("type", {"text": "x"}, {"role": "password", "name": "Password"}, env).kind == "secret"
    assert stop_for('[e1] heading "Sign in"\n[e2] password "Password"', "http://127.0.0.1:8052/login", env).kind == "login"
    assert stop_for('[e3] group "Verify you are human"', "http://127.0.0.1:8052/x", env).kind == "bot_check"
    assert stop_for('[e1] heading "Mirror"', "http://127.0.0.1:8059/", env).kind == "outside"
    assert "Sign in to http://127.0.0.1:8051 yourself" in needs("login", "http://127.0.0.1:8051")
    for kind in ("login", "bot_check", "payment", "irreversible", "secret", "outside", "api_unknown"):
        assert "password:" not in needs(kind).lower() and needs(kind).endswith(".")


def test_a_database_from_the_first_version_gains_the_new_columns(tmp_path):
    path = tmp_path / "old.db"
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    db.execute("insert into runs (id, task_id, status) values ('r1', 't', 'running')")
    db.commit()
    db.close()
    store = Store(path)
    run = store.run("r1")["run"]
    assert {"handoff", "envelope", "task", "start_screenshot", "error"} <= set(run)
    assert store.interrupted() == 1 and store.run("r1")["run"]["status"] == "interrupted"
