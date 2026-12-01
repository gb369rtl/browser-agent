"""What a run leaves behind: tasks, steps and evidence, in SQLite."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
from dataclasses import asdict
from pathlib import Path
from typing import Any

SCHEMA = """
create table if not exists runs (
  id text primary key, task_id text not null, goal text, site text, evidence text, route text, status text,
  steps integer default 0, cost_usd real, model text, started real, ended real, outcome text, claim text
);
create table if not exists steps (
  run_id text not null, n integer not null, action text, ref text, args text, target text, page_hash text, url text,
  snapshot text, screenshot text, result text, guard text, ms real, input_tokens integer, output_tokens integer
);
create table if not exists evidence (
  run_id text not null, passed integer not null, detail text, found text
);
"""

# Columns added after the first release. A database written by an older version gets them on open.
ADDED = {
    "runs": {
        "task": "text",  # the whole task (JSON), so the run can be started again
        "envelope": "text",  # the authority envelope the run was held to (JSON)
        "source": "text",  # "task set" or "typed goal"
        "variant": "text",  # normal | trap | injected | stop | api, from the task set
        "run_dir": "text",  # the folder under runs/ with this run's screenshots and downloads
        "start_url": "text", "start_snapshot": "text", "start_screenshot": "text",  # the first page, before any action
        "start_refused": "text",  # sites the network guard refused while the first page loaded (JSON list)
        "handoff": "text",  # why a person is needed, and what they must do (JSON), when the run stopped for one
        "error": "text",  # a sentence, when the run broke rather than finished
        "tokens_in": "integer", "tokens_out": "integer",  # the model's tokens over the whole run
        "cap_usd": "real",  # the cost cap the run was held to (public mode: the visitor's)
    },
    "steps": {
        "gate": "text",  # the gate's decision on this action: allow | block | handoff | off
        "refused": "text",  # origins the network guard refused during this step (JSON list)
    },
}


class Store:
    recorder: Any = None  # record.Recorder: seals each run's signed record when the run ends

    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        for table, columns in ADDED.items():
            have = {r["name"] for r in self.db.execute(f"pragma table_info({table})")}
            for name, kind in columns.items():
                if name not in have:
                    self.db.execute(f"alter table {table} add column {name} {kind}")
        self.db.commit()
        self.lock = threading.Lock()

    def _run(self, sql: str, args: tuple) -> sqlite3.Cursor:
        with self.lock:
            cur = self.db.execute(sql, args)
            self.db.commit()
            return cur

    @staticmethod
    def _value(v: Any) -> Any:
        return json.dumps(v, default=str) if isinstance(v, (dict, list)) else v

    def start(self, run_id: str, task, model: str, status: str = "running", **extra: Any) -> None:
        """Record a run. Called again for a run that was queued, it marks it running and keeps what was recorded."""
        fields = {"task_id": task.id, "goal": task.goal, "site": task.start, "evidence": json.dumps(task.evidence.__dict__, default=str),
                  "envelope": json.dumps(task.envelope.__dict__, default=str), "task": json.dumps(asdict(task), default=str),
                  "variant": task.variant or "normal", "model": model, "started": time.time(), "status": status,
                  **{k: self._value(v) for k, v in extra.items()}}
        cols = ", ".join(fields)
        updates = ", ".join(f"{k} = excluded.{k}" for k in fields if k not in ("source",))
        self._run(f"insert into runs (id, {cols}) values (?, {', '.join('?' * len(fields))}) on conflict(id) do update set {updates}",
                  (run_id, *fields.values()))

    def update(self, run_id: str, **fields: Any) -> None:
        for k, v in fields.items():  # keys come from code, never from input
            self._run(f"update runs set {k} = ? where id = ?", (self._value(v), run_id))

    def step(self, run_id: str, n: int, **f: Any) -> dict[str, Any]:
        """Insert a step and return it as GET /api/runs/{id} would show it."""
        cols = ["run_id", "n", *f]
        vals = [run_id, n, *(self._value(v) for v in f.values())]
        cur = self._run(f"insert into steps ({', '.join(cols)}) values ({', '.join('?' * len(cols))})", tuple(vals))
        with self.lock:
            return dict(self.db.execute("select * from steps where rowid = ?", (cur.lastrowid,)).fetchone())

    def clear_evidence(self, run_id: str) -> None:
        """A run that goes on after a hand-off is checked again at its new end; its first verdict is dropped."""
        self._run("delete from evidence where run_id = ?", (run_id,))

    def evidence(self, run_id: str, passed: bool, detail: str, found: dict) -> None:
        self._run("insert into evidence values (?,?,?,?)", (run_id, int(passed), detail, json.dumps(found, default=str)))

    def runs(self) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.db.execute(
                "select id, task_id, goal, status, outcome, steps, model, started, ended, source, variant, handoff, error "
                "from runs order by started desc")]

    def run(self, run_id: str) -> dict[str, Any]:
        with self.lock:
            head = self.db.execute("select * from runs where id = ?", (run_id,)).fetchone()
            if head is None:
                raise KeyError(run_id)
            steps = [dict(r) for r in self.db.execute("select * from steps where run_id = ? order by n, rowid", (run_id,))]
            ev = [dict(r) for r in self.db.execute("select * from evidence where run_id = ?", (run_id,))]
            return {"run": dict(head), "steps": steps, "evidence": ev}

    def delete(self, run_id: str) -> None:
        """Forget a run: its row, steps and evidence (public mode, when the visitor's session ends)."""
        for table, col in (("steps", "run_id"), ("evidence", "run_id"), ("runs", "id")):
            self._run(f"delete from {table} where {col} = ?", (run_id,))

    def interrupted(self) -> int:
        """Runs left queued or running by a process that stopped: mark them, so none is shown as still going."""
        cur = self._run("update runs set status = 'interrupted', outcome = 'interrupted', "
                        "error = 'The server stopped before this run finished.' where status in ('queued', 'running')", ())
        return cur.rowcount
