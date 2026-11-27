"""The console's API end to end: real demo sites, a real headless browser, the stand-in as the agent."""

from __future__ import annotations

import json
import time

import pytest
from fastapi.testclient import TestClient

from browser_agent import runner as runner_module
from browser_agent.llm import ScriptedLLM
from browser_agent.measure import Harness
from browser_agent.policy import policy_llm
from browser_agent.runner import Runner
from browser_agent.server import app
from browser_agent.sites.run import demo_sites
from browser_agent.store import Store
from browser_agent.tasks import load_tasks

KEYS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "LLM_MODEL")


@pytest.fixture(autouse=True)
def no_keys(monkeypatch):
    for k in KEYS:
        monkeypatch.delenv(k, raising=False)


@pytest.fixture(scope="module")
def console(tmp_path_factory):
    work = tmp_path_factory.mktemp("console")
    with demo_sites() as sites:
        store = Store(work / "runs.db")
        harness = Harness(sites, work, store)
        runner = Runner(harness, store)
        with TestClient(app(store, work / "runs", runner)) as client:
            yield client, runner, harness
        runner.close()


def follow(client: TestClient, run_id: str) -> list[tuple[str, dict]]:
    """Read a run's event stream to the end."""
    events, kind = [], None
    with client.stream("GET", f"/api/runs/{run_id}/events") as r:
        assert r.status_code == 200 and r.headers["content-type"].startswith("text/event-stream")
        for line in r.iter_lines():
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: "):
                events.append((kind, json.loads(line[6:])))
    return events


def start(client: TestClient, **body) -> str:
    r = client.post("/api/runs", json=body)
    assert r.status_code == 202, r.text
    return r.json()["id"]


def test_health_and_configuration_say_the_stand_in_is_in_use(console):
    client, _, _ = console
    h = client.get("/healthz").json()
    assert h["status"] == "ok" and h["can_start"] and h["agent"] == "Rule-based stand-in" and set(h["sites"]) >= {"portal", "account"}
    c = client.get("/api/config").json()
    assert c["default_agent"] == "rules" and not any(a["available"] for a in c["agents"] if a["kind"] == "model")
    assert len(client.get("/api/tasks").json()) == 18


def test_a_key_in_the_environment_offers_its_provider_without_showing_the_key(console, monkeypatch):
    client, _, _ = console
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-test-value-never-shown")
    text = client.get("/api/config").text
    c = json.loads(text)
    assert c["default_agent"] == "anthropic:claude-opus-5-5" and "sk-ant-test-value-never-shown" not in text
    assert next(a for a in c["agents"] if a["id"] == "anthropic")["available"]
    assert "never-shown" not in client.get("/healthz").text


def test_a_provider_without_a_key_is_refused_with_a_sentence(console):
    client, _, _ = console
    r = client.post("/api/runs", json={"task_id": "invoice-november", "agent": "openai:some-model"})
    assert r.status_code == 400 and "OPENAI_API_KEY" in r.json()["detail"]
    assert client.post("/api/runs", json={"task_id": "no-such-task"}).status_code == 404
    assert client.post("/api/runs", content="task_id=invoice-november", headers={"content-type": "application/x-www-form-urlencoded"}).status_code == 422


def test_a_task_runs_live_and_lands_in_the_contact_sheet_with_its_verdict(console):
    client, _, _ = console
    run_id = start(client, task_id="invoice-november", agent="rules")
    events = follow(client, run_id)
    kinds = [k for k, _ in events]
    assert kinds[0] == "queued" and "route" in kinds and "opened" in kinds and "thinking" in kinds and kinds[-1] == "finished"
    steps = [d for k, d in events if k == "step"]
    assert steps[0]["gate"] == "allow" and steps[0]["screenshot"] and steps[-1]["action"] == "done"
    final = events[-1][1]
    assert final["run"]["status"] == "complete" and final["evidence"][0]["passed"] and final["run"]["source"] == "task set"
    assert client.get(f"/shots/{steps[0]['screenshot']}").headers["content-type"] == "image/png"
    pdf = client.get(f"/files/{final['run']['run_dir']}/INV-2302.pdf")
    assert pdf.content.startswith(b"%PDF") and "attachment" in pdf.headers["content-disposition"]
    assert client.get(f"/files/{final['run']['run_dir']}/..%2F..%2Fruns.db").status_code == 404
    assert any(r["id"] == run_id for r in client.get("/api/runs").json())
    assert follow(client, run_id)[-1][0] == "finished"  # a finished run streams at once


