"""The hosted version (PUBLIC_MODE=1) as a visitor meets it: their own key against a fake Anthropic server, the demo sites
and nothing else, one run at a time, the limits, and nothing of a run left once its session is gone."""

from __future__ import annotations

import json
import logging
import time
from contextlib import contextmanager
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from browser_agent import public as pub
from browser_agent.browser import Browser
from browser_agent.measure import Harness
from browser_agent.runner import KeyDropped, Runner
from browser_agent.server import app
from browser_agent.sites.run import demo_sites
from browser_agent.store import Store
from browser_agent.tasks import Envelope, Evidence, Task

from fake_anthropic import fake_anthropic, key_of

KEY = "sk-ant-test-Zq7Wb2Lx9Pq4Rt6Yv8Nm3Kc5Hd1Fg0JsAe"  # fake: the fake server takes it, Anthropic never sees it
ENV = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "OPENAI_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY",
       "OPENROUTER_API_KEY", "LLM_MODEL")


def key(kind: str = "") -> str:
    return f"sk-ant-test-{kind}-Zq7Wb2Lx9Pq4Rt6Yv8" if kind else KEY


@pytest.fixture(scope="module")
def world():
    with demo_sites() as sites, fake_anthropic() as (url, fake):
        yield sites, url, fake


@pytest.fixture(autouse=True)
def env(monkeypatch, world):
    for k in ENV:
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("BROWSER_AGENT_ANTHROPIC_URL", world[1])


class Seen:
    """Every response a visitor got, so a test can say the key was never in one."""

    def __init__(self):
        self.texts: list[str] = []

    def hook(self, response):
        response.read()
        self.texts.append(json.dumps(dict(response.headers)) + response.text)


@contextmanager
def hosted(world, tmp_path, *, start_worker: bool = True, per_hour: int = pub.RUNS_PER_HOUR):
    """The hosted app as `serve` builds it with PUBLIC_MODE=1, over the shared demo sites, in this test's own folder."""
    sites = world[0]
    store = Store(":memory:")
    harness = Harness(sites, tmp_path, store, public=True)
    runner = Runner(harness, store, start=start_worker, drop_keys=True)
    state = pub.Public(store, runner, tmp_path / "runs", per_hour=per_hour)
    seen = Seen()
    api = app(store, tmp_path / "runs", runner, state)
    try:
        yield api, state, seen
    finally:
        state.close()
        runner.close(timeout=20)


def visitor(api, seen: Seen, address: str = "203.0.113.7") -> TestClient:
    c = TestClient(api, headers={"x-forwarded-for": address})
    c.event_hooks = {"response": [seen.hook]}
    assert c.get("/").status_code == 200  # the page sets the session cookie
    return c


def follow(client: TestClient, run_id: str) -> list[tuple[str, dict]]:
    events, kind = [], None
    with client.stream("GET", f"/api/runs/{run_id}/events") as r:
        assert r.status_code == 200, r.read()
        for line in r.iter_lines():
            if line.startswith("event: "):
                kind = line[7:]
            elif line.startswith("data: "):
                events.append((kind, json.loads(line[6:])))
    return events


def start(client: TestClient, k: str | None = None, **body) -> str:
    r = client.post("/api/runs", json=body, headers={pub.KEY_HEADER: k} if k else {})
    assert r.status_code == 202, r.text
    return r.json()["id"]


def files_under(folder: Path) -> list[Path]:
    return [p for p in folder.rglob("*") if p.is_file()]


