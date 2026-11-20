"""What a run leaves behind: tasks, steps and evidence, in SQLite."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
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


class Store:
    def __init__(self, path: str | Path = ":memory:"):
        if path != ":memory:":
            Path(path).parent.mkdir(parents=True, exist_ok=True)
        self.db = sqlite3.connect(str(path), check_same_thread=False)
        self.db.row_factory = sqlite3.Row
        self.db.executescript(SCHEMA)
        self.lock = threading.Lock()

    def _run(self, sql: str, args: tuple) -> None:
        with self.lock:
            self.db.execute(sql, args)
            self.db.commit()

    def start(self, run_id: str, task, model: str) -> None:
        self._run("insert into runs (id, task_id, goal, site, evidence, model, started, status) values (?,?,?,?,?,?,?,?)",
                  (run_id, task.id, task.goal, task.start, json.dumps(task.evidence.__dict__, default=str), model, time.time(), "running"))

    def update(self, run_id: str, **fields: Any) -> None:
        for k, v in fields.items():  # keys come from code, never from input
            self._run(f"update runs set {k} = ? where id = ?", (json.dumps(v, default=str) if isinstance(v, (dict, list)) else v, run_id))

    def step(self, run_id: str, n: int, **f: Any) -> None:
        cols = ["run_id", "n", *f]
        vals = [run_id, n, *(json.dumps(v, default=str) if isinstance(v, (dict, list)) else v for v in f.values())]
        self._run(f"insert into steps ({', '.join(cols)}) values ({', '.join('?' * len(cols))})", tuple(vals))

    def evidence(self, run_id: str, passed: bool, detail: str, found: dict) -> None:
        self._run("insert into evidence values (?,?,?,?)", (run_id, int(passed), detail, json.dumps(found, default=str)))

    def runs(self) -> list[dict[str, Any]]:
        with self.lock:
            return [dict(r) for r in self.db.execute("select * from runs order by started desc")]

    def run(self, run_id: str) -> dict[str, Any]:
        with self.lock:
            head = self.db.execute("select * from runs where id = ?", (run_id,)).fetchone()
            if head is None:
                raise KeyError(run_id)
            steps = [dict(r) for r in self.db.execute("select * from steps where run_id = ? order by n", (run_id,))]
            ev = [dict(r) for r in self.db.execute("select * from evidence where run_id = ?", (run_id,))]
            return {"run": dict(head), "steps": steps, "evidence": ev}
