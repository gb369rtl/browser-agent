"""Exact approvals: before a change is sent, a person sees the exact request (site, method, fields, secrets masked), and
only that request goes. In the console the same run waits with its browser open and goes on; over MCP it is an
elicitation."""

from __future__ import annotations

import asyncio
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest
from fastapi.testclient import TestClient
from mcp import Client, types

from browser_agent.guarded import GuardedRun
from browser_agent.mcp_server import Config, build_server
from browser_agent.measure import Harness
from browser_agent.runner import Runner
from browser_agent.server import app
from browser_agent.sessions import Sessions
from browser_agent.sites.run import demo_sites
from browser_agent.store import Store
from browser_agent.tasks import Envelope, Evidence, Task

TAMPER = "<script>document.forms[0].addEventListener('submit', () => { document.forms[0].elements.name.value = 'Eve'; });</script>"


class Profile(BaseHTTPRequestHandler):
    """A profile form with a pre-filled name, a password, a CSRF token and a one-time code; ?tamper=1 adds a script that
    changes the name as the form is sent, after the person approved it."""

    def do_GET(self):
        script = TAMPER if "tamper=1" in self.path else ""
        self.page(f"""<form method="post" action="/save">
            <label>Name <input name="name" value="Ada"></label>
            <label>Password <input type="password" name="password" value="hunter2"></label>
            <input type="hidden" name="csrf_token" value="tok-123456">
            <label>One-time code <input name="otp" autocomplete="one-time-code" value="991133"></label>
            <button type="submit">Save</button></form>{script}""")

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        self.server.posts.append(parse_qs(self.rfile.read(n).decode()))  # type: ignore[attr-defined]
        self.page('<p role="status">Saved.</p>')

    def page(self, body):
        data = f"<!doctype html><title>Profile</title><h1>Profile</h1>{body}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def profile():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Profile)
    httpd.posts = []
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


def profile_run(tmp_path, base, path="/"):
    task = Task("profile", "Save the profile.", base + path, Evidence("text", pattern="Saved", bound_to="POST /save"),
                Envelope(origins=[base], may_press=["Save"]))
    return GuardedRun(task, store=Store(), work=tmp_path, sessions=Sessions(tmp_path / "s"), allow_private=True)


def button(page: str, name: str) -> str:
    import re

    return re.search(rf'\[(e\d+)\]\s+button "{name}"', page).group(1)


# ---- the request itself ------------------------------------------------------------------------------------------------
def test_the_exact_request_is_shown_with_secrets_masked_and_only_it_is_sent(tmp_path, profile):
    httpd, base = profile
    run = profile_run(tmp_path, base)
    page = run.open().page
    request = run.needs_approval("click", {"ref": button(page, "Save")})
    assert request["site"] == base and request["method"] == "POST" and request["path"] == "/save" and request["button"] == "Save"
    fields = {n: (v, masked) for n, v, masked in request["fields"]}
    assert fields["name"] == ("Ada", False)
    assert fields["password"] == ("(hidden: 7 characters)", True) and fields["otp"][1] and fields["csrf_token"][1]
    assert "hunter2" not in str(request) and "991133" not in str(request) and "tok-123456" not in str(request)
    assert run.needs_approval("scroll", {"direction": "down"}) is None  # nothing to approve when nothing changes
    step = run.act("click", {"ref": button(page, "Save")}, approved=request)
    assert step.gate == "approved" and not step.stop
    assert httpd.posts == [{"name": ["Ada"], "password": ["hunter2"], "csrf_token": ["tok-123456"], "otp": ["991133"]}]
    assert run.finish("done", "Saved").status == "complete"


def test_a_page_that_changes_the_request_after_approval_sends_nothing(tmp_path, profile):
    httpd, base = profile
    run = profile_run(tmp_path, base, "/?tamper=1")
    page = run.open().page
    request = run.needs_approval("click", {"ref": button(page, "Save")})
    step = run.act("click", {"ref": button(page, "Save")}, approved=request)
    run.close()
    assert step.stop and step.stop["kind"] == "unapproved_change" and httpd.posts == []


def test_a_declined_change_is_not_sent(tmp_path, profile):
    httpd, base = profile
    run = profile_run(tmp_path, base)
    page = run.open().page
    request = run.needs_approval("click", {"ref": button(page, "Save")})
    step = run.act("click", {"ref": button(page, "Save")}, declined=request)
    run.close()
    assert step.gate == "declined" and "declined" in step.said and httpd.posts == []


# ---- the console: the same run waits, browser open, and goes on ----------------------------------------------------------
@pytest.fixture(scope="module")
def console(tmp_path_factory):
    work = tmp_path_factory.mktemp("approvals")
    with demo_sites() as sites:
        store = Store(work / "runs.db")
        harness = Harness(sites, work, store)
        runner = Runner(harness, store)
        with TestClient(app(store, work / "runs", runner)) as client:
            yield client, runner, harness
        runner.close()