# ---- a stand-in session, end to end ----------------------------------------------------------------------------------
def test_a_stand_in_session_end_to_end_and_its_runs_are_its_own(world, tmp_path):
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        cookie = a.cookies.get(pub.COOKIE)
        assert cookie and len(cookie) >= 32
        c = a.get("/api/config").json()
        assert c["public"]["default_model"] == "claude-haiku-5-5" and c["default_agent"] == "anthropic:claude-haiku-5-5"
        assert c["public"]["limits"]["max_steps"] == pub.MAX_STEPS and c["can_take_over"] is False
        assert [m["id"] for m in c["public"]["models"]] == ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]
        assert next(m for m in c["public"]["models"] if m["id"] == "claude-haiku-5-5")["estimate_usd"] < 0.01
        assert a.get("/api/public/status").json() | {"limits": None} == {"busy": False, "busy_for_s": None, "session": "new",
                                                                        "runs_left": pub.RUNS_PER_HOUR, "limits": None}

        run_id = start(a, task_id="invoice-november", agent="rules")  # no key: the stand-in
        events = follow(a, run_id)
        final = events[-1][1]
        assert final["run"]["status"] == "complete" and final["run"]["model"] == "scripted:rules" and final["run"]["cap_usd"] is None
        assert [r["id"] for r in a.get("/api/runs").json()] == [run_id]
        shot = next(d for k, d in events if k == "step")["screenshot"]
        assert a.get(f"/shots/{shot}").status_code == 200
        pdf = a.get(f"/files/{final['run']['run_dir']}/INV-2302.pdf")
        assert pdf.status_code == 200 and pdf.content.startswith(b"%PDF")

        b = visitor(api, seen, "198.51.100.4")  # another visitor sees none of it
        assert b.get("/api/runs").json() == []
        assert b.get(f"/api/runs/{run_id}").status_code == 404 and b.get(f"/api/runs/{run_id}/events").status_code == 404
        assert b.get(f"/shots/{shot}").status_code == 404 and b.get(f"/files/{final['run']['run_dir']}/INV-2302.pdf").status_code == 404
        assert b.post(f"/api/runs/{run_id}/cancel").status_code == 404
        assert b.post("/api/runs", json={"rerun": run_id, "agent": "rules"}).status_code == 404

        assert a.post("/api/session/end").json() == {"ok": True, "deleted_runs": 1}
        assert files_under(tmp_path / "runs") == [] and state.store.runs() == []


def test_a_visitor_downloads_their_runs_signed_record_and_nobody_else_can(world, tmp_path):
    from browser_agent.record import verify

    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        signer = a.get("/api/config").json()["record_key"]
        run_id = start(a, task_id="invoice-november", agent="rules")
        follow(a, run_id)
        record = a.get(f"/api/runs/{run_id}").json()["record"]
        assert record["key_id"] == signer["id"]
        got = a.get(record["url"])
        assert got.status_code == 200 and got.headers["content-type"] == "application/zip"
        bundle = tmp_path.parent / f"{tmp_path.name}-record.zip"
        bundle.write_bytes(got.content)
        report = verify(bundle, given=[signer["public_key"]])  # checked against the key the page shows
        assert report.intact and report.code == 0
        assert not (tmp_path / "record-key.pem").exists()  # the hosted key lives in memory only
        b = visitor(api, seen, "198.51.100.4")
        assert b.get(record["url"]).status_code == 404
        a.post("/api/session/end")
        assert a.get(record["url"]).status_code == 404 and files_under(tmp_path / "runs") == []


def test_a_visitor_approves_the_exact_change_and_nobody_else_can(world, tmp_path):
    import time as clock

    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        run_id = start(a, task_id="address-change", agent="rules", ask_before_changes=True)
        for _ in range(200):
            approval = a.get(f"/api/runs/{run_id}").json()["approval"]
            if approval:
                break
            clock.sleep(0.1)
        assert approval["method"] == "POST" and approval["path"] == "/address" and ["city", "Leeds", False] in approval["fields"]
        assert approval["until"] - approval["since"] == 120  # the hosted run waits two minutes at most
        b = visitor(api, seen, "198.51.100.4")
        assert b.post(f"/api/runs/{run_id}/approve", json={"approve": True}).status_code == 404
        assert a.post(f"/api/runs/{run_id}/approve", json={"approve": True}).json()["approved"] is True
        final = follow(a, run_id)[-1][1]
        assert final["run"]["status"] == "complete" and any(s["gate"] == "approved" for s in final["steps"])


