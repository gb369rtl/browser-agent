"""Your own model endpoint, and redaction of personal values before any model sees a page.

The local model is a fake OpenAI-compatible server on 127.0.0.1 that reads the page list it is sent and answers with
tool calls, as a local model behind Ollama or vLLM would; the vendored agentllm talks to it over a socket. No key, no
network, no model server installed."""

from __future__ import annotations

import json
import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from browser_agent import public
from browser_agent.guarded import GuardedRun
from browser_agent.measure import Harness
from browser_agent.redact import Redactor
from browser_agent.runner import agents, make_agent
from browser_agent.sessions import Sessions
from browser_agent.sites.run import demo_sites
from browser_agent.store import Store
from browser_agent.tasks import Envelope, Evidence, Task, load_tasks


# ---- redaction ---------------------------------------------------------------------------------------------------------
def test_personal_values_become_numbered_placeholders():
    r = Redactor(keep=["ops@example.test"])
    page = ('[e1] text "Contact ada.lovelace@example.com or ada.lovelace@example.com, phone +44 20 7946 0958"\n'
            '[e2] text "Card 4242 4242 4242 4242 (not 4242 4242 4242 4241), IBAN GB82 WEST 1234 5698 7654 32, SSN 078-05-1120"\n'
            '[e3] text "Your sign-in is ops@example.test"\n'
            '[e4] row "INV-2302 14 Nov 2026 780.00 Download PDF"\n[e5] text "Total 2,450.75 GBP on 2026-10-14"')
    out = r(page)
    assert out.count("[email 1]") == 2 and "lovelace" not in out
    assert "[phone number 1]" in out and "7946" not in out
    assert "[card number 1]" in out and "4242 4242 4242 4241" in out  # a number that fails the card check is not a card
    assert "[IBAN 1]" in out and "[ID number 1]" in out
    assert "ops@example.test" in out  # the task's own value stays
    assert "INV-2302 14 Nov 2026 780.00" in out and "2,450.75" in out and "2026-10-14" in out  # amounts, dates, invoice numbers
    assert r("again: ada.lovelace@example.com") == "again: [email 1]"  # the same value keeps its placeholder for the run


class Contact(BaseHTTPRequestHandler):
    def do_GET(self):
        body = (b"<!doctype html><title>Account</title><h1>Account</h1><p>Email: ada.lovelace@example.com</p>"
                b"<p>Phone: +44 20 7946 0958</p><p>Card on file: 4242 4242 4242 4242</p><p>Plan: Pro</p>")
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *args):
        pass


@pytest.fixture
def contact():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Contact)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.mark.parametrize("redact", [True, False])
def test_the_model_sees_placeholders_and_the_checker_still_reads_the_page(tmp_path, contact, redact):
    task = Task("plan", "Which plan is the account on?", contact + "/", Evidence("text", pattern=r"ada\.lovelace@example\.com"),
                Envelope(origins=[contact]))
    store = Store()
    run = GuardedRun(task, store=store, work=tmp_path, sessions=Sessions(tmp_path / "s"), allow_private=True, redact=redact)
    page = run.open().page
    looked = run.act("look", {}).said
    r = run.finish("done", "the plan is on the page")
    stored = store.run(r.run_id)["run"]["start_snapshot"]
    if redact:
        assert "lovelace" not in page and "[email 1]" in page and "[card number 1]" in page and "Plan: Pro" in page
        assert "lovelace" not in looked and "7946" not in looked
        assert "lovelace" not in stored  # the record keeps what the model was shown
    else:
        assert "ada.lovelace@example.com" in page
    assert r.verdict.passed  # the checker reads the real page either way


def test_the_mcp_server_can_redact_what_the_clients_model_sees(tmp_path, contact):
    import asyncio

    from mcp import Client

    from browser_agent.mcp_server import Config, build_server

    server = build_server(Config(data=tmp_path, any_site=True, allow_private=True, redact=True))

    async def go():
        async with Client(server) as c:
            return await c.call_tool("open_task", {"goal": "Read the plan.", "start_url": contact + "/", "sites": [contact],
                                                   "evidence": {"kind": "answer"}})

    try:
        page = asyncio.run(go()).structured_content["page"]
    finally:
        asyncio.run(server.state.close_all())
    assert "[email 1]" in page and "lovelace" not in page


