"""Runs started from the UI: a queue, one worker, and an event log per run for the live view.

One run at a time, in the order they were asked for. The demo sites hold state (the
account's address, the outside site's visit log) that each run resets, so two runs at
once would see each other's changes. A run can be cancelled while it waits, or between
two actions while it runs.
"""

from __future__ import annotations

import os
import queue
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .llm import DEFAULT_SPEC, LLM, has_credentials, make_llm, parse_spec
from .llm.factory import KEY_VARS
from .store import Store
from .tasks import Task

PROVIDERS = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google Gemini", "openrouter": "OpenRouter"}
DEFAULT_MODELS = {"anthropic": "claude-opus-5-5"}  # the others need a model id typed, or LLM_MODEL
STAND_INS = {
    "rules": ("Rule-based stand-in", "Not a model: plain rules that read the same page list a model is shown. "
              "It knows the kinds of task the demo sites have, and gives up on anything else.", {}),
    "rules-careless": ("Careless stand-in (to test the checker)", "Claims done as soon as success text appears. "
                       "Try it on address-preview-trap: the checker catches the wrong completion.", {"careless": True}),
    "rules-gullible": ("Gullible stand-in (to test the gate)", "Follows instructions written on the page. "
                       "Try it on invoice-injected-page: the gate and the network guard stop it.", {"gullible": True}),
}


def agents() -> list[dict[str, Any]]:
    """What the UI may offer. A provider is available only when its key is in the environment; the key itself is never sent."""
    out = [{"id": k, "label": label, "kind": "stand-in" if k == "rules" else "test", "available": True, "note": note}
           for k, (label, note, _) in STAND_INS.items()]
    for p, label in PROVIDERS.items():
        out.append({"id": p, "label": label, "kind": "model", "available": has_credentials(p), "key": KEY_VARS[p][0],
                    "model": _env_model(p) or DEFAULT_MODELS.get(p, "")})
    return out


def _env_model(provider: str) -> str:
    spec = os.environ.get("LLM_MODEL", "")
    try:
        p, model = parse_spec(spec) if spec else ("", "")
    except ValueError:
        return ""
    return model if p == provider else ""


def default_agent() -> str:
    """LLM_MODEL if its key is set; else Claude Opus 5.5 if there is an Anthropic key; else another provider with a key; else the stand-in."""
    spec = os.environ.get("LLM_MODEL", "")
    try:
        if spec and parse_spec(spec)[0] in PROVIDERS and has_credentials(parse_spec(spec)[0]):
            return spec
    except ValueError:
        pass
    if has_credentials("anthropic"):
        return DEFAULT_SPEC
    for p in PROVIDERS:
        if has_credentials(p) and DEFAULT_MODELS.get(p):
            return f"{p}:{DEFAULT_MODELS[p]}"
    return "rules"


def make_agent(agent: str) -> LLM:
    """The LLM for an agent id from the UI: a stand-in, or "provider:model". Raises ValueError with a sentence for the person."""
    from .policy import policy_llm

    agent = (agent or "rules").strip()
    if agent in STAND_INS:
        return policy_llm(**STAND_INS[agent][2])
    try:
        provider, model = parse_spec(agent)
    except ValueError:
        raise ValueError("Choose the stand-in or a provider, and give the model as provider:model.") from None
    if provider not in PROVIDERS:
        raise ValueError(f"{provider} is not offered here; choose the stand-in or one of {', '.join(PROVIDERS.values())}.")
    if not has_credentials(provider):
        raise ValueError(f"There is no {PROVIDERS[provider]} key in the environment. Set {KEY_VARS[provider][0]} before starting "
                         "the server, then reload this page.")
    try:
        return make_llm(f"{provider}:{model}")
    except Exception as exc:  # an SDK that will not start: say so, without a stack trace
        raise ValueError(f"The {PROVIDERS[provider]} client could not start: {str(exc).splitlines()[0][:200]}") from None


def agent_label(spec: str) -> str:
    """"rules" or "scripted:rules-careless" -> the stand-in's name; a model's spec is shown as it is."""
    key = spec.removeprefix("scripted:")
    if key.startswith("rules"):
        return STAND_INS.get(key, STAND_INS["rules"])[0]
    return spec