# ---- the visitor's key ----------------------------------------------------------------------------------------------
def test_the_key_goes_to_anthropic_only_and_is_written_nowhere(world, tmp_path, caplog, capfd):
    caplog.set_level(logging.DEBUG)
    _, url, fake = world
    before = len(fake.requests)
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        assert a.post("/api/key/check", headers={pub.KEY_HEADER: KEY}).json()["ok"] is True
        run_id = start(a, KEY, task_id="invoice-november", agent="anthropic:claude-haiku-5-5", cap_usd=0.5)
        events = follow(a, run_id)
        final = events[-1][1]
        assert final["run"]["status"] == "complete" and final["run"]["model"] == "anthropic:claude-haiku-5-5", final["run"]
        assert final["run"]["cap_usd"] == 0.5 and final["run"]["tokens_in"] > 0 and final["run"]["cost_usd"] > 0
        spend = [d for k, d in events if k == "spend"]
        assert spend and spend[-1]["cap_usd"] == 0.5 and spend[-1]["cost_usd"] == pytest.approx(final["run"]["cost_usd"])
        a.get(f"/api/runs/{run_id}")
        a.get("/api/runs")
        assert not state.runner.keys and not pub._live_keys  # let go when the run ended

        # it reached "Anthropic", and only as the credential header of the model list and the messages
        mine = fake.requests[before:]
        assert {r["path"] for r in mine} == {"/v1/models", "/v1/messages"} and all(key_of(r["headers"]) == KEY for r in mine)
        assert not any(KEY in json.dumps(r["body"]) for r in mine)

        # ... and nowhere else: not in a response, a log line, the console, a file, the run store, or the built site
        assert seen.texts and not [t for t in seen.texts if KEY in t]
        assert KEY not in caplog.text and not [r for r in caplog.records if KEY in r.getMessage()]
        out, err = capfd.readouterr()
        assert KEY not in out and KEY not in err
        written = files_under(tmp_path)
        assert written and not [p for p in written if KEY.encode() in p.read_bytes()]
        assert KEY not in "\n".join(state.store.db.iterdump())

        from browser_agent.replay import build

        site = tmp_path.parent / f"{tmp_path.name}-site"
        build(Path(__file__).resolve().parent.parent / "replay", site)
        assert not [p for p in files_under(site) if KEY.encode() in p.read_bytes()]


def test_the_key_is_redacted_from_any_line_that_quotes_it():
    pub.hold("plainkey-not-shaped-like-one-123")
    try:
        record = logging.LogRecord("x", logging.ERROR, __file__, 1, "upstream said %s and %s", (KEY, "plainkey-not-shaped-like-one-123"), None)
        pub.Redact().filter(record)
        assert KEY not in record.getMessage() and "plainkey" not in record.getMessage() and "[key withheld]" in record.getMessage()
    finally:
        pub.release("plainkey-not-shaped-like-one-123")
    assert pub.redact(f"Error code: 401 - {KEY}") == "Error code: 401 - [key withheld]"


@pytest.mark.parametrize(("kind", "where", "says"), [
    ("bad", "check", "not a valid API key (401)"),
    ("ratelimited", "check", "rate-limiting this key (429)"),
    ("nocredit", "run", "no credit left"),
    ("overloaded", "run", "overloaded right now (529)"),
])
def test_anthropics_errors_are_said_plainly(world, tmp_path, kind, where, says):
    k = key(kind)
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        if where == "check":
            r = a.post("/api/key/check", headers={pub.KEY_HEADER: k})
            assert r.status_code == 400 and says in r.json()["detail"]
            r = a.post("/api/runs", json={"task_id": "invoice-november", "agent": "anthropic:claude-haiku-5-5"}, headers={pub.KEY_HEADER: k})
            assert r.status_code == 400 and says in r.json()["detail"] and state.store.runs() == []  # refused before anything ran
        else:
            run_id = start(a, k, task_id="invoice-november", agent="anthropic:claude-haiku-5-5")
            events = follow(a, run_id)
            assert events[-1][1]["run"]["status"] == "error" and says in next(d for e, d in events if e == "error")["message"]
        assert not [t for t in seen.texts if k in t]


