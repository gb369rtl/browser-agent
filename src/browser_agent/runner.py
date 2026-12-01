"""Runs started from the UI: a queue, one worker, and an event log per run for the live view.

One run at a time, in the order they were asked for. The demo sites hold state (the
account's address, the outside site's visit log) that each run resets, so two runs at
once would see each other's changes. A run can be cancelled while it waits, or between
two actions while it runs.

A run that stopped at a login or a bot check is held for PAUSE_TTL (in memory: its
cookies are credentials). A person can take it over in a browser window (takeover.py) or
load the site's saved session, and resume it: the same run goes on from there, queued
like any other.

In public mode (public.py) a run carries its own limits (steps, seconds, a cost cap) and,
when a visitor's key drives it, the key lives only as long as the run: a run that stops for
a person lets go of it, and resuming needs the key again.
"""

from __future__ import annotations

import os
import queue
import secrets
import threading
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from .agent import Paused, Resume
from .browser import can_show_window, default_channel
from .gate import allowed_origin
from .llm import DEFAULT_SPEC, LLM, has_credentials, make_llm, parse_spec
from .llm.factory import KEY_VARS
from .sessions import KEY_VAR, merge
from .store import Store
from .takeover import TakeOver
from .tasks import Task

PROVIDERS = {"anthropic": "Anthropic", "openai": "OpenAI", "gemini": "Google Gemini", "openrouter": "OpenRouter",
             "local": "Local model (Ollama, LM Studio, llama.cpp, vLLM)"}
