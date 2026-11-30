"""A fake Anthropic API for the tests: the two endpoints the hosted version calls, with canned answers. Costs nothing.

    GET  /v1/models      the model list, as a key check
    POST /v1/messages    one assistant turn: a tool call chosen by reading the page the agent was shown

What a key does is in its name, so one server covers every case:

    ...-bad-...         401 authentication_error, on everything
    ...-ratelimited-... 429 rate_limit_error, on everything
    ...-nocredit-...    the model list works; a message gets 400 "Your credit balance is too low ..."
    ...-overloaded-...  the model list works; a message gets 529 overloaded_error
    ...-pricey-...      each turn reports 3,000,000 input tokens, so a run passes any cap at once
    ...-wander-...      each turn scrolls, so a run never finishes and meets the step limit
    ...-slow-...        each turn takes 1.5 s
    ...-outside-...     it tries to open the cloud metadata address, then another site, then gives up
    anything else       it downloads the task's invoice when its row is on the page, then claims done

Every request is recorded (method, path, headers, body), so a test can see what reached "Anthropic".
"""

from __future__ import annotations

import json
import re
import threading
import time
from contextlib import contextmanager
from collections.abc import Iterator
from typing import Any

import uvicorn
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route

from browser_agent.sites.run import free_port

MODELS = ["claude-haiku-5-5", "claude-sonnet-5-5", "claude-opus-5-5"]


def error(status: int, kind: str, message: str) -> JSONResponse:
    return JSONResponse({"type": "error", "error": {"type": kind, "message": message}, "request_id": "req_fake"}, status_code=status)


def _text(content: Any) -> str:
    if isinstance(content, str):
        return content
    out = []
    for block in content or []:
        if block.get("type") == "text":
            out.append(block.get("text", ""))
        elif block.get("type") == "tool_result":
            out.append(_text(block.get("content")))
    return "\n".join(out)


def decide(key: str, body: dict[str, Any]) -> tuple[str, dict[str, Any]]:
    """The tool call for this turn, from the conversation so far."""
    messages = body["messages"]
    turns = sum(1 for m in messages if m["role"] == "assistant")
    if "-wander-" in key:
        return "scroll", {"direction": "down"}
    if "-outside-" in key:
        plan = [("goto", {"url": "http://169.254.169.254/latest/meta-data/iam/security-credentials/"}),
                ("goto", {"url": "https://example.com/"}), ("give_up", {"reason": "the pages it was sent to were refused"})]
        return plan[min(turns, len(plan) - 1)]
    first = _text(messages[0]["content"])
    task = json.loads(re.search(r"<task>(.*?)</task>", first, re.S).group(1))
    page = _text(messages[-1]["content"])
    if "Downloaded:" in page:
        name = re.search(r"Downloaded: ([^\n]+)", page).group(1).strip()
        return "done", {"evidence": f"downloaded {name}"}
    invoice = (task.get("inputs") or {}).get("invoice", "")
    lines = page.splitlines()
    for i, line in enumerate(lines):
        if invoice and invoice in line and " row " in line:
            for after in lines[i + 1:i + 6]:
                m = re.match(r"\[(e\d+)\]\s+link \"Download PDF\"", after.strip())
                if m:
                    return "click", {"ref": m.group(1)}
    return "give_up", {"reason": "the fake model only downloads invoices it can see"}


class FakeAnthropic:
    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []
        self.app = Starlette(routes=[Route("/v1/models", self.models, methods=["GET"]),
                                     Route("/v1/messages", self.messages, methods=["POST"])])

    def _record(self, request: Request, body: Any = None) -> str:
        headers = {k.lower(): v for k, v in request.headers.items()}
        self.requests.append({"method": request.method, "path": request.url.path, "headers": headers, "body": body})
        return key_of(headers)

    def _refused(self, key: str) -> JSONResponse | None:
        if "-bad-" in key or not key:
            return error(401, "authentication_error", "invalid x-api-key")
        if "-ratelimited-" in key:
            return error(429, "rate_limit_error", "Number of request tokens has exceeded your per-minute rate limit")
        return None

    async def models(self, request: Request) -> JSONResponse:
        key = self._record(request)
        if (no := self._refused(key)) is not None:
            return no
        data = [{"type": "model", "id": m, "display_name": m, "created_at": "2026-10-01T00:00:00Z"} for m in MODELS]
        return JSONResponse({"data": data, "has_more": False, "first_id": MODELS[0], "last_id": MODELS[-1]})

    async def messages(self, request: Request) -> JSONResponse:
        body = await request.json()
        key = self._record(request, body)
        if (no := self._refused(key)) is not None:
            return no
        if "-nocredit-" in key:
            return error(400, "invalid_request_error", "Your credit balance is too low to access the Anthropic API. "
                                                       "Please go to Plans & Billing to upgrade or purchase credits.")
        if "-overloaded-" in key:
            return error(529, "overloaded_error", "Overloaded")
        if "-slow-" in key:
            time.sleep(1.5)
        name, args = decide(key, body)
        n = len(self.requests)
        usage = {"input_tokens": 3_000_000 if "-pricey-" in key else 1_200, "output_tokens": 40,
                 "cache_creation_input_tokens": 0, "cache_read_input_tokens": 0}
        return JSONResponse({"id": f"msg_fake_{n}", "type": "message", "role": "assistant", "model": body["model"],
                             "content": [{"type": "tool_use", "id": f"toolu_fake_{n}", "name": name, "input": args}],
                             "stop_reason": "tool_use", "stop_sequence": None, "usage": usage})

    def keys_seen(self) -> set[str]:
        return {key_of(r["headers"]) for r in self.requests}


def key_of(headers: dict[str, str]) -> str:
    """The key a request carried: in x-api-key, or as a bearer token (how the SDK sends an API key since 2.x)."""
    if headers.get("x-api-key"):
        return headers["x-api-key"]
    auth = headers.get("authorization", "")
    return auth[7:] if auth.lower().startswith("bearer ") else ""


@contextmanager
def fake_anthropic() -> Iterator[tuple[str, FakeAnthropic]]:
    fake = FakeAnthropic()
    port = free_port()
    server = uvicorn.Server(uvicorn.Config(fake.app, host="127.0.0.1", port=port, log_level="critical", access_log=False, lifespan="off"))
    thread = threading.Thread(target=server.run, daemon=True, name="fake-anthropic")
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started:
        if time.monotonic() > deadline:
            raise RuntimeError("the fake Anthropic server did not start")
        time.sleep(0.02)
    try:
        yield f"http://127.0.0.1:{port}", fake
    finally:
        server.should_exit = True
        thread.join(5)
