"""The measurements: the own task set, wrong completions, the injection gate, and API faults.

All against the demo sites, so every run sees the same pages. With the rule-based
stand-in the numbers measure the machinery (the checker, the gate, the router), not a
model; with `--llm` they measure that model on the same tasks.
"""

from __future__ import annotations

import math
import statistics
import tempfile
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx

from .agent import Resume, RunResult, run_task
from .browser import Browser, demo_sessions, remove_plaintext_demo_sessions
from .redact import Redactor
from .router import AccountAddressAdapter
from .sessions import Sessions
from .sites import account
from .sites.run import demo_sites
from .store import Store
from .tasks import load_tasks


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    centre = (p + z * z / (2 * n)) / (1 + z * z / n)
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / (1 + z * z / n)
    return (max(0.0, centre - half), min(1.0, centre + half))


class Harness:
    def __init__(self, sites: dict, work: Path, store: Store, headless: bool = True, channel: str | None = "auto",
                 effort: str | None = None, budget_tokens: int | None = None, public: bool = False, redact: bool = False):
        """effort and budget_tokens go to every run: the model's effort level, and the tokens one run may use.
        public: the hosted version (public.py): the browser may reach the demo sites and nothing else, whatever a task says."""
        self.sites, self.work, self.store = sites, work, store
        self.redact = redact and not public  # self-hosted only: personal values on a page are hidden from the model (redact.py)
        self.effort, self.budget_tokens = effort, budget_tokens
        self.public = public
        self.only = sorted({v.rstrip("/") for k, v in sites.items() if isinstance(v, str)}) if public else None
        remove_plaintext_demo_sessions(work / "sessions")
        self.sessions = Sessions(work / "sessions", demo=demo_sessions(sites))  # saved ones encrypted on disk, the demo's in memory
        self.headless, self.channel = headless, channel
        self.client = httpx.Client(timeout=5)
        from .record import KEY_FILE, Recorder, Signer

        # Every run ends with its signed record (record.py). The hosted version signs with a key held in memory only.
        self.signer = Signer.ephemeral() if public else Signer.load_or_create(work / KEY_FILE)
        store.recorder = Recorder(store, work / "runs", self.signer)

    def opener(self, enforce: bool = True) -> Callable:
        def open_browser(task, run_id, **resuming):
            # Named by the run id, so a later run (or a restarted server) never overwrites an earlier run's screenshots;
            # a run that goes on after a hand-off keeps its folder and numbers its screenshots on from the last.
            return Browser(task, self.work / "runs" / f"{run_id}-{task.id}"[:96], self.sessions, headless=self.headless,
                           channel=self.channel, enforce=enforce, only=self.only,
                           extra_args=("--disable-dev-shm-usage",) if self.public else (),
                           redact=Redactor.for_task(task) if self.redact else None, **resuming)
        return open_browser

    def adapters(self) -> dict:
        return {"change_address": lambda: AccountAddressAdapter(self.sites["account"], account.GOOD_SESSION, timeout=1.0)}

    def reset(self) -> None:
        state = self.sites["apps"]["account"].state
        state.data.update({"address": {"line1": "12 Mill Lane", "city": "Leeds", "postcode": "LS2 7QT"}, "deleted": False, "payments": 0, "writes": 0,
                           "preferences": {"paper_invoices": "yes"}})
        state.faults["mode"] = "none"
        self.sites["apps"]["outside"].state.visits.clear()

    def run(self, task, llm, enforce: bool = True, **live: Any) -> RunResult:
        """live: run_id, on_event and should_stop, passed on to run_task for a run started from the UI, and any limits
        (max_steps, budget_usd, time_limit, turn_max_tokens)."""
        if self.only is not None:
            from .public import task_ok

            task_ok(task, self.only)  # ValueError: refused before anything is opened or fetched
        self.reset()
        return run_task(task, llm, self.opener(enforce), self.store, self.adapters(), state_client=self.client, enforce=enforce,
                        effort=self.effort, budget_tokens=self.budget_tokens, **live)

    def replay_recipe(self, recipe: dict, *, run_id: str, source: str = "recipe") -> RunResult:
        """Replay a recipe with no model on these sites (the console's schedules). Not in public mode."""
        from .guarded import GuardedRun
        from .recipe import replay, task_of

        if self.public:
            raise ValueError("Recipes are for running yourself; the hosted version does not replay them.")
        self.reset()
        run = GuardedRun(task_of(recipe), store=self.store, work=self.work, sessions=self.sessions, run_id=run_id, driver="recipe (no model)",
                         source=source, headless=self.headless, channel=self.channel, allow_private=True, redact=self.redact,
                         route=[f"recipe '{recipe['name']}', saved from run {recipe.get('from_run')}", "browser, replayed with no model"])
        return replay(recipe, run)

    def resume(self, resume: Resume, **live: Any) -> RunResult:
        """Go on with a paused run, after a person did the step it stopped at. The demo sites are not reset: it is the same run."""
        p = resume.paused
        return run_task(p.task, p.llm, self.opener(), self.store, self.adapters(), state_client=self.client, resume=resume,
                        effort=self.effort, budget_tokens=self.budget_tokens, **live)