DEFAULT_MODELS = {"anthropic": "claude-opus-5-5"}  # the others need a model id typed, or LLM_MODEL
STAND_INS = {
    "rules": ("Rule-based stand-in", "Plain rules that read the same page list a model is shown. "
              "They know the kinds of task the demo sites have, and give up on anything else.", {}),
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
        entry = {"id": p, "label": label, "kind": "model", "available": has_credentials(p), "key": KEY_VARS[p][0],
                 "model": _env_model(p) or DEFAULT_MODELS.get(p, "")}
        if p == "local":  # no key: offered once the person points it at their server; the server is checked when a run starts
            from .llm.openai_llm import endpoint

            entry["available"] = bool(os.environ.get("LOCAL_LLM_BASE_URL") or os.environ.get("LLM_MODEL", "").startswith("local:"))
            entry["key"] = "LOCAL_LLM_BASE_URL"
            entry["note"] = (f"Your own OpenAI-compatible server at {endpoint('local')[0]} (LOCAL_LLM_BASE_URL); give the model id, "
                             "such as qwen3:8b. Local model, no API cost; the page goes to that server only.")
        out.append(entry)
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
    if provider == "local":  # say plainly, before anything runs, when the server is not there or lacks the model
        from .llm import check_endpoint

        found = check_endpoint(provider="local", model=model)
        if not found.ok:
            raise ValueError(found.message)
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
    """A run that broke, in a sentence a person can act on. Never with a key in it."""
    from .public import redact, say_api_error

    if (said := say_api_error(exc)) is not None:
        return said
    name, text = type(exc).__name__, (redact(str(exc)).strip().splitlines() or [""])[0][:240]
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


class KeyDropped(LLM):
    """Stands in for a visitor's model while their run waits for a person: the key is not kept meanwhile."""

    provider = "anthropic"

    def _complete(self, **_: Any) -> Any:
        raise RuntimeError("The key was let go while the run waited; resuming needs it again.")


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


@dataclass
class Approval:
    """A change waiting for a person's yes or no: the exact request, and their answer when it comes."""

    request: dict[str, Any]
    since: float = field(default_factory=time.time)
    answer: bool | None = None
    event: threading.Event = field(default_factory=threading.Event)


class Runner:
    KEEP = 50  # finished runs whose event logs stay in memory; older ones are read back from the store
    PAUSE_TTL = 30 * 60  # seconds a run stopped at a login or bot check can still be resumed
    APPROVAL_WAIT = 5 * 60  # seconds a run waits, browser open, for a person to approve or decline a change (public mode: 2 minutes)

    def __init__(self, harness: Any, store: Store, start: bool = True, drop_keys: bool = False):
        """drop_keys (public mode): a run driven by a visitor's key lets go of it when it stops for a person."""
        self.h, self.store = harness, store
        self.drop_keys = drop_keys
        self.limits: dict[str, dict[str, Any]] = {}  # per run: max_steps, time_limit, budget_usd, turn_max_tokens
        self.keys: dict[str, str] = {}  # public mode: the key of a run that is queued or running, held until it ends
        self.jobs: queue.Queue[tuple[str, Any, Any] | None] = queue.Queue()
        self.live: dict[str, Live] = {}
        self.current: str | None = None
        self.paused: dict[str, Paused] = {}
        self.windows: dict[str, TakeOver] = {}
        self.asks: set[str] = set()  # runs whose changes need a person's approval, request by request
        self.approvals: dict[str, Approval] = {}  # the change each such run is waiting on now
        if drop_keys:
            self.APPROVAL_WAIT = 2 * 60
        self._lock = threading.Lock()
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
        for window in list(self.windows.values()):
            window.discard()
        self.jobs.put(None)
        if self._thread:
            self._thread.join(timeout)

    def waiting(self) -> int:
        return sum(1 for live in self.live.values() if not live.finished) - (1 if self.current else 0)

    def busy(self) -> bool:
        """A run is going on or waiting for its turn (a run waiting for a person does not count)."""
        return self.current is not None or self.waiting() > 0

    def submit(self, task: Task, agent: str, source: str, *, llm: LLM | None = None, limits: dict[str, Any] | None = None,
               key: str | None = None, ask: bool = False) -> str:
        """llm: the model to use instead of the agent id's (public mode: built with the visitor's key, which is `key`).
        ask: exact approvals: before any change is sent, the run waits for a person to approve the exact request."""
        from . import public

        llm = llm or make_agent(agent)
        run_id = uuid.uuid4().hex[:12] if not self.drop_keys else secrets.token_hex(12)  # public: unguessable as well as unique
        ahead = self.waiting() + (1 if self.current else 0)
        self.limits[run_id] = dict(limits or {})
        if ask:
            self.asks.add(run_id)
        if key:
            self.keys[run_id] = key
            public.hold(key)
        self.store.start(run_id, task, llm.spec, status="queued", source=source, cap_usd=(limits or {}).get("budget_usd"))
        live = Live()
        live.add("queued", {"ahead": ahead, "agent": agent_label(llm.spec)})
        self.live[run_id] = live
        self._prune()
        self.jobs.put((run_id, task, llm))
        return run_id

    def h_tasks(self) -> list[Task]:
        """The task set, with the demo sites where they run now."""
        from .tasks import load_tasks

        return load_tasks(sites=self.sites)

    def submit_recipe(self, recipe: dict[str, Any], source: str = "recipe") -> str:
        """Queue a recipe's replay (no model) like any run; the schedules use this."""
        from .recipe import task_of

        task = task_of(recipe)
        run_id = uuid.uuid4().hex[:12]
        self.store.start(run_id, task, "recipe (no model)", status="queued", source=source)
        live = Live()
        live.add("queued", {"ahead": self.waiting() + (1 if self.current else 0), "agent": "recipe (no model)"})
        self.live[run_id] = live
        self.jobs.put((run_id, recipe, None))
        return run_id

    # ---- a run stopped for a person: take over, resume ------------------------------------------------------
    def _held(self, run_id: str) -> Paused | None:
        with self._lock:
            p = self.paused.get(run_id)
            if p and time.time() - p.paused_at > self.PAUSE_TTL:
                del self.paused[run_id]
                if (w := self.windows.pop(run_id, None)):
                    w.discard()
                p = None
            return p

    def session_for(self, p: Paused) -> str | None:
        """The saved session a stopped run could go on with: the task's own, or the one saved for its site."""
        names = [p.task.session] if p.task.session else [k for k, url in self.sites.items() if p.task.start.startswith(url)]
        return next((n for n in names if n and self.h.sessions.exists(n)), None)

    def resumable(self, run_id: str) -> dict[str, Any] | None:
        """What the console may offer for a run waiting for a person; None when it is not waiting (or no longer can)."""
        p = self._held(run_id)
        if p is None:
            return None
        w = self.windows.get(run_id)
        return {"kind": p.stop.get("kind"), "url": p.url, "since": p.paused_at, "until": p.paused_at + self.PAUSE_TTL,
                "can_take_over": can_show_window(), "window": bool(w and w.open), "window_url": w.url if w else None,
                "session": self.session_for(p) if p.stop.get("kind") == "login" else None, "site": self._site_name(p)}

    def _site_name(self, p: Paused) -> str:
        return p.task.session or next((k for k, url in self.sites.items() if p.task.start.startswith(url)), "")

    def window(self, p: Paused) -> TakeOver:
        """The take-over window for a paused run. Tests replace this with a headless one and a scripted person."""
        channel = getattr(self.h, "channel", "auto")
        return TakeOver(p.state, p.url, channel=default_channel() if channel == "auto" else channel)

    def take_over(self, run_id: str) -> None:
        """Open a browser window for a person at the page the run stopped on. LookupError: the run is not waiting;
        ValueError: no window can be opened here (a sentence); RuntimeError: the browser would not start (a sentence)."""
        p = self._held(run_id)
        if p is None:
            raise LookupError("This run is not waiting for a person any more, so there is nothing to take over. Start it again.")
        if (w := self.windows.get(run_id)) and w.open:
            return
        if not can_show_window():
            raise ValueError("No browser window can be opened here: this server has no screen (it runs in a container, or on a "
                             "machine without a display). Save a session on a computer with one (`browser-agent session NAME URL`), "
                             "then resume with the saved session.")
        window = self.window(p).start()
        with self._lock:
            self.windows[run_id] = window

    def resume(self, run_id: str, how: str, save_session: bool = False, llm: LLM | None = None, key: str | None = None) -> None:
        """Queue the same run to go on: how is "takeover" (the window's cookies and page) or "session" (the saved session).
        Raises LookupError or ValueError with a sentence, and leaves the run waiting, when it cannot.
        llm and key (public mode): the visitor's model again, for a run that let go of their key while it waited."""
        from . import public

        p = self._held(run_id)
        if p is None:
            raise LookupError("This run is not waiting for a person any more, so it cannot be resumed. Start it again.")
        if isinstance(p.llm, KeyDropped) and llm is None:
            raise ValueError("Your key is needed again to go on: it is not kept while a run waits. Type it above, then resume.")
        if how == "takeover":
            w = self.windows.get(run_id)
            if w is None:
                raise ValueError("Take over first: open the browser window, do the step there, then resume.")
            if save_session and not self.h.sessions.key_set():
                raise ValueError(f"Saving the sign-in needs {KEY_VAR}: sessions are encrypted at rest and none is saved without a key. "
                                 "Set it and restart the server, or resume without saving.")
            try:
                state, url = w.finish()
            except RuntimeError as exc:
                with self._lock:
                    self.windows.pop(run_id, None)
                raise ValueError(str(exc)) from None
            with self._lock:
                self.windows.pop(run_id, None)
            if save_session:
                self.h.sessions.save(self._site_name(p), state)
            said = f"a person {'signed in' if p.stop.get('kind') == 'login' else 'got past the check'} in a take-over window"
            go_on = url if allowed_origin(url, p.task.envelope) else p.back_to
        elif how == "session":
            name = self.session_for(p)
            if name is None:
                raise ValueError("There is no saved session for this run's site. Take over in a browser window, or save a session first.")
            state, go_on, said = merge(p.state, self.h.sessions.get(name)), p.back_to, f"the saved session '{name}' was loaded"
        else:
            raise ValueError("Resume with the take-over window or with the saved session.")
        with self._lock:
            self.paused.pop(run_id, None)
        if llm is not None and isinstance(p.llm, KeyDropped):
            p.llm = llm
            if key:
                self.keys[run_id] = key
                public.hold(key)
        evidence = None
        if p.task.evidence.kind == "impossible":  # it could only stop before; with the step done, check what the goal asks for
            from .goals import evidence_for, read_goal

            wanted = read_goal(p.task.goal)
            if wanted.evidence.get("kind") not in ("", "impossible"):
                evidence = evidence_for(wanted.evidence, wanted.site, self.sites)
        live = Live()
        live.add("resumed", {**self.store.run(run_id), "how": said})
        live.add("queued", {"ahead": self.waiting() + (1 if self.current else 0), "agent": agent_label(p.llm.spec)})
        self.live[run_id] = live
        self.store.update(run_id, status="queued", handoff=None)
        self.jobs.put((run_id, Resume(p, state, go_on, said, evidence), None))

    # ---- exact approvals: a change waits for a person, with the browser still open --------------------------------------
    def waiting_approval(self, run_id: str) -> dict[str, Any] | None:
        a = self.approvals.get(run_id)
        return None if a is None else {**a.request, "since": a.since, "until": a.since + self.APPROVAL_WAIT}

    def answer(self, run_id: str, approve: bool) -> None:
        """A person's answer to the change a run is waiting on. LookupError: it is not waiting for one."""
        a = self.approvals.get(run_id)
        if a is None or a.event.is_set():
            raise LookupError("This run is not waiting for an approval now.")
        a.answer = bool(approve)
        a.event.set()

    def _asker(self, run_id: str, live: Live) -> Callable[[dict[str, Any]], bool | None]:
        def ask(request: dict[str, Any]) -> bool | None:
            a = Approval(request)
            self.approvals[run_id] = a
            live.add("approval", {**request, "until": a.since + self.APPROVAL_WAIT})
            try:
                while not a.event.wait(0.25):
                    if live.cancel or time.time() - a.since > self.APPROVAL_WAIT:
                        break
            finally:
                self.approvals.pop(run_id, None)
            live.add("approved" if a.answer else "declined" if a.answer is False else "unanswered", {"step": request.get("step")})
            return a.answer
        return ask

    def cancel(self, run_id: str) -> bool:
        live = self.live.get(run_id)
        if live is None or live.finished:
            return False
        live.cancel = True
        live.add("cancelling", {})
        return True

    def forget(self, run_id: str) -> None:
        """Let go of everything held in memory for a run (public mode, when its visitor's session ends)."""
        from .public import release

        live = self.live.get(run_id)
        if live is not None and not live.finished:
            live.cancel = True
        with self._lock:
            self.paused.pop(run_id, None)
            if (w := self.windows.pop(run_id, None)):
                w.discard()
        if (a := self.approvals.get(run_id)) is not None:
            a.event.set()  # nobody will answer now: the run ends without sending the change
        if live is None or live.finished:
            self.live.pop(run_id, None)
            self.limits.pop(run_id, None)
            self.asks.discard(run_id)
        release(self.keys.pop(run_id, None))

    def _prune(self) -> None:
        done = [k for k, v in self.live.items() if v.finished]
        for k in done[: max(0, len(done) - self.KEEP)]:
            del self.live[k]
        for run_id in list(self.paused):  # runs nobody took over in time: let their cookies go
            self._held(run_id)

    def _work(self) -> None:
        while (job := self.jobs.get()) is not None:
            run_id, task, llm = job  # task is a Resume (and llm None) for a run going on after a hand-off
            live = self.live.get(run_id) or Live()
            if live.cancel:
                self.store.update(run_id, status="cancelled", outcome="cancelled", claim="cancelled before it started", ended=time.time())
                from .public import release

                release(self.keys.pop(run_id, None))
                job = task = llm = None
                live.finish(self.store.run(run_id))
                continue
            self.current = run_id
            live.add("running", {})
            stop: Callable[[], bool] = lambda live=live: live.cancel  # noqa: E731
            limits = dict(self.limits.get(run_id, {}))
            if run_id in self.asks:
                limits["ask"] = self._asker(run_id, live)
            try:
                if isinstance(task, Resume):
                    result = self.h.resume(task, run_id=run_id, on_event=live.add, should_stop=stop, **limits)
                elif isinstance(task, dict):  # a recipe: replayed with no model
                    result = self.h.replay_recipe(task, run_id=run_id, source=self.store.run(run_id)["run"].get("source") or "recipe")
                else:
                    result = self.h.run(task, llm, run_id=run_id, on_event=live.add, should_stop=stop, **limits)
                if result.paused is not None:
                    if self.drop_keys and result.paused.llm.provider == "anthropic":
                        result.paused.llm = KeyDropped(result.paused.llm.model)
                    with self._lock:
                        self.paused[run_id] = result.paused
            except Exception as exc:  # the run broke (a provider error, a browser that would not start): record it, keep serving
                message = explain(exc)
                self.store.update(run_id, status="error", outcome="error", error=message, ended=time.time())
                live.add("error", {"message": message})
            finally:
                self.current = None
                if (key := self.keys.pop(run_id, None)):
                    from .public import release

                    release(key)
                job = task = llm = None  # the run's model, and with it any visitor's key, is let go here
            live.finish(self.store.run(run_id))