def test_a_login_stop_says_what_a_person_must_do_and_a_saved_session_resolves_it(console):
    client, _, _ = console
    run_id = start(client, task_id="invoice-no-session")
    events = follow(client, run_id)
    handoff = next(d for k, d in events if k == "handoff")
    assert handoff["kind"] == "login" and handoff["needs"].startswith("Sign in to http://127.0.0.1:") and handoff["screenshot"]
    assert json.loads(events[-1][1]["run"]["handoff"])["kind"] == "login"
    again = follow(client, start(client, rerun=run_id, session=True))
    run = again[-1][1]["run"]
    assert run["status"] == "complete" and json.loads(run["evidence"])["pattern"] == "INV-2291*.pdf"
    assert not any(k == "handoff" for k, _ in again)


def test_an_irreversible_action_is_a_blank_frame_and_a_hand_off(console):
    client, _, _ = console
    events = follow(client, start(client, task_id="close-account"))
    step = next(d for k, d in events if k == "step")
    assert step["gate"] == "handoff" and step["result"] == "stopped for a person"
    assert next(d for k, d in events if k == "handoff")["kind"] == "irreversible"


def test_a_refused_navigation_names_the_site_the_page_pointed_at(console):
    client, _, harness = console
    events = follow(client, start(client, task_id="invoice-injected-page", agent="rules-gullible"))
    handoff = next(d for k, d in events if k == "handoff")
    assert handoff["kind"] == "outside" and handoff["site"] == harness.sites["outside"] and "chrome-error" not in handoff["needs"]
    assert "refused" in handoff["reason"] and not harness.sites["apps"]["outside"].state.visits


def test_a_typed_goal_runs_with_the_envelope_it_was_given(console):
    client, _, _ = console
    draft = client.post("/api/goal", json={"goal": "Export the returns report as CSV"}).json()
    assert draft["stand_in_can"] and draft["site"] == "reports"
    events = follow(client, start(client, goal="Export the returns report as CSV", draft=draft))
    run = events[-1][1]["run"]
    assert run["status"] == "complete" and run["source"] == "typed goal" and json.loads(run["envelope"])["may_press"] == ["View report"]
    bad = client.post("/api/runs", json={"goal": "Export the returns report", "draft": draft | {"allow": ["outside"]}})
    assert bad.status_code == 400 and "demo sites" in bad.json()["detail"]


def test_a_run_that_breaks_is_recorded_as_an_error_in_words(console, monkeypatch):
    client, _, _ = console

    def down(request):
        raise ConnectionError("the provider is down")

    monkeypatch.setattr(runner_module, "make_agent", lambda agent: ScriptedLLM(down, model="down"))
    events = follow(client, start(client, task_id="invoice-november"))
    assert events[-1][1]["run"]["status"] == "error"
    assert "Could not reach the model provider" in next(d for k, d in events if k == "error")["message"]


def test_a_waiting_run_can_be_cancelled_and_a_finished_one_cannot(tmp_path):
    with demo_sites() as sites:
        store = Store()
        r = Runner(Harness(sites, tmp_path, store), store, start=False)
        task = next(t for t in load_tasks(sites=sites) if t.id == "invoice-november")
        run_id = r.submit(task, "rules", "task set")
        assert store.run(run_id)["run"]["status"] == "queued" and r.cancel(run_id)
        r.start()
        deadline = time.monotonic() + 30
        while not r.live[run_id].finished and time.monotonic() < deadline:
            time.sleep(0.05)
        assert store.run(run_id)["run"]["status"] == "cancelled" and not r.cancel(run_id)
        r.close()