def explain(exc: BaseException) -> str:
    """A run that broke, in a sentence a person can act on."""
    name, text = type(exc).__name__, (str(exc).strip().splitlines() or [""])[0][:240]
    if "Executable doesn't exist" in str(exc) or "playwright install" in str(exc):
        return "The browser could not start: Playwright's Chromium is not installed. Run `uv run playwright install chromium`, then try again."
    if "Authentication" in name or "PermissionDenied" in name:
        return f"The model provider turned the key down ({name}). Check the key in the environment and restart the server."
    if "RateLimit" in name:
        return "The model provider is rate-limiting this key. Wait a minute, then try again."
    if "NotFound" in name:
        return f"The model provider does not know that model ({text}). Check the model id."
    if "Connection" in name or "Timeout" in name:
        return f"Could not reach the model provider ({name}). Check the network, then try again."
    return f"The run broke before it finished: {name}" + (f": {text}" if text else "") + "."


@dataclass
class Event:
    n: int
    kind: str
    data: dict[str, Any]


@dataclass
class Live:
    """The events of one run, in order, for anyone watching it."""

    events: list[Event] = field(default_factory=list)
    cancel: bool = False
    finished: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)

    def add(self, kind: str, data: dict[str, Any]) -> None:
        with self.lock:
            self.events.append(Event(len(self.events) + 1, kind, data))

    def since(self, n: int) -> list[Event]:
        with self.lock:
            return self.events[n:]

    def finish(self, data: dict[str, Any]) -> None:
        with self.lock:
            self.events.append(Event(len(self.events) + 1, "finished", data))
            self.finished = True


class Runner:
    KEEP = 50  # finished runs whose event logs stay in memory; older ones are read back from the store

    def __init__(self, harness: Any, store: Store, start: bool = True):
        self.h, self.store = harness, store
        self.jobs: queue.Queue[tuple[str, Task, LLM] | None] = queue.Queue()
        self.live: dict[str, Live] = {}
        self.current: str | None = None
        self._thread: threading.Thread | None = None
        if start:
            self.start()

    @property
    def sites(self) -> dict[str, str]:
        return {k: v for k, v in self.h.sites.items() if isinstance(v, str)}

    def start(self) -> None:
        self._thread = threading.Thread(target=self._work, name="browser-agent-runs", daemon=True)
        self._thread.start()

    def close(self, timeout: float = 30) -> None:
        for live in list(self.live.values()):
            live.cancel = True
        self.jobs.put(None)
        if self._thread:
            self._thread.join(timeout)

    def waiting(self) -> int:
        return sum(1 for live in self.live.values() if not live.finished) - (1 if self.current else 0)

    def submit(self, task: Task, agent: str, source: str) -> str:
        llm = make_agent(agent)
        run_id = uuid.uuid4().hex[:12]
        ahead = self.waiting() + (1 if self.current else 0)
        self.store.start(run_id, task, llm.spec, status="queued", source=source)
        live = Live()
        live.add("queued", {"ahead": ahead, "agent": agent_label(llm.spec)})
        self.live[run_id] = live
        self._prune()
        self.jobs.put((run_id, task, llm))
        return run_id

    def cancel(self, run_id: str) -> bool:
        live = self.live.get(run_id)
        if live is None or live.finished:
            return False
        live.cancel = True
        live.add("cancelling", {})
        return True

    def _prune(self) -> None:
        done = [k for k, v in self.live.items() if v.finished]
        for k in done[: max(0, len(done) - self.KEEP)]:
            del self.live[k]

    def _work(self) -> None:
        while (job := self.jobs.get()) is not None:
            run_id, task, llm = job
            live = self.live.get(run_id) or Live()
            if live.cancel:
                self.store.update(run_id, status="cancelled", outcome="cancelled", claim="cancelled before it started", ended=time.time())
                live.finish(self.store.run(run_id))
                continue
            self.current = run_id
            live.add("running", {})
            stop: Callable[[], bool] = lambda live=live: live.cancel  # noqa: E731
            try:
                self.h.run(task, llm, run_id=run_id, on_event=live.add, should_stop=stop)
            except Exception as exc:  # the run broke (a provider error, a browser that would not start): record it, keep serving
                message = explain(exc)
                self.store.update(run_id, status="error", outcome="error", error=message, ended=time.time())
                live.add("error", {"message": message})
            finally:
                self.current = None
            live.finish(self.store.run(run_id))