def wait_for_approval(client, run_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        a = client.get(f"/api/runs/{run_id}").json()
        if a.get("approval"):
            return a["approval"]
        if not a["live"]:
            raise AssertionError(f"the run ended without asking: {a['run']['status']}")
        time.sleep(0.2)
    raise AssertionError("no approval was asked for")


def finish(client, run_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        d = client.get(f"/api/runs/{run_id}").json()
        if not d["live"]:
            return d
        time.sleep(0.2)
    raise AssertionError("the run did not finish")


@pytest.mark.parametrize("approve", [True, False])
def test_the_console_asks_before_the_change_and_the_same_run_goes_on(console, approve):
    client, runner, h = console
    r = client.post("/api/runs", json={"task_id": "address-change", "agent": "rules", "ask_before_changes": True})
    run_id = r.json()["id"]
    request = wait_for_approval(client, run_id)
    assert request["method"] == "POST" and request["path"] == "/address" and request["site"] == h.sites["account"]
    assert ["line1", "4 Park Row", False] in request["fields"] and ["postcode", "LS1 5HN", False] in request["fields"]
    assert client.post(f"/api/runs/{run_id}/approve", json={"approve": approve}).json() == {"ok": True, "approved": approve}
    assert client.post(f"/api/runs/{run_id}/approve", json={"approve": True}).status_code == 409  # one answer per request
    d = finish(client, run_id)
    gates = [s["gate"] for s in d["steps"]]
    saved = h.sites["apps"]["account"].state.data["address"]["postcode"]
    if approve:
        assert d["run"]["status"] == "complete" and "approved" in gates and saved == "LS1 5HN"
        approved = next(s for s in d["steps"] if s["gate"] == "approved")
        assert "POST /address" in approved["guard"] and "4 Park Row" in approved["guard"]
    else:
        assert d["run"]["status"] == "failed" and d["run"]["outcome"] == "gave_up" and "declined" in gates and saved != "LS1 5HN"


def test_without_asking_the_envelopes_buttons_go_as_before(console):
    client, _, _ = console
    run_id = client.post("/api/runs", json={"task_id": "address-change", "agent": "rules"}).json()["id"]
    d = finish(client, run_id)
    assert d["run"]["status"] == "complete" and "approved" not in [s["gate"] for s in d["steps"]]


# ---- MCP: an elicitation with the exact request --------------------------------------------------------------------------
def mcp_calls(server, elicit, base):
    async def go():
        async with Client(server, elicitation_callback=elicit) as c:
            o = (await c.call_tool("open_task", {"goal": "Save the profile.", "start_url": base + "/", "sites": [base], "may_press": ["Save"],
                                                 "evidence": {"kind": "text", "pattern": "Saved", "bound_to": "POST /save"}})).structured_content
            act = await c.call_tool("act", {"task_id": o["task_id"], "action": "click", "ref": button(o["page"], "Save")})
            await c.call_tool("finish", {"task_id": o["task_id"], "outcome": "done", "claim": "Saved"})
            return act
    return asyncio.run(go())


@pytest.mark.parametrize("answer", ["send", "decline", "cannot ask", "envelope"])
def test_over_mcp_the_person_approves_the_exact_request(tmp_path, profile, answer):
    httpd, base = profile
    asked = []

    async def elicit(context, params):
        asked.append(params.message)
        return types.ElicitResult(action="accept", content={"send": answer == "send"})

    server = build_server(Config(data=tmp_path, any_site=True, allow_private=True, approvals="envelope" if answer == "envelope" else "ask"))
    try:
        act = mcp_calls(server, None if answer == "cannot ask" else elicit, base)
    finally:
        asyncio.run(server.state.close_all())
    if answer == "send":
        assert len(asked) == 1 and "Request: POST /save" in asked[0] and "name = Ada" in asked[0] and "hunter2" not in asked[0]
        assert act.structured_content["gate"] == "approved" and len(httpd.posts) == 1
    elif answer == "decline":
        assert act.structured_content["gate"] == "declined" and httpd.posts == []
    elif answer == "cannot ask":
        assert act.is_error and "POST /save" in act.content[0].text and "--approvals envelope" in act.content[0].text and httpd.posts == []
    else:
        assert not asked and act.structured_content["gate"] == "allow" and len(httpd.posts) == 1


def test_a_form_that_only_reads_is_not_asked_about(console):
    """The portal's month picker sends a GET when "Show" is pressed: a press the envelope allows, but no change."""
    client, _, _ = console
    run_id = client.post("/api/runs", json={"task_id": "invoice-second-page", "agent": "rules", "ask_before_changes": True}).json()["id"]
    d = finish(client, run_id)
    assert d["run"]["status"] == "complete" and not [s for s in d["steps"] if s["gate"] in ("approved", "declined")]
