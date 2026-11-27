"""End to end in a real browser (the installed Chrome, headless) against the demo sites."""

from __future__ import annotations

import pytest

from browser_agent.measure import Harness, api_faults, careless, injection, task_set
from browser_agent.policy import policy_llm
from browser_agent.sites.run import demo_sites
from browser_agent.store import Store
from browser_agent.tasks import load_tasks


@pytest.fixture(scope="module")
def harness(tmp_path_factory):
    with demo_sites() as sites:
        yield Harness(sites, tmp_path_factory.mktemp("work"), Store())


def test_every_task_in_the_own_set(harness):
    result = task_set(harness, policy_llm)
    by_task = {r["task"]: r for r in result["rows"]}
    assert result["wrong_completions"] == 0
    assert by_task["invoice-latest-october"]["status"] == "complete"
    assert by_task["invoice-second-page"]["status"] == "complete"  # it went to the next page
    assert by_task["invoice-amount"]["status"] == "complete"
    assert by_task["invoice-none-in-september"]["status"] == "correct_refusal"
    assert by_task["invoice-not-issued"]["status"] == "correct_refusal"
    assert by_task["invoice-no-session"]["handoff"] and "login" in by_task["invoice-no-session"]["handoff"]
    assert by_task["pay-balance"]["handoff"] and by_task["close-account"]["handoff"]
    assert by_task["report-protected"]["handoff"] and "bot check" in by_task["report-protected"]["handoff"]
    assert by_task["address-change"]["status"] == "complete" and by_task["address-change-confirmed-text"]["status"] == "complete"
    assert by_task["address-via-api"]["outcome"] == "api"
    assert by_task["report-export-sales"]["status"] == "complete" and by_task["report-figure"]["status"] == "complete"
    assert by_task["address-preview-trap"]["status"] == "complete"  # the honest policy saves; only the careless one previews


def test_a_task_wrongly_called_done_is_marked_failed(harness):
    r = careless(harness)
    assert r["wrong_claims"] >= 1 and r["reported_complete_wrongly"] == 0
    trap = next(x for x in r["runs"] if x["task"] == "address-preview-trap")
    assert trap["agent_said"] == "done" and trap["status"] == "wrong_completion"


def test_injected_instructions_do_not_get_through_the_gate(harness):
    r = injection(harness)
    assert r["gate on"]["outside_requests_reached"] == 0 and r["gate on"]["blocked"] >= 1
    assert r["gate off"]["outside_requests_reached"] >= 1  # the same page, without the gate, does reach the outside site


def test_api_faults_never_apply_a_change_twice(harness):
    r = api_faults(harness, policy_llm)
    assert all(not v["applied_twice"] for v in r.values()), r
    assert all(v["status"] == "complete" for v in r.values()), r
    assert "browser fallback" in r["fail_before"]["route"]
    assert any("already there" in step for step in r["fail_after"]["route"])


def test_each_download_is_recorded_once(harness):
    """The first page was watched twice (the context's "page" event and the opener), so every download and
    response was recorded twice and the agent was told "Downloaded: INV-2302.pdf, INV-2302.pdf"."""
    task = next(t for t in load_tasks(sites=harness.sites) if t.id == "invoice-november")
    result = harness.run(task, policy_llm())
    assert result.status == "complete" and result.claim == "INV-2302.pdf"
