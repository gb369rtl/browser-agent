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

In public mode (PUBLIC_MODE=1, public.py) it is the hosted version a visitor uses with their own key:

    GET  /api/public/status        busy or free, this session's state, runs left this hour, the limits
    POST /api/key/check            the key in the X-Anthropic-Key header, checked with Anthropic's free model list
    POST /api/session/end          delete this session's runs, screenshots and downloads now

Every run belongs to the session (a cookie with a random id, never a key) that started it: the run list, a run, its
events, screenshots and files answer that session only. Runs need the key in the X-Anthropic-Key header when a
model drives them; tasks stay on the demo sites; one run at a time; 10 an hour from one address. Every page gets a
Content-Security-Policy, errors never carry a stack trace, and the access log has no headers or query strings.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import zipfile
from collections.abc import AsyncIterator
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from typing import Any, Literal

from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse
from fastapi.sse import EventSourceResponse, ServerSentEvent
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .browser import can_show_window, default_channel
from . import public as pub
from .goals import SESSIONS, SITES, build_task, evidence_for, read_goal
from .record import BUNDLE
from .runner import STAND_INS, Runner, agent_label, agents, default_agent
from .sessions import Sessions
from .store import Store
from .tasks import load_tasks, task_from_dict, task_summary

WEB = Path(__file__).with_name("web")
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'self'; frame-ancestors 'none'")
access_log = logging.getLogger("browser_agent.access")
log = logging.getLogger("browser_agent.server")


def _version() -> str:
    try:
        return version("browser-agent")
    except PackageNotFoundError:
        return "unknown"


class StartRun(BaseModel):
    agent: str = Field("", max_length=200)
    cap_usd: float | None = None  # public mode: the run stops once its cost on the visitor's key passes this
    task_id: str | None = Field(None, max_length=120)
    goal: str | None = Field(None, max_length=2000)
    draft: dict[str, Any] | None = None
    rerun: str | None = Field(None, max_length=40)
    session: bool | None = None  # for a rerun: load the site's saved session (after a login hand-off)
    ask_before_changes: bool = False  # exact approvals: wait for a person's yes on the exact request before any change is sent


class Answer(BaseModel):
    approve: bool


class ResumeRun(BaseModel):
    how: Literal["takeover", "session"]
    save_session: bool = False  # after a take-over: save the window's sign-in as the site's session (encrypted)


class Goal(BaseModel):
    goal: str = Field("", max_length=2000)


def _browser_label(channel: str | None = "auto") -> str:
    ch = default_channel() if channel == "auto" else channel
    return "Google Chrome, headless" if ch == "chrome" else "Playwright's Chromium, headless"