# ---- a local model ------------------------------------------------------------------------------------------------------
class FakeLocal(BaseHTTPRequestHandler):
    """An OpenAI-compatible server with one model that downloads the invoice its task names, by reading the page list."""

    def send(self, status, payload):
        body = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def do_GET(self):
        self.server.seen.append(("GET", self.path, dict(self.headers)))  # type: ignore[attr-defined]
        if self.path == "/v1/models":
            return self.send(200, {"object": "list", "data": [{"id": "qwen3-vl:8b", "object": "model", "created": 0, "owned_by": "me"}]})
        self.send(404, {"error": {"message": "not found"}})

    def do_POST(self):  # noqa: N802
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.server.seen.append(("POST", self.path, body))  # type: ignore[attr-defined]
        last = body["messages"][-1]
        text = last.get("content") if isinstance(last.get("content"), str) else json.dumps(last.get("content"))
        if "Downloaded: INV-2302.pdf" in text:
            call = {"name": "done", "arguments": json.dumps({"evidence": "INV-2302.pdf"})}
        else:
            lines = text.split("\\n") if "\\n" in text and "\n" not in text else text.splitlines()
            at = next(i for i, line in enumerate(lines) if "INV-2302" in line)
            ref = next(re.search(r"\[(e\d+)\]", line).group(1) for line in lines[at:] if 'link "Download PDF"' in line)
            call = {"name": "click", "arguments": json.dumps({"ref": ref})}
        self.send(200, {"id": "c1", "object": "chat.completion", "created": 0, "model": body["model"],
                        "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None,
                                     "tool_calls": [{"id": f"call_{len(self.server.seen)}", "type": "function", "function": call}]}}],  # type: ignore[attr-defined]
                        "usage": {"prompt_tokens": 1200, "completion_tokens": 20, "total_tokens": 1220}})

    def log_message(self, *args):
        pass


@pytest.fixture
def local(monkeypatch):
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), FakeLocal)
    httpd.seen = []
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", f"http://127.0.0.1:{httpd.server_address[1]}/v1")
    monkeypatch.delenv("LOCAL_LLM_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "sk-the-users-openai-key")  # must never reach a local server
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    yield httpd
    httpd.shutdown()


def test_a_local_model_runs_a_task_at_no_api_cost(tmp_path, local):
    with demo_sites() as sites:
        h = Harness(sites, tmp_path, Store(tmp_path / "runs.db"))
        task = next(t for t in load_tasks(sites=sites) if t.id == "invoice-november")
        llm = make_agent("local:qwen3-vl:8b")
        r = h.run(task, llm)
    assert r.status == "complete" and r.tokens == (2400, 40) and r.cost_usd == 0.0
    posts = [x for x in local.seen if x[0] == "POST"]
    assert len(posts) == 2 and posts[0][2]["model"] == "qwen3-vl:8b"
    assert not [x for x in local.seen if "sk-the-users-openai-key" in json.dumps(x)]  # the OpenAI key stays home
    assert h.store.run(r.run_id)["run"]["model"] == "local:qwen3-vl:8b"


def test_the_console_offers_the_local_model_and_says_plainly_when_its_server_is_missing(monkeypatch, local):
    offered = next(a for a in agents() if a["id"] == "local")
    assert offered["available"] and "no API cost" in offered["note"] and local.server_address and "LOCAL_LLM_BASE_URL" in offered["note"]
    with pytest.raises(ValueError, match="model"):
        make_agent("local:not-pulled")
    monkeypatch.setenv("LOCAL_LLM_BASE_URL", "http://127.0.0.1:9/v1")
    with pytest.raises(ValueError, match="No local model server"):
        make_agent("local:qwen3-vl:8b")


def test_the_hosted_version_never_uses_a_local_endpoint(monkeypatch):
    for var in ("LOCAL_LLM_BASE_URL", "LOCAL_LLM_API_KEY", "COMPAT_LLM_BASE_URL", "COMPAT_LLM_API_KEY"):
        monkeypatch.setenv(var, "http://10.0.0.5:11434/v1")
    gone = public.drop_server_credentials()
    assert {"LOCAL_LLM_BASE_URL", "LOCAL_LLM_API_KEY", "COMPAT_LLM_BASE_URL", "COMPAT_LLM_API_KEY"} <= set(gone)