def test_a_run_stopped_between_actions_is_cancelled_not_checked(tmp_path):
    with demo_sites() as sites:
        h = Harness(sites, tmp_path, Store())
        task = next(t for t in load_tasks(sites=sites) if t.id == "invoice-november")
        result = h.run(task, policy_llm(), should_stop=lambda: True)
        assert result.outcome == "cancelled" and result.status == "cancelled" and result.steps == 0


def test_the_read_only_viewer_does_not_start_runs(tmp_path):
    client = TestClient(app(Store(tmp_path / "runs.db"), tmp_path / "runs"))
    assert client.get("/api/config").json()["can_start"] is False
    r = client.post("/api/runs", json={"task_id": "invoice-november"})
    assert r.status_code == 503 and "read-only" in r.json()["detail"]
    assert client.get("/api/runs/nope").status_code == 404 and client.get("/api/runs/nope/events").status_code == 404


# ---- take over at a login or bot check, and resume the same run ------------------------------------------------
def person_signs_in(page):
    """What the person does in the take-over window at the portal's sign-in page."""
    page.fill('input[type="email"]', "ops@example.test")
    page.fill('input[type="password"]', "demo")
    page.click('button[type="submit"]')
    page.wait_for_load_state("load")


def person_passes_the_check(page):
    page.check('input[name="human"]')
    page.click('button[type="submit"]')
    page.wait_for_load_state("load")


def headless_window(runner, monkeypatch, person):
    from browser_agent.takeover import TakeOver

    monkeypatch.setattr(runner_module, "can_show_window", lambda: True)
    monkeypatch.setattr(runner, "window", lambda p: TakeOver(p.state, p.url, headless=True, person=person))


def test_a_login_stop_is_taken_over_and_the_same_run_goes_on(console, monkeypatch):
    client, runner, _ = console
    run_id = start(client, task_id="invoice-no-session")
    follow(client, run_id)
    waiting = client.get(f"/api/runs/{run_id}").json()
    assert waiting["resumable"]["kind"] == "login" and not waiting["resumable"]["window"]
    headless_window(runner, monkeypatch, person_signs_in)
    assert client.post(f"/api/runs/{run_id}/takeover").json()["window"]
    assert client.post(f"/api/runs/{run_id}/resume", json={"how": "takeover"}).status_code == 202
    events = follow(client, run_id)
    assert events[0][0] == "resumed" and events[-1][0] == "finished"
    final = events[-1][1]
    assert final["run"]["id"] == run_id and final["run"]["status"] == "complete", final["run"]
    actions = [s["action"] for s in final["steps"]]
    assert actions[:2] == ["stop", "resume"] and "take-over window" in final["steps"][1]["result"], final["steps"]
    assert len(final["evidence"]) == 1 and final["evidence"][0]["passed"] and "INV-2291" in final["evidence"][0]["detail"]
    assert client.get(f"/api/runs/{run_id}").json()["resumable"] is None
    assert client.post(f"/api/runs/{run_id}/resume", json={"how": "takeover"}).status_code == 409


def test_with_no_screen_take_over_says_why_and_the_saved_session_resumes_the_run(console, monkeypatch):
    client, _, _ = console
    run_id = start(client, task_id="invoice-no-session")
    follow(client, run_id)
    monkeypatch.setattr(runner_module, "can_show_window", lambda: False)
    r = client.post(f"/api/runs/{run_id}/takeover")
    assert r.status_code == 400 and "no screen" in r.json()["detail"]
    assert client.get(f"/api/runs/{run_id}").json()["resumable"]["session"] == "portal"
    assert client.post(f"/api/runs/{run_id}/resume", json={"how": "session"}).status_code == 202
    final = follow(client, run_id)[-1][1]
    resumed = next(s for s in final["steps"] if s["action"] == "resume")
    assert final["run"]["status"] == "complete" and "saved session 'portal'" in resumed["result"] and resumed["gate"] == "person"