def app(db: str | Path | Store, shots: str | Path, runner: Runner | None = None, public: pub.Public | None = None) -> FastAPI:
    """public: the hosted version's state (public.Public); None for the console a person runs for themselves."""
    store = db if isinstance(db, Store) else Store(db)
    shots = Path(shots).resolve()
    api = FastAPI(title="browser-agent", version=_version(), docs_url=None if public else "/docs",
                  redoc_url=None if public else "/redoc", openapi_url=None if public else "/openapi.json")
    api.mount("/static", StaticFiles(directory=WEB), name="static")
    channel = getattr(getattr(runner, "h", None), "channel", "auto")

    @api.middleware("http")
    async def guard(request: Request, call_next):
        """Every response: security headers. Public mode: the session cookie, a body-size limit, and an access log line with
        the method, path and status only (no headers, no query string, no address)."""
        started, new = time.perf_counter(), None
        if public is not None:
            try:
                size = int(request.headers.get("content-length") or 0)
            except ValueError:
                size = pub.MAX_BODY + 1
            if size > pub.MAX_BODY:
                return JSONResponse({"detail": "That request is too large."}, status_code=413)
            sid = request.cookies.get(pub.COOKIE)
            visitor = public.visitors.get(sid)
            request.state.lost = bool(sid) and visitor is None
            if visitor is None and (request.url.path == "/" or request.url.path.startswith("/api/")):
                visitor = new = public.new_visitor()
            request.state.visitor = visitor
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = CSP
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith("/api/"):
            response.headers["Cache-Control"] = "no-store"
        if new is not None:
            https = request.headers.get("x-forwarded-proto", request.url.scheme) == "https"
            response.set_cookie(pub.COOKIE, new.id, httponly=True, samesite="strict", secure=https, path="/")
        if public is not None:
            access_log.info("%s %s %s %.0f ms", request.method, request.url.path, response.status_code, (time.perf_counter() - started) * 1000)
        return response

    if public is not None:
        @api.exception_handler(RequestValidationError)
        async def not_understood(request: Request, exc: RequestValidationError) -> JSONResponse:
            return JSONResponse({"detail": "That request was not understood: it must be JSON in the form this page sends."}, status_code=422)

        @api.exception_handler(Exception)
        async def broke(request: Request, exc: Exception) -> JSONResponse:
            log.error("%s %s failed: %s: %s", request.method, request.url.path, type(exc).__name__, pub.redact(exc))
            return JSONResponse({"detail": "Something went wrong on the server. Try again; if it keeps happening, start a new run."},
                                status_code=500)

    def visitor(request: Request) -> pub.Visitor | None:
        return getattr(request.state, "visitor", None)

    def mine(request: Request, run_id: str) -> None:
        """Public mode: 404 unless this session started the run (410 when the session it belonged to is gone)."""
        if public is None or public.owns(visitor(request), run_id):
            return
        if getattr(request.state, "lost", False):
            raise HTTPException(410, "Your session ended, so its runs were deleted: it was idle for 30 minutes, you ended it, or "
                                     "the server restarted. Start a new run.")
        raise HTTPException(404, "There is no such run in this session. Runs are kept for the session that started them, and "
                                 "deleted when it ends.")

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
        if public is not None:
            return {"status": "ok", "version": _version(), "public": True, "can_start": runner is not None,
                    "busy": bool(runner and runner.busy()), "browser": _browser_label(channel)}
        return {"status": "ok", "version": _version(), "can_start": runner is not None, "agent": agent_label(default_agent()),
                "sites": sites(), "browser": _browser_label(channel), "running": runner.current if runner else None,
                "waiting": runner.waiting() if runner else 0}

    @api.get("/api/config")
    def config() -> dict[str, Any]:
        out = {"version": _version(), "can_start": runner is not None, "agents": agents(), "default_agent": default_agent(),
               "browser": _browser_label(channel), "sites": {k: {"url": v, "label": SITES.get(k, k)} for k, v in sites().items()},
               "sessions": list(SESSIONS), "can_save_sessions": Sessions.key_set(), "can_take_over": runner is not None and can_show_window()}
        out["redact"] = bool(getattr(getattr(runner, "h", None), "redact", False))
        signer = getattr(getattr(store, "recorder", None), "signer", None)
        out["record_key"] = {"id": signer.id, "public_key": signer.public_b64} if signer else None
        if public is not None:  # the visitor's key, not the server's: no provider is offered from the environment
            out |= {"agents": [a for a in agents() if a["kind"] != "model"] +
                    [{"id": "anthropic", "label": "Claude, with your Anthropic key", "kind": "model", "available": True, "key": "your key",
                      "model": pub.DEFAULT_MODEL, "note": "Every step is one call to Anthropic with your key, priced at Anthropic's rates."}],
                    "default_agent": f"anthropic:{pub.DEFAULT_MODEL}", "can_save_sessions": False, "can_take_over": False,
                    "public": pub.config()}
        return out

    @api.get("/api/tasks")
    def task_list() -> list[dict[str, Any]]:
        return [task_summary(t) for t in tasks()]

    @api.post("/api/goal")
    def goal(body: Goal) -> dict[str, Any]:
        out = read_goal(body.goal).to_dict()
        if public is not None and runner is not None:
            try:
                pub.refuse_outside(body.goal, public.demo)
            except ValueError as exc:
                out["refused"] = str(exc)
        return out

    def visitor_key(request: Request) -> str | None:
        try:
            return pub.read_key(request.headers.get(pub.KEY_HEADER))
        except pub.Refused as exc:
            raise HTTPException(exc.status, str(exc)) from None

    def visitor_model(request: Request, agent: str, key: str | None) -> tuple[Any, str | None]:
        """Public mode: (the model with the visitor's key, the key), or (None, None) for a stand-in. Checks the key with
        Anthropic first, which costs nothing, so a bad key is said before anything runs."""
        agent = (agent or "").strip()
        if agent in STAND_INS:
            return None, None
        provider, _, model = agent.partition(":")
        if provider != "anthropic" or model not in pub.MODELS:
            raise HTTPException(400, f"Choose the stand-in, or Claude with your key: {', '.join(pub.MODELS.values())}.")
        if not key:
            raise HTTPException(400, "Type your Anthropic API key to run Claude, or try the stand-in, which needs no key.")
        address = pub.client_address(request.headers, request.client.host if request.client else None)
        if not public.key_checks.take(address):
            raise HTTPException(429, "Too many key checks from your address this hour. Try again later.")
        try:
            pub.check_key(key)
            return pub.visitor_llm(model, key), key
        except pub.Refused as exc:
            raise HTTPException(exc.status, str(exc)) from None

    @api.post("/api/key/check")
    def key_check(request: Request) -> dict[str, Any]:
        if public is None:
            raise HTTPException(404, "Keys are typed into the page only on the hosted version.")
        key = visitor_key(request)
        if not key:
            raise HTTPException(400, "Type your Anthropic API key first.")
        address = pub.client_address(request.headers, request.client.host if request.client else None)
        if not public.key_checks.take(address):
            raise HTTPException(429, "Too many key checks from your address this hour. Try again later.")
        try:
            models = pub.check_key(key)
        except pub.Refused as exc:
            raise HTTPException(exc.status, str(exc)) from None
        return {"ok": True, "models": [{"id": m, "label": pub.MODELS[m]} for m in models]}

    @api.get("/api/public/status")
    def public_status(request: Request) -> dict[str, Any]:
        if public is None:
            raise HTTPException(404, "This is not the hosted version.")
        v = visitor(request)
        busy = public.busy_for()
        address = pub.client_address(request.headers, request.client.host if request.client else None)
        return {"busy": busy is not None, "busy_for_s": None if busy is None else round(busy),
                "session": "lost" if getattr(request.state, "lost", False) else "continuing" if v and v.runs else "new",
                "runs_left": public.per_address.left(address), "limits": pub.LIMITS}

    @api.post("/api/session/end")
    def end_session(request: Request) -> JSONResponse:
        if public is None:
            raise HTTPException(404, "Sessions exist only on the hosted version.")
        v = visitor(request)
        gone = public.end(v.id) if v else 0
        response = JSONResponse({"ok": True, "deleted_runs": gone})
        response.delete_cookie(pub.COOKIE, path="/")
        return response

    @api.post("/api/runs", status_code=202)
    def start(body: StartRun, request: Request) -> dict[str, Any]:
        r = need_runner()
        llm = key = None
        limits: dict[str, Any] | None = None
        if public is not None:
            if public.runner.busy():
                raise HTTPException(503, busy_sentence(), headers={"Retry-After": "60"})
            address = pub.client_address(request.headers, request.client.host if request.client else None)
            if public.per_address.left(address) <= 0:
                raise HTTPException(429, f"That is {pub.RUNS_PER_HOUR} runs from your address in the last hour, the most this server "
                                         "allows. Try again later, or run it yourself (the Quick start in the README).")
            try:
                cap = pub.cap(body.cap_usd)
            except pub.Refused as exc:
                raise HTTPException(exc.status, str(exc)) from None
            llm, key = visitor_model(request, body.agent, visitor_key(request))
            limits = {"max_steps": pub.MAX_STEPS, "time_limit": pub.MAX_SECONDS, "turn_max_tokens": pub.TURN_MAX_TOKENS,
                      "budget_usd": cap if llm is not None else None}
        try:
            if body.rerun:
                if public is not None:
                    mine(request, body.rerun)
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
            elif body.task_id:
                task = next((t for t in tasks() if t.id == body.task_id), None)
                if task is None:
                    raise HTTPException(404, f"There is no task {body.task_id!r} in the task set.")
                source = "task set"
            else:
                if public is not None:
                    pub.refuse_outside(body.goal or "", public.demo)
                task = build_task(body.goal or "", body.draft or read_goal(body.goal or "").to_dict(), r.sites)
                source = "typed goal"
            if public is None:
                run_id = r.submit(task, body.agent or default_agent(), source, ask=body.ask_before_changes)
            else:
                pub.task_ok(task, public.demo)
                with public.lock:  # "is it free?" and "start it" together, so two visitors cannot both start
                    if r.busy():
                        raise HTTPException(503, busy_sentence(), headers={"Retry-After": "60"})
                    address = pub.client_address(request.headers, request.client.host if request.client else None)
                    if not public.per_address.take(address):
                        raise HTTPException(429, f"That is {pub.RUNS_PER_HOUR} runs from your address in the last hour. Try again later.")
                    run_id = r.submit(task, body.agent, source, llm=llm, limits=limits, key=key, ask=body.ask_before_changes)
                    visitor(request).runs.append(run_id)
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        finally:
            llm = key = None  # held by the run now, if one started
        return {"id": run_id}

    def busy_sentence() -> str:
        for_s = public.busy_for() if public else None
        since = f" (it started {round(for_s)} s ago; a run stops after {pub.MAX_SECONDS // 60} minutes at most)" if for_s else ""
        return (f"Busy: another visitor's run is going on{since}, and this server runs one at a time. Try again in a minute.")

    @api.post("/api/runs/{run_id}/approve")
    def approve(run_id: str, body: Answer, request: Request) -> dict[str, Any]:
        """A person's answer to the change a run is waiting on: approve sends exactly the request shown, and nothing else."""
        r = need_runner()
        mine(request, run_id)
        try:
            r.answer(run_id, body.approve)
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from None
        return {"ok": True, "approved": body.approve}

    @api.post("/api/runs/{run_id}/cancel")
    def cancel(run_id: str, request: Request) -> dict[str, Any]:
        mine(request, run_id)
        if not need_runner().cancel(run_id):
            raise HTTPException(409, "This run has already finished, so there is nothing to stop.")
        return {"ok": True}

    @api.post("/api/runs/{run_id}/takeover", status_code=202)
    def take_over(run_id: str, request: Request) -> dict[str, Any]:
        mine(request, run_id)
        if public is not None:
            raise HTTPException(400, "The hosted version has no browser window to hand over: resume with the saved session instead.")
        r = need_runner()
        try:
            r.take_over(run_id)
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from None
        except (ValueError, RuntimeError) as exc:
            raise HTTPException(400, str(exc)) from None
        return r.resumable(run_id) or {}

    @api.post("/api/runs/{run_id}/resume", status_code=202)
    def resume(run_id: str, body: ResumeRun, request: Request) -> dict[str, Any]:
        mine(request, run_id)
        r = need_runner()
        llm = key = None
        if public is not None:
            if body.how != "session" or body.save_session:
                raise HTTPException(400, "On the hosted version a run goes on with the saved session.")
            held = r._held(run_id)
            if held is not None and held.llm.provider == "anthropic":
                key = visitor_key(request)
                if not key:
                    raise HTTPException(400, "Your key is needed again to go on: it is not kept while a run waits for a person. "
                                             "Type it above, then resume.")
                llm, key = visitor_model(request, held.llm.spec, key)
        try:
            if public is not None:
                with public.lock:
                    if r.busy():
                        raise HTTPException(503, busy_sentence(), headers={"Retry-After": "60"})
                    r.resume(run_id, body.how, False, llm=llm, key=key)
            else:
                r.resume(run_id, body.how, body.save_session)
        except LookupError as exc:
            raise HTTPException(409, str(exc)) from None
        except ValueError as exc:
            raise HTTPException(400, str(exc)) from None
        return {"id": run_id}

    @api.get("/api/runs")
    def runs(request: Request) -> list[dict[str, Any]]:
        if public is not None:
            v = visitor(request)
            return [r for r in store.runs() if v is not None and r["id"] in v.runs]
        return store.runs()

    def live_or_stored(run_id: str, request: Request) -> tuple[str, Any]:
        mine(request, run_id)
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
        data["record"] = record_info(data) if not data["live"] else None
        data["approval"] = runner.waiting_approval(run_id) if runner else None
        if public is not None and data["resumable"]:
            data["resumable"]["can_take_over"] = False  # nobody at this server's screen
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

    def record_path(head: dict[str, Any]) -> Path:
        folder = head.get("run_dir") or f"{head['id']}-{head.get('task_id', 'task')}"[:96]
        return shots / folder / BUNDLE

    def record_info(data: dict[str, Any]) -> dict[str, Any] | None:
        """The run's sealed record, if it has one: where to download it and the key that signed it."""
        path = record_path(data["run"])
        if not path.is_file():
            return None
        try:
            with zipfile.ZipFile(path) as z:
                signed = json.loads(z.read("record.sig"))
        except (OSError, ValueError, KeyError, zipfile.BadZipFile):
            return None
        return {"url": f"api/runs/{data['run']['id']}/record", "key_id": signed.get("key_id"), "bytes": path.stat().st_size}

    @api.get("/api/runs/{run_id}/record")
    def record(run_id: str, request: Request) -> FileResponse:
        """The run's signed, hash-chained record (record.py), as a download. `browser-agent verify` checks it."""
        mine(request, run_id)
        try:
            head = store.run(run_id)["run"]
        except KeyError:
            raise HTTPException(404, "There is no such run.") from None
        path = record_path(head)
        if not path.is_file():
            raise HTTPException(404, "This run has no sealed record yet: it is sealed when the run ends.")
        return FileResponse(path, media_type="application/zip", filename=f"browser-agent-run-{run_id}.zip")

    def mine_dir(request: Request, run_dir: str) -> None:
        """Public mode: a run's folder is named "<run id>-<task id>"; only the session that owns the run may read it."""
        if public is not None and not public.owns(visitor(request), run_dir.split("-", 1)[0]):
            raise HTTPException(404, "no such file")

    @api.get("/shots/{path:path}")
    def shot(path: str, request: Request) -> FileResponse:
        mine_dir(request, path.split("/", 1)[0])
        target = (shots / path).resolve()
        if shots not in target.parents or target.suffix != ".png" or not target.exists():
            raise HTTPException(404, "no such screenshot")
        return FileResponse(target, media_type="image/png")

    @api.get("/files/{run_dir}/{name}")
    def download(run_dir: str, name: str, request: Request) -> FileResponse:
        """A file a run downloaded. Always sent as an attachment: it came from a web site, so it is never rendered here."""
        mine_dir(request, run_dir)
        target = (shots / run_dir / "downloads" / name).resolve()
        if target.parent.parent.parent != shots or target.parent.name != "downloads" or not target.is_file():
            raise HTTPException(404, "no such file")
        return FileResponse(target, media_type="application/octet-stream", filename=target.name)

    return api
