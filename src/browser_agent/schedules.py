"""Schedules: a task or a recipe that runs by itself every so often, and tells a person when it needs one.

The chore behind the design is monthly: "every month someone in operations logs in to six supplier portals". A schedule
runs a task from the task set (with the agent it names) or a recipe (no model) every `every`, inside the console
(`browser-agent serve`), through the same queue, envelope, guard and checker as any run. When a run does not pass, a
notification goes to the person (`--notify`: an ntfy topic, a Slack-style webhook, or any URL that takes a POST) with what
happened and a link to the run in the console. At a login or a bot check the run is waiting there for 30 minutes: the
person opens the link, takes over or loads the saved session, and the same run goes on.

Self-hosted only: the hosted version (PUBLIC_MODE=1) never starts the scheduler. Schedules are kept in
`<data>/schedules.json`; nothing secret is in them (the notification URL is the person's own).
"""

from __future__ import annotations

import json
import logging
import re
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import httpx

log = logging.getLogger("browser_agent.schedules")
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
UNITS = {"m": 60, "h": 3600, "d": 86400, "w": 7 * 86400}
FINAL = {"complete", "correct_refusal", "wrong_completion", "failed", "cancelled", "error", "interrupted"}


def parse_every(text: str) -> int:
    """'30m', '6h', '1d', '1w' -> seconds; at least 5 minutes."""
    m = re.fullmatch(r"\s*(\d+)\s*([mhdw])\s*", text or "")
    if not m:
        raise ValueError("Say how often as a number and a unit: 30m, 6h, 1d or 1w.")
    seconds = int(m.group(1)) * UNITS[m.group(2)]
    if seconds < 300:
        raise ValueError("A schedule runs at most every 5 minutes.")
    return seconds


@dataclass
class Schedule:
    name: str
    every: int  # seconds between runs
    task: str | None = None  # a task id from the task set
    recipe: str | None = None  # or a saved recipe's name
    agent: str = "rules"  # for a task: the stand-in or provider:model (its key comes from the environment)
    notify: str = ""  # where to tell a person when a run does not pass
    next_at: float = 0.0
    last_run: str | None = None
    last_status: str | None = None
    told: bool = True  # whether the last run's outcome has been dealt with (notified, or nothing to say)
    runs: list[str] = field(default_factory=list)


class Schedules:
    """The schedules, in a JSON file in the data folder."""

    def __init__(self, path: Path):
        self.path = Path(path)
        self.lock = threading.Lock()

    def all(self) -> list[Schedule]:
        if not self.path.is_file():
            return []
        data = json.loads(self.path.read_text(encoding="utf-8"))
        return [Schedule(**s) for s in data.get("schedules", [])]

    def save(self, schedules: list[Schedule]) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps({"schedules": [asdict(s) for s in schedules]}, indent=2), encoding="utf-8")
        tmp.replace(self.path)

    def add(self, s: Schedule) -> Schedule:
        if not NAME.match(s.name):
            raise ValueError("A schedule's name is lower-case letters, digits, '-' and '_'.")
        if bool(s.task) == bool(s.recipe):
            raise ValueError("A schedule runs either a task (--task) or a recipe (--recipe).")
        if s.notify and not re.match(r"^https?://", s.notify):
            raise ValueError("--notify takes an http or https address (an ntfy topic such as https://ntfy.sh/your-topic, or a webhook).")
        with self.lock:
            rest = [x for x in self.all() if x.name != s.name]
            s.next_at = s.next_at or time.time()
            self.save([*rest, s])
        return s

    def remove(self, name: str) -> bool:
        with self.lock:
            have = self.all()
            keep = [s for s in have if s.name != name]
            self.save(keep)
            return len(keep) != len(have)


def message(s: Schedule, run: dict[str, Any], link: str) -> tuple[str, str]:
    """The notification for a run that did not pass: a title and a body a person can act on."""
    head = run["run"]
    stop = head.get("handoff")
    stop = json.loads(stop) if isinstance(stop, str) and stop else stop
    ev = (run.get("evidence") or [{}])[-1]
    if stop:
        title = f"browser-agent: '{s.name}' needs you ({stop.get('title', 'a person')})"
        body = f"{stop.get('reason', '')}.\n{stop.get('needs', '')}"
        if stop.get("kind") in ("login", "bot_check"):
            body += "\nThe run is waiting for 30 minutes: open it, take over or load the saved session, and the same run goes on."
    else:
        title = f"browser-agent: '{s.name}' did not pass ({head.get('status')})"
        body = f"The checker: {ev.get('detail') or head.get('error') or head.get('claim') or 'no verdict'}."
    return title, f"{body}\nThe run: {link}"