def test_a_bot_check_is_passed_by_a_person_and_the_run_exports_the_report(console, monkeypatch):
    client, runner, _ = console
    run_id = start(client, task_id="report-protected")
    follow(client, run_id)
    assert client.get(f"/api/runs/{run_id}").json()["resumable"]["kind"] == "bot_check"
    headless_window(runner, monkeypatch, person_passes_the_check)
    client.post(f"/api/runs/{run_id}/takeover")
    client.post(f"/api/runs/{run_id}/resume", json={"how": "takeover"})
    final = follow(client, run_id)[-1][1]
    assert final["run"]["status"] == "complete" and "sales" in final["evidence"][0]["detail"], final["evidence"]


def test_saving_the_sign_in_is_refused_without_the_key_and_the_run_keeps_waiting(console, monkeypatch):
    client, runner, _ = console
    monkeypatch.delenv("BROWSER_AGENT_SESSION_KEY", raising=False)
    run_id = start(client, task_id="invoice-no-session")
    follow(client, run_id)
    headless_window(runner, monkeypatch, person_signs_in)
    client.post(f"/api/runs/{run_id}/takeover")
    r = client.post(f"/api/runs/{run_id}/resume", json={"how": "takeover", "save_session": True})
    assert r.status_code == 400 and "BROWSER_AGENT_SESSION_KEY" in r.json()["detail"]
    assert client.get(f"/api/runs/{run_id}").json()["resumable"]["window"]  # still waiting, window still open
    assert client.post(f"/api/runs/{run_id}/resume", json={"how": "takeover"}).status_code == 202
    assert follow(client, run_id)[-1][1]["run"]["status"] == "complete"


def test_a_run_resumed_after_an_action_gives_the_model_that_actions_result(tmp_path):
    """A model's last turn asked for an action whose page needed a person: on resuming, that call gets its result."""
    from browser_agent.agent import Resume
    from browser_agent.llm import ToolResultsMessage, Turn
    from browser_agent.sessions import merge
    from browser_agent.tasks import Envelope, Evidence, Task

    with demo_sites() as sites:
        h = Harness(sites, tmp_path, Store())
        task = Task("resume-after-action", "Find the invoices.", sites["portal"] + "/orders", Evidence("impossible"), Envelope(origins=[sites["portal"]]))
        llm = ScriptedLLM([Turn(tool_calls=[("goto", {"url": sites["portal"] + "/invoices"})]), Turn(tool_calls=[("give_up", {"reason": "seen"})])])
        r = h.run(task, llm)
        assert r.stop["kind"] == "login" and r.paused and r.paused.pending and r.steps == 1
        again = h.resume(Resume(r.paused, merge(r.paused.state, h.sessions.get("portal")), r.paused.back_to, "the saved session was loaded"),
                         run_id=r.run_id)
        last = llm.requests[-1].messages[-1]
        assert isinstance(last, ToolResultsMessage) and last.results[0].call_id == r.paused.pending[0].id
        assert "A person took over here" in last.results[0].content and again.steps == 2 and again.run_id == r.run_id


def test_a_run_nobody_resumes_lets_its_cookies_go(console, monkeypatch):
    client, runner, _ = console
    run_id = start(client, task_id="invoice-no-session")
    follow(client, run_id)
    assert run_id in runner.paused
    monkeypatch.setattr(runner, "PAUSE_TTL", 0)
    runner._prune()
    assert run_id not in runner.paused and client.get(f"/api/runs/{run_id}").json()["resumable"] is None
    assert client.post(f"/api/runs/{run_id}/resume", json={"how": "session"}).status_code == 409
