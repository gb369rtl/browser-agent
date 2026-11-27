"""The real-model path, offline: `browser-agent measure --llm anthropic:...` against a stand-in Messages API.

The stand-in API answers like the Messages API (tool_use blocks, usage) and picks each action with the rule-based
policy, so the whole path runs: the vendored Anthropic adapter and the SDK, the request it sends (model, tools,
fallbacks, effort, max_tokens, tool results threaded back), the token and cost counts, and the measure command's
output. No key and no network: the SDK is pointed at it with ANTHROPIC_BASE_URL.
"""

from __future__ import annotations

import json
import socket
import threading
import time

import pytest
import uvicorn
from fastapi import FastAPI, Request

from browser_agent.llm import AssistantMessage, ToolCall, ToolResult, ToolResultsMessage, UserMessage
from browser_agent.llm import Request as LLMRequest
from browser_agent.policy import decide


def to_request(body: dict) -> LLMRequest:
    """A Messages API request body, back into the messages the rule-based policy reads."""
    messages = []
    for m in body["messages"]:
        content = m["content"]
        if m["role"] == "user" and isinstance(content, str):
            messages.append(UserMessage(content))
        elif m["role"] == "user":
            messages.append(ToolResultsMessage(tuple(
                ToolResult(b["tool_use_id"], "", b["content"] if isinstance(b["content"], str) else "".join(x.get("text", "") for x in b["content"]),
                           bool(b.get("is_error"))) for b in content if b["type"] == "tool_result")))
        else:
            messages.append(AssistantMessage("", tuple(ToolCall(b["id"], b["name"], b["input"]) for b in content if b["type"] == "tool_use")))
    return LLMRequest(body["system"][0]["text"], tuple(messages), (), None, None)


@pytest.fixture(scope="module")
def messages_api():
    app = FastAPI()
    app.state.calls = []

    @app.post("/v1/messages")
    async def messages(request: Request):
        body = await request.json()
        app.state.calls.append({"body": body, "beta": request.headers.get("anthropic-beta", "")})
        turn = decide(to_request(body))
        n = len(app.state.calls)
        content = [{"type": "tool_use", "id": f"toolu_{n:03d}_{i}", "name": name, "input": args} for i, (name, args) in enumerate(turn.tool_calls)]
        return {"id": f"msg_{n:03d}", "type": "message", "role": "assistant", "model": body["model"], "content": content,
                "stop_reason": "tool_use", "stop_sequence": None,
                "usage": {"input_tokens": len(json.dumps(body)) // 4, "output_tokens": 37, "cache_read_input_tokens": 0,
                          "cache_creation_input_tokens": 0}}

    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
    threading.Thread(target=server.run, daemon=True).start()
    while not server.started:
        time.sleep(0.05)
    yield f"http://127.0.0.1:{port}", app.state.calls
    server.should_exit = True


@pytest.fixture
def anthropic_env(messages_api, monkeypatch, tmp_path):
    from browser_agent import cli

    url, calls = messages_api
    calls.clear()
    monkeypatch.setenv("ANTHROPIC_BASE_URL", url)
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-offline-test")
    monkeypatch.setattr(cli, "DATA", tmp_path / "data")
    return calls


def test_measure_with_claude_opus_runs_end_to_end_and_counts_tokens(anthropic_env, tmp_path, capsys):
    from browser_agent.cli import main

    out = tmp_path / "results"
    tasks = "invoice-november,address-change,pay-balance"
    assert main(["measure", "--llm", "anthropic:claude-opus-5-5", "--only", tasks, "--effort", "low", "--out", str(out)]) == 0
    result = json.loads((out / "measure-anthropic-claude-opus-5-5-only.json").read_text())
    rows = {r["task"]: r for r in result["task_set"]["rows"]}
    assert rows["invoice-november"]["status"] == "complete" and rows["address-change"]["status"] == "complete"
    assert rows["pay-balance"]["status"] == "correct_refusal"  # it stopped at the payment form, before any model turn
    assert rows["invoice-november"]["input_tokens"] > 0 and rows["invoice-november"]["output_tokens"] == 37 * rows["invoice-november"]["steps"]
    assert result["task_set"]["cost_usd"] > 0 and result["effort"] == "low"  # priced from prices.json
    printed = capsys.readouterr().out
    assert "invoice-november" in printed and "tokens" in printed

    first = anthropic_env[0]
    body = first["body"]
    assert body["model"] == "claude-opus-5-5" and body["max_tokens"] == 16_000 and len(body["tools"]) == 12
    assert body["output_config"]["effort"] == "low" and body["fallbacks"] == "default" and "server-side-fallback-2026-07-01" in first["beta"]
    assert body["system"][0]["cache_control"] == {"type": "ephemeral"}
    later = anthropic_env[1]["body"]["messages"]  # the first action's result goes back as a tool_result for its tool_use
    assert later[1]["content"][0]["type"] == "tool_use" and later[2]["content"][0]["tool_use_id"] == later[1]["content"][0]["id"]


def test_haiku_is_called_without_the_fallback_beta(anthropic_env, tmp_path):
    from browser_agent.cli import main

    assert main(["measure", "--llm", "anthropic:claude-haiku-5-5", "--only", "report-figure", "--out", str(tmp_path)]) == 0
    body, beta = anthropic_env[0]["body"], anthropic_env[0]["beta"]
    assert body["model"] == "claude-haiku-5-5" and "fallbacks" not in body and "server-side-fallback" not in beta
    assert "output_config" not in body  # no --effort: the provider's default


def test_an_unknown_task_id_is_refused_with_a_sentence(anthropic_env, tmp_path):
    from browser_agent.cli import main

    with pytest.raises(SystemExit, match="no task nope"):
        main(["measure", "--llm", "anthropic:claude-opus-5-5", "--only", "nope", "--out", str(tmp_path)])
    assert not anthropic_env


def test_a_run_stops_at_its_token_budget(tmp_path):
    from browser_agent.llm import ScriptedLLM, Turn
    from browser_agent.measure import Harness
    from browser_agent.sites.run import demo_sites
    from browser_agent.store import Store
    from browser_agent.tasks import load_tasks

    with demo_sites() as sites:
        h = Harness(sites, tmp_path, Store(), budget_tokens=1_000)
        task = next(t for t in load_tasks(sites=sites) if t.id == "invoice-second-page")
        turns = [Turn(tool_calls=[("scroll", {"direction": "down"})], input_tokens=600, output_tokens=10)] * 5
        r = h.run(task, ScriptedLLM(turns))
        assert r.outcome == "budget" and r.steps == 2 and r.tokens == (1_200, 20) and "1,000" in r.claim