def notify(url: str, title: str, body: str, client: httpx.Client | None = None) -> bool:
    """POST the message: JSON {"text"} for a Slack-style webhook, plain text with a Title header otherwise (ntfy and most)."""
    try:
        c = client or httpx.Client(timeout=10, follow_redirects=False)
        if "hooks.slack.com" in url:
            r = c.post(url, json={"text": f"*{title}*\n{body}"})
        else:
            r = c.post(url, content=body.encode(), headers={"Title": title.encode("ascii", "replace").decode(), "Content-Type": "text/plain"})
        return r.status_code < 400
    except httpx.HTTPError as exc:
        log.error("the notification for a schedule could not be sent: %s", exc)
        return False


class Scheduler:
    """Starts due schedules on the console's runner and tells a person about the runs that did not pass."""

    def __init__(self, schedules: Schedules, runner: Any, *, recipes: Path, signer: Any, base_url: str, every: float = 30.0,
                 client: httpx.Client | None = None):
        self.schedules, self.runner, self.recipes, self.signer = schedules, runner, Path(recipes), signer
        self.base_url, self.every, self.client = base_url.rstrip("/"), every, client
        self.sent: list[tuple[str, str]] = []  # (title, body) of every notification sent, for the console and the tests
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> Scheduler:
        from . import public

        if public.enabled():
            raise RuntimeError("Schedules are for running yourself; the hosted version does not start them.")

        def loop() -> None:
            while not self._stop.wait(self.every):
                try:
                    self.tick()
                except Exception as exc:  # keep going; say what went wrong
                    log.error("the scheduler's check failed: %s", exc)

        self._thread = threading.Thread(target=loop, name="browser-agent-schedules", daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()

    def tick(self, now: float | None = None) -> list[str]:
        """Start what is due; tell about what finished. Returns the ids of the runs started."""
        now = time.time() if now is None else now
        started = []
        with self.schedules.lock:
            items = self.schedules.all()
            for s in items:
                if s.last_run and not s.told:
                    self._follow(s)
                if now >= s.next_at:
                    try:
                        s.last_run = self._start(s)
                        s.runs = [*s.runs[-19:], s.last_run]
                        s.last_status, s.told = "queued", False
                        started.append(s.last_run)
                    except (ValueError, KeyError) as exc:  # a task or recipe that no longer exists: say so once a period
                        s.last_status = f"not started: {exc}"
                        if s.notify:
                            self._send(s, f"browser-agent: '{s.name}' could not start", str(exc))
                    s.next_at = now + s.every
            self.schedules.save(items)
        return started

    def _start(self, s: Schedule) -> str:
        if s.recipe:
            from .recipe import load

            return self.runner.submit_recipe(load(s.recipe, self.recipes, self.signer), source=f"schedule {s.name}")
        task = next((t for t in self.runner.h_tasks() if t.id == s.task), None)
        if task is None:
            raise ValueError(f"there is no task {s.task!r} in the task set")
        return self.runner.submit(task, s.agent, f"schedule {s.name}")

    def _follow(self, s: Schedule) -> None:
        try:
            run = self.runner.store.run(s.last_run)
        except KeyError:
            s.told = True
            return
        status = run["run"].get("status")
        waiting = self.runner.resumable(s.last_run) is not None
        if status not in FINAL and not waiting:
            return
        s.last_status, s.told = status, True
        stopped = bool(run["run"].get("handoff"))  # a stop needs a person whatever the verdict (a login on a task that could stop)
        if (status in ("complete", "correct_refusal") and not stopped) or not s.notify:
            return
        title, body = message(s, run, f"{self.base_url}/#run/{s.last_run}")
        self._send(s, title, body)

    def _send(self, s: Schedule, title: str, body: str) -> None:
        self.sent.append((title, body))
        notify(s.notify, title, body, self.client)
