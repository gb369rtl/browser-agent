"""The console: start a task, watch it live, see what a person must do, and read past runs as contact sheets.

    GET  /healthz                  JSON: up, version, the default agent, the demo sites, the queue
    GET  /api/config               the agents on offer (a provider only when its key is set; never the key), sites, browser
    GET  /api/tasks                the task set
    POST /api/goal                 a typed goal read into a draft task: site, envelope, evidence
    POST /api/runs                 start a run: {"task_id"} or {"goal", "draft"} or {"rerun"}, with "agent"
    POST /api/runs/{id}/cancel     stop a run that is waiting, or between two actions
    POST /api/runs/{id}/takeover   at a login or bot-check stop: open a browser window for a person at that page
    POST /api/runs/{id}/resume     {"how": "takeover" | "session", "save_session"}: the same run goes on from there
    GET  /api/runs, /api/runs/{id} past and current runs
    GET  /api/runs/{id}/events     server-sent events: queued, running, route, opened, thinking, step, handoff, error, finished
    GET  /shots/..., /files/...    screenshots, and the files a run downloaded

Without a runner (the `view` command) it is read-only: past runs only.
Requests that change something must be JSON, so a page on another site cannot start a run with a plain form post.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, HTMLResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .browser import can_show_window, default_channel
from .goals import SESSIONS, SITES, build_task, evidence_for, read_goal
from .runner import Runner, agent_label, agents, default_agent
from .sessions import Sessions
from .store import Store
from .tasks import load_tasks, task_from_dict

WEB = Path(__file__).with_name("web")


def _version() -> str:
    try:
        return version("browser-agent")
    except PackageNotFoundError:
        return "unknown"


class StartRun(BaseModel):
    agent: str = Field("", max_length=200)
    task_id: str | None = Field(None, max_length=120)
    goal: str | None = Field(None, max_length=2000)
    draft: dict[str, Any] | None = None
    rerun: str | None = Field(None, max_length=40)
    session: bool | None = None  # for a rerun: load the site's saved session (after a login hand-off)


class ResumeRun(BaseModel):
    how: Literal["takeover", "session"]
    save_session: bool = False  # after a take-over: save the window's sign-in as the site's session (encrypted)


class Goal(BaseModel):
    goal: str = Field("", max_length=2000)


def _browser_label(channel: str | None = "auto") -> str:
    ch = default_channel() if channel == "auto" else channel
    return "Google Chrome, headless" if ch == "chrome" else "Playwright's Chromium, headless"


def app(db: str | Path | Store, shots: str | Path, runner: Runner | None = None) -> FastAPI:
    store = db if isinstance(db, Store) else Store(db)
    shots = Path(shots).resolve()
    api = FastAPI(title="browser-agent", version=_version())
    api.mount("/static", StaticFiles(directory=WEB), name="static")
    channel = getattr(getattr(runner, "h", None), "channel", "auto")

    def sites() -> dict[str, str]:
        return runner.sites if runner else {}

    def tasks():
        return load_tasks(sites=sites() or None)

    def need_runner() -> Runner:
        if runner is None:
            raise HTTPException(503, "This viewer was started read-only. Start it with `browser-agent serve` to run tasks.")
        return runner

    @api.get("/", response_class=HTMLResponse)
    def index() -> str:
        return (WEB / "sheet.html").read_text(encoding="utf-8")

    @api.get("/healthz")
    def healthz() -> dict[str, Any]:
        return {"status": "ok", "version": _version(), "can_start": runner is not None, "agent": agent_label(default_agent()),
                "sites": sites(), "browser": _browser_label(channel), "running": runner.current if runner else None,
                "waiting": runner.waiting() if runner else 0}

    @api.get("/api/config")
    def config() -> dict[str, Any]:
        return {"version": _version(), "can_start": runner is not None, "agents": agents(), "default_agent": default_agent(),
                "browser": _browser_label(channel), "sites": {k: {"url": v, "label": SITES.get(k, k)} for k, v in sites().items()},
                "sessions": list(SESSIONS), "can_save_sessions": Sessions.key_set(), "can_take_over": runner is not None and can_show_window()}

    @api.get("/api/tasks")
    def task_list() -> list[dict[str, Any]]:
        return [{"id": t.id, "goal": t.goal, "kind": t.kind, "variant": t.variant or "normal", "start": t.start, "session": t.session,
                 "evidence": t.evidence.__dict__, "envelope": t.envelope.__dict__, "api": bool(t.api)} for t in tasks()]

    @api.post("/api/goal")
    def goal(body: Goal) -> dict[str, Any]:
        return read_goal(body.goal).to_dict()

    @api.post("/api/runs", status_code=202)
    def start(body: StartRun) -> dict[str, Any]:
        r = need_runner()
        try:
            if body.rerun:
                try:
                    old = store.run(body.rerun)["run"]
                except KeyError:
                    raise HTTPException(404, "There is no such run to start again.") from None
                if not old.get("task"):
                    raise HTTPException(400, "This run was recorded by an older version and cannot be started again from here.")
                task = task_from_dict(json.loads(old["task"]))
                if body.session:
                    name = next((k for k, url in r.sites.items() if k in SESSIONS and task.start.startswith(url)), None)
                    if name is None:
                        raise HTTPException(400, "There is no saved session for this run's site.")
                    task.session = name
                    if task.evidence.kind == "impossible":
                        # It could not be done only because there was no session. With one, check what the goal asks for.
                        wanted = read_goal(task.goal)
                        if wanted.evidence.get("kind") not in ("", "impossible"):
                            task.evidence = evidence_for(wanted.evidence, name, r.sites)
                source = old.get("source") or "task set"
                run_id = r.submit(task, body.agent or default_agent(), source)
            elif body.task_id:
                task = next((t for t in tasks() if t.id == body.task_id), None)
                if task is None:
                    raise HTTPException(404, f"There is no task {body.task_id!r} in the task set.")
                run_id = r.submit(task, body.agent or default_agent(), "task set")
            else:
                task = build_task(body.goal or "", body.draft or read_goal(body.goal or "").to_dict(), r.sites)
                run_id = r.submit(task, body.agent or default_agent(), "typed goal")
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"id": run_id}

    @api.post("/api/runs/{run_id}/cancel")
    def cancel(run_id: str) -> dict[str, Any]:
        if not need_runner().cancel(run_id):
            raise HTTPException(409, "This run has already finished, so there is nothing to stop.")
        return {"ok": True}

    @api.post("/api/runs/{run_id}/takeover", status_code=202)
    def take_over(run_id: str) -> dict[str, Any]:
        r = need_runner()
        try:
            r.take_over(run_id)
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from None
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from None
        return r.resumable(run_id) or {}

    @api.post("/api/runs/{run_id}/resume", status_code=202)
    def resume(run_id: str, body: ResumeRun) -> dict[str, Any]:
        r = need_runner()
        try:
            r.resume(run_id, body.how, body.save_session)
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"id": run_id}

    @api.get("/api/runs")
    def runs() -> list[dict[str, Any]]:
        return store.runs()

    def live_or_stored(run_id: str) -> tuple[str, Any]:
        live = runner.live.get(run_id) if runner else None
        if live is not None:
            return run_id, live
        try:
            return run_id, store.run(run_id)
        except KeyError:
            raise HTTPException(404, "There is no such run.") from None

    @api.get("/api/runs/{run_id}")
    def run(found: tuple[str, Any] = Depends(live_or_stored)) -> dict[str, Any]:
        run_id, live = found
        data = store.run(run_id) if not isinstance(live, dict) else live
        data["live"] = not isinstance(live, dict) and not live.finished
        data["resumable"] = runner.resumable(run_id) if runner and not data["live"] else None
        return data

    @api.get("/api/runs/{run_id}/events", response_class=EventSourceResponse)
    async def events(request: Request, found: tuple[str, Any] = Depends(live_or_stored)) -> AsyncIterator[ServerSentEvent]:
        run_id, live = found
        if isinstance(live, dict):  # finished before this server started: the whole run at once
            yield ServerSentEvent(event="finished", data=live, id="0")
            return
        seen = int(request.headers.get("last-event-id") or 0)
        while True:
            for e in live.since(seen):
                seen = e.n
                yield ServerSentEvent(event=e.kind, data=e.data, id=str(e.n))
                if e.kind == "finished":
                    return
            if await request.is_disconnected():
                return
            await asyncio.sleep(0.15)

    @api.get("/shots/{path:path}")
    def shot(path: str) -> FileResponse:
        target = (shots / path).resolve()
        if shots not in target.parents or target.suffix != ".png" or not target.exists():
            raise HTTPException(404, "no such screenshot")
        return FileResponse(target, media_type="image/png")

    @api.get("/files/{run_dir}/{name}")
    def download(run_dir: str, name: str) -> FileResponse:
        """A file a run downloaded. Always sent as an attachment: it came from a web site, so it is never rendered here."""
        target = (shots / run_dir / "downloads" / name).resolve()
        if target.parent.parent.parent != shots or target.parent.name != "downloads" or not target.is_file():
            raise HTTPException(404, "no such file")
        return FileResponse(target, media_type="application/octet-stream", filename=target.name)

    return api