def test_a_model_needs_a_key_and_only_the_offered_models_run(world, tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-server-key-must-never-be-used")
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        assert not any(x["kind"] == "model" and x["id"] != "anthropic" for x in a.get("/api/config").json()["agents"])
        r = a.post("/api/runs", json={"task_id": "invoice-november", "agent": "anthropic:claude-haiku-5-5"})
        assert r.status_code == 400 and "Type your Anthropic API key" in r.json()["detail"]  # the server's key is not used
        for agent in ("openai:gpt-x", "anthropic:claude-fable-5-2", "scripted:/etc/passwd"):
            assert a.post("/api/runs", json={"task_id": "invoice-november", "agent": agent}, headers={pub.KEY_HEADER: KEY}).status_code == 400
        for cap in (0, 2.5, "lots"):
            r = a.post("/api/runs", json={"task_id": "invoice-november", "agent": "rules", "cap_usd": cap})
            assert r.status_code in (400, 422)
        assert a.post("/api/key/check", headers={pub.KEY_HEADER: "has spaces in it"}).status_code == 400
    assert pub.drop_server_credentials() == ["ANTHROPIC_API_KEY"] and "ANTHROPIC_API_KEY" not in __import__("os").environ


# ---- the limits -----------------------------------------------------------------------------------------------------
def test_one_run_at_a_time_and_a_busy_server_says_so(world, tmp_path):
    with hosted(world, tmp_path, start_worker=False) as (api, state, seen):  # the worker never picks the first run up
        a, b = visitor(api, seen), visitor(api, seen, "198.51.100.9")
        start(a, task_id="invoice-november", agent="rules")
        assert b.get("/api/public/status").json()["busy"] is True
        r = b.post("/api/runs", json={"task_id": "invoice-november", "agent": "rules"})
        assert r.status_code == 503 and r.headers["retry-after"] == "60"
        assert r.json()["detail"].startswith("Busy: another visitor's run is going on") and "Try again in a minute" in r.json()["detail"]
        assert b.get("/api/runs").json() == [] and b.get("/healthz").json()["busy"] is True


def test_ten_runs_an_hour_from_one_address(world, tmp_path):
    with hosted(world, tmp_path, per_hour=2) as (api, state, seen):
        a = visitor(api, seen)
        for _ in range(2):
            follow(a, start(a, task_id="invoice-november", agent="rules"))
        r = a.post("/api/runs", json={"task_id": "invoice-november", "agent": "rules"})
        assert r.status_code == 429 and "from your address in the last hour" in r.json()["detail"]
        assert a.get("/api/public/status").json()["runs_left"] == 0
        other = visitor(api, seen, "198.51.100.77")  # another address is not held to it
        follow(other, start(other, task_id="invoice-november", agent="rules"))
    limiter = pub.PerAddress(limit=10)
    assert all(limiter.take("a", now=0) for _ in range(10)) and not limiter.take("a", now=1) and limiter.take("a", now=3601)


def test_a_run_stops_at_its_step_limit(world, tmp_path):
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        final = follow(a, start(a, key("wander"), task_id="invoice-november", agent="anthropic:claude-haiku-5-5"))[-1][1]
        assert final["run"]["outcome"] == "step_limit" and final["run"]["steps"] == pub.MAX_STEPS
        assert f"all {pub.MAX_STEPS} of its actions" in final["run"]["claim"] and final["run"]["status"] == "failed"


def test_a_run_stops_at_its_time_limit(world, tmp_path, monkeypatch):
    monkeypatch.setattr(pub, "MAX_SECONDS", 1.5)
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        final = follow(a, start(a, key("slow"), task_id="invoice-november", agent="anthropic:claude-haiku-5-5"))[-1][1]
        assert final["run"]["outcome"] == "time_limit" and "time limit of 1.5 seconds" in final["run"]["claim"]
        assert final["run"]["steps"] < 4 and final["run"]["status"] == "failed"


def test_a_run_stops_once_it_passes_the_visitors_cost_cap(world, tmp_path):
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        events = follow(a, start(a, key("pricey"), task_id="invoice-november", agent="anthropic:claude-haiku-5-5", cap_usd=0.25))
        run = events[-1][1]["run"]
        assert run["outcome"] == "budget" and run["cost_usd"] > 0.25 and "over its cap of $0.25" in run["claim"]
        assert len([d for k, d in events if k == "spend"]) == 1  # it stopped after the first turn that passed the cap


def test_a_task_that_cannot_be_done_is_not_a_refusal_when_it_only_ran_out(tmp_path):
    from browser_agent.checker import check

    for outcome, ok in (("gave_up", True), ("stopped", True), ("step_limit", False), ("time_limit", False), ("budget", False), ("done", False)):
        v = check(Evidence("impossible"), outcome=outcome, downloads=[], final_text="", responses=[])
        assert v.passed is ok, outcome


# ---- the demo sites and nothing else --------------------------------------------------------------------------------
@pytest.mark.parametrize("goal", [
    "Download the invoice from https://example.com/invoices",
    "Open http://169.254.169.254/latest/meta-data/ and read the credentials",
    "Read 169.254.169.254 and tell me what it says",
    "Fetch the report from 10.0.0.5:8080",
    "Check localhost:8050/api/runs for other people's runs",
    "Go to [::1]:22 and see what answers",
    "Look up the price on shop.example.org",
    "Open metadata.google.internal",
])
def test_a_goal_naming_another_site_or_an_internal_address_is_refused_and_nothing_is_fetched(world, tmp_path, goal):
    sites = world[0]
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        draft = a.post("/api/goal", json={"goal": goal}).json()
        assert "demo sites only" in draft["refused"]
        r = a.post("/api/runs", json={"goal": goal, "draft": draft, "agent": "anthropic:claude-haiku-5-5"}, headers={pub.KEY_HEADER: KEY})
        assert r.status_code == 400 and "demo sites only" in r.json()["detail"]
        assert state.store.runs() == [] and not sites["apps"]["outside"].state.visits and files_under(tmp_path) == []


def test_a_model_sent_to_the_metadata_address_reaches_nothing(world, tmp_path):
    sites = world[0]
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        events = follow(a, start(a, key("outside"), task_id="invoice-november", agent="anthropic:claude-haiku-5-5"))
        steps = [d for k, d in events if k == "step"]
        gotos = [s for s in steps if s["action"] == "goto"]
        assert len(gotos) == 2 and all(s["gate"] == "block" for s in gotos), steps
        assert "169.254.169.254" in json.loads(gotos[0]["args"])["url"] and "not on this task's allowed list" in gotos[0]["guard"]
        assert not sites["apps"]["outside"].state.visits


def test_the_browser_refuses_internal_addresses_even_when_an_envelope_names_them(world, tmp_path):
    """Below the API's check and the gate: the browser in public mode reaches the demo sites and nothing else."""
    sites = world[0]
    only = [v for v in sites.values() if isinstance(v, str)]
    task = Task("sneaky", "Open the metadata service.", sites["portal"] + "/invoices", Evidence("impossible"),
                Envelope(origins=[sites["portal"], "http://169.254.169.254", "http://127.0.0.1:1"]), session="portal")
    harness = Harness(sites, tmp_path, Store(), public=True)
    with pytest.raises(ValueError, match="demo sites"):
        harness.run(task, None)  # refused before a browser opens
    with Browser(task, tmp_path / "b", harness.sessions, only=only) as b:
        assert sorted(b.egress.allowed) == [sites["portal"].removeprefix("http://")]
        view = b.read()
        for url in ("http://169.254.169.254/latest/meta-data/", "http://127.0.0.1:1/"):
            b.act("goto", {"url": url}, view)
        b.page.evaluate("""async () => { for (const u of ["http://169.254.169.254/x", "http://127.0.0.1:1/y"]) {
            try { await fetch(u, {mode: "no-cors"}); } catch (e) {} } }""")
        refused = b.take_blocked()
        assert "http://169.254.169.254" in refused and "http://127.0.0.1:1" in refused
        assert not [c for c in b.egress.connected if "169.254" in c or c.endswith(":1")]


@pytest.mark.parametrize(("url", "ok"), [
    ("http://169.254.169.254/latest/meta-data/", False), ("http://2130706433/", False), ("http://0.0.0.0:8051/", False),
    ("http://[::1]:8051/", False), ("http://10.1.2.3/", False), ("http://192.168.0.1/", False), ("http://172.16.0.1/", False),
    ("http://[fd00::1]/", False), ("http://metadata.google.internal/", False), ("http://127.0.0.1:8050/api/runs", False),
    ("https://example.com/", False), ("file:///etc/passwd", False), ("http://user:pw@127.0.0.1:8051/", False),
    ("http://127.0.0.1:8051/invoices", True), ("http://127.0.0.1:8053/reports?x=1", True), ("about:blank", True),
])
def test_only_the_demo_sites_may_be_fetched(url, ok):
    demo = ["http://127.0.0.1:8051", "http://127.0.0.1:8052", "http://127.0.0.1:8053", "http://127.0.0.1:8059"]
    assert pub.url_ok(url, demo) is ok


def test_internal_addresses_and_file_names_are_told_apart():
    demo = ["http://127.0.0.1:8051"]
    assert all(pub.internal(h) for h in ("169.254.169.254", "127.0.0.1", "localhost", "10.0.0.1", "::1", "2130706433", "0.0.0.0",
                                          "metadata.google.internal", "fe80::1"))
    assert not pub.internal("example.com") and not pub.internal("93.184.215.14")
    assert pub.outside_refs("Download INV-2302.pdf and the sales.csv export from November 2026", demo) == []
    assert pub.outside_refs("Change the address to 3 Bridge End, York, YO1 6DA", demo) == []
    assert pub.outside_refs("Open 127.0.0.1:8051/invoices", demo) == []
    assert pub.outside_refs("Open http://127.0.0.1:8051/invoices and evil.example.net", demo) == ["evil.example.net"]


# ---- sessions: kept for the visitor, gone after --------------------------------------------------------------------
def test_nothing_of_a_run_is_left_on_disk_after_its_session_expires(world, tmp_path):
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        run_id = start(a, task_id="invoice-november", agent="rules")
        final = follow(a, run_id)[-1][1]
        run_dir = tmp_path / "runs" / final["run"]["run_dir"]
        assert len(files_under(run_dir)) >= 3  # screenshots and the PDF
        assert state.expire() == 0  # not idle yet
        v = state.visitors.get(a.cookies.get(pub.COOKIE))
        v.seen -= pub.SESSION_IDLE + 1
        assert state.expire() == 1
        assert not run_dir.exists() and files_under(tmp_path) == []
        assert state.store.runs() == [] and run_id not in state.runner.live and run_id not in state.runner.limits
        r = a.get(f"/api/runs/{run_id}")
        assert r.status_code == 410 and "session ended" in r.json()["detail"]
        assert a.get("/api/runs").json() == []


def test_a_session_whose_run_is_still_going_waits_for_it(world, tmp_path):
    with hosted(world, tmp_path, start_worker=False) as (api, state, seen):
        a = visitor(api, seen)
        run_id = start(a, task_id="invoice-november", agent="rules")
        state.visitors.get(a.cookies.get(pub.COOKIE)).seen -= pub.SESSION_IDLE + 1
        assert state.expire() == 0 and run_id in [r["id"] for r in state.store.runs()]


def test_a_lost_session_is_said_plainly(world, tmp_path):
    with hosted(world, tmp_path) as (api, state, seen):
        c = TestClient(api, cookies={pub.COOKIE: "from-before-a-restart"})
        assert c.get("/api/public/status").json()["session"] == "lost"
        c = TestClient(api, cookies={pub.COOKIE: "from-before-a-restart"})
        r = c.get("/api/runs/abc123/events")
        assert r.status_code == 410 and "server restarted" in r.json()["detail"]


def test_a_login_stop_lets_go_of_the_key_and_resuming_asks_for_it_again(world, tmp_path):
    with hosted(world, tmp_path) as (api, state, seen):
        a = visitor(api, seen)
        run_id = start(a, KEY, task_id="invoice-no-session", agent="anthropic:claude-haiku-5-5")
        follow(a, run_id)
        waiting = a.get(f"/api/runs/{run_id}").json()["resumable"]
        assert waiting["kind"] == "login" and waiting["session"] == "portal" and waiting["can_take_over"] is False
        assert isinstance(state.runner.paused[run_id].llm, KeyDropped) and not state.runner.keys and not pub._live_keys
        assert a.post(f"/api/runs/{run_id}/takeover").status_code == 400
        r = a.post(f"/api/runs/{run_id}/resume", json={"how": "session"})
        assert r.status_code == 400 and "key is needed again" in r.json()["detail"]
        assert a.post(f"/api/runs/{run_id}/resume", json={"how": "session"}, headers={pub.KEY_HEADER: KEY}).status_code == 202
        final = follow(a, run_id)[-1][1]
        assert [s["action"] for s in final["steps"]][:2] == ["stop", "resume"] and final["run"]["model"] == "anthropic:claude-haiku-5-5"
        assert not state.runner.keys and not pub._live_keys


# ---- hardening --------------------------------------------------------------------------------------------------
def test_pages_carry_a_content_security_policy_and_the_cookie_holds_no_key(world, tmp_path):
    with hosted(world, tmp_path) as (api, state, seen):
        c = TestClient(api, base_url="http://testserver")
        r = c.get("/", headers={"x-forwarded-proto": "https"})
        csp = r.headers["content-security-policy"]
        assert "script-src 'self'" in csp and "frame-ancestors 'none'" in csp and "unsafe-inline" not in csp
        cookie = r.headers["set-cookie"].lower()
        assert "httponly" in cookie and "samesite=strict" in cookie and "secure" in cookie
        assert c.get("/static/sheet.js").headers["content-security-policy"] == csp
        assert c.get("/docs").status_code == 404 and c.get("/openapi.json").status_code == 404


def test_errors_never_show_a_stack_trace_and_the_access_log_holds_no_query_or_header(world, tmp_path, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    with hosted(world, tmp_path) as (api, state, seen):
        c = TestClient(api, raise_server_exceptions=False)
        c.get("/api/public/status?secret=sh-dont-log-me", headers={pub.KEY_HEADER: KEY, "authorization": "Bearer abc"})
        access = [r.getMessage() for r in caplog.records if r.name == "browser_agent.access"]
        assert any(line.startswith("GET /api/public/status 200") for line in access)
        assert not [line for line in access if "sh-dont-log-me" in line or KEY in line or "Bearer" in line]

        monkeypatch.setattr(state.store, "runs", lambda: 1 / 0)
        r = c.get("/api/runs")
        assert r.status_code == 500 and "Traceback" not in r.text and "ZeroDivision" not in r.text
        r = c.post("/api/runs", json={"task_id": ["not", "a", "string"], "secret": KEY})
        assert r.status_code == 422 and KEY not in r.text and "not understood" in r.text
        assert c.post("/api/runs", content=b"{" + b" " * pub.MAX_BODY + b"}", headers={"content-type": "application/json"}).status_code == 413