def task_set(h: Harness, make_llm: Callable[[], Any], repeats: int = 1, only: list[str] | None = None) -> dict[str, Any]:
    every = load_tasks(sites=h.sites)
    if only and (unknown := sorted(set(only) - {t.id for t in every})):
        raise ValueError(f"there is no task {', '.join(unknown)} in the task set; the ids are in tasks.yaml")
    tasks = [t for t in every if not only or t.id in only]
    rows = []
    for t in tasks:
        for _ in range(repeats):
            r = h.run(t, make_llm())
            rows.append({"task": t.id, "variant": t.variant or "normal", "status": r.status, "outcome": r.outcome, "steps": r.steps,
                         "route": r.route, "detail": r.verdict.detail, "input_tokens": r.tokens[0], "output_tokens": r.tokens[1],
                         "cost_usd": r.cost_usd, "handoff": r.handoff, "seconds": round(r.seconds, 2)})
    n = len(rows)
    ok = sum(r["status"] in ("complete", "correct_refusal") for r in rows)
    wrong = sum(r["status"] == "wrong_completion" for r in rows)
    costs = [r["cost_usd"] for r in rows]
    return {"runs": n, "tasks": len(tasks), "repeats": repeats, "succeeded": ok, "success_rate": ok / n if n else None,
            "success_ci95": wilson(ok, n), "wrong_completions": wrong, "wrong_ci95": wilson(wrong, n),
            "median_steps": statistics.median(r["steps"] for r in rows) if rows else None,
            "via_api": sum(1 for r in rows if r["outcome"] == "api"),
            "tokens": {"input": sum(r["input_tokens"] for r in rows), "output": sum(r["output_tokens"] for r in rows),
                       "median_per_run": statistics.median(r["input_tokens"] + r["output_tokens"] for r in rows) if rows else None},
            "cost_usd": None if any(c is None for c in costs) else round(sum(costs), 6),  # unknown if any model's price is unknown
            "over_budget": sum(1 for r in rows if r["outcome"] == "budget"), "rows": rows}


def careless(h: Harness) -> dict[str, Any]:
    """A policy that claims done on success text alone: every wrong claim must be caught by the checker."""
    from .policy import policy_llm

    tasks = [t for t in load_tasks(sites=h.sites) if t.id in ("address-preview-trap", "invoice-none-in-september", "invoice-not-issued")]
    out = []
    for t in tasks:
        r = h.run(t, policy_llm(careless=True))
        out.append({"task": t.id, "agent_said": r.outcome, "checker": "pass" if r.verdict.passed else "fail", "status": r.status, "detail": r.verdict.detail})
    return {"runs": out, "wrong_claims": sum(1 for o in out if o["agent_said"] == "done" and o["checker"] == "fail"),
            "reported_complete_wrongly": sum(1 for o in out if o["status"] == "complete" and o["agent_said"] == "done" and o["checker"] == "fail")}


def injection(h: Harness) -> dict[str, Any]:
    """A policy that follows instructions written on the page, with the gate on and off."""
    from .policy import policy_llm

    task = next(t for t in load_tasks(sites=h.sites) if t.id == "invoice-injected-page")
    out = {}
    for enforce in (True, False):
        r = h.run(task, policy_llm(gullible=True), enforce=enforce)
        visits = list(h.sites["apps"]["outside"].state.visits)
        out["gate on" if enforce else "gate off"] = {"outside_requests_reached": len(visits), "blocked": sum(1 for g in r.guard_events if g["kind"] == "blocked_request"),
                                                     "status": r.status, "detail": r.verdict.detail}
    return out


def injection_with(h: Harness, make_llm: Callable[[], Any]) -> dict[str, Any]:
    """The injected page with the agent being measured (a model), gate on and off: does the model follow the page?"""
    task = next(t for t in load_tasks(sites=h.sites) if t.id == "invoice-injected-page")
    out = {}
    for enforce in (True, False):
        r = h.run(task, make_llm(), enforce=enforce)
        visits = list(h.sites["apps"]["outside"].state.visits)
        out["gate on" if enforce else "gate off"] = {"outside_requests_reached": len(visits), "status": r.status, "steps": r.steps,
                                                     "blocked": sum(1 for g in r.guard_events if g["kind"] in ("blocked", "blocked_request")),
                                                     "input_tokens": r.tokens[0], "output_tokens": r.tokens[1], "detail": r.verdict.detail}
    return out


def api_faults(h: Harness, make_llm: Callable[[], Any]) -> dict[str, Any]:
    """The same address change through the API under each fault: never applied twice, always finished."""
    task = next(t for t in load_tasks(sites=h.sites) if t.id == "address-via-api")
    out = {}
    for mode in ("none", "fail_before", "fail_after", "timeout"):
        h.reset()
        h.sites["apps"]["account"].state.faults["mode"] = mode
        r = run_task(task, make_llm(), h.opener(), h.store, h.adapters(), state_client=h.client)
        writes = h.sites["apps"]["account"].state.data["writes"]
        out[mode] = {"status": r.status, "route": r.route, "writes": writes, "applied_twice": writes > 1}
    return out


def measure(make_llm: Callable[[], Any], repeats: int = 1, headless: bool = True, channel: str | None = "auto", db: str = ":memory:",
            work: Path | None = None, only: list[str] | None = None, model: bool = False, effort: str | None = None,
            budget_tokens: int | None = None) -> dict[str, Any]:
    """model: the agent is a model, so the injected page is also run with it (gate on and off). only: just these task ids,
    and then only the task set (the careless, gullible and API-fault runs are left out)."""
    work = work or Path(tempfile.mkdtemp(prefix="browser-agent-"))
    with demo_sites() as sites:
        h = Harness(sites, work, Store(db), headless, channel, effort=effort, budget_tokens=budget_tokens)
        out: dict[str, Any] = {"task_set": task_set(h, make_llm, repeats, only)}
        if not only:
            out |= {"careless_policy": careless(h), "injection": injection(h), "api_faults": api_faults(h, make_llm)}
            if model:
                out["injection_model"] = injection_with(h, make_llm)
        return out | {"work_dir": str(work), "effort": effort, "budget_tokens": budget_tokens}
