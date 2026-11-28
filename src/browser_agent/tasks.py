"""A task: a goal, where to start, what counts as done, and what the agent is allowed to do.

The evidence is checked by plain code after the agent stops (checker.py). The authority
envelope is enforced by plain code before every action (gate.py): the sites the browser
may load anything from, the values the agent may type, and the state-changing buttons it
may press. Anything outside it is refused, whatever the page or the model says.
"""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import yaml


@dataclass
class Evidence:
    kind: str  # file | text | state | answer | impossible
    pattern: str = ""  # file: a glob for the downloaded file's name; text and answer: a regular expression
    mime: str = ""  # file: the type the bytes must be (checked from their content, not the name)
    min_bytes: int = 1
    bound_to: str = ""  # text: "METHOD /path" of a request that must have succeeded during the run
    url: str = ""  # state: where to read the backend state
    path: str = ""  # state: dotted path into the JSON
    equals: Any = None  # state and answer: the value it must have


@dataclass
class Envelope:
    origins: list[str]  # where the browser may load anything from
    may_type: list[str] = field(default_factory=list)  # the only values the agent may type ("*" for any)
    may_press: list[str] = field(default_factory=list)  # state-changing buttons it may press, by accessible name
    irreversible_allowed: bool = False  # payments, deletions: still need a person's yes when allowed
    may_send: list[str] = field(default_factory=list)  # "METHOD /path" requests that may go without a press (a site that reads with POST)


@dataclass
class Task:
    id: str
    goal: str
    start: str  # the URL the browser opens
    evidence: Evidence
    envelope: Envelope
    kind: str = "browse"  # what the stand-in policy and the router know the task as
    inputs: dict[str, str] = field(default_factory=dict)
    session: str | None = None  # a prepared session file (cookies), loaded into the fresh profile
    variant: str = ""  # a note for the score table (trap, injected, ...)
    api: dict[str, Any] | None = None  # for the router: which adapter, with which arguments


DEFAULT_TASKS = Path(__file__).with_name("tasks.yaml")


def load_tasks(path: str | Path = DEFAULT_TASKS, sites: dict[str, str] | None = None) -> list[Task]:
    """Read tasks, filling {portal}, {account}, {reports} and {outside} with where the sites run."""
    text = Path(path).read_text(encoding="utf-8")
    for name, base in ((k, v) for k, v in (sites or {}).items() if isinstance(v, str)):
        text = text.replace("{" + name + "}", base.rstrip("/"))
    data = yaml.safe_load(text)
    out = []
    for t in data["tasks"]:
        t = dict(t)
        t["evidence"] = Evidence(**t["evidence"])
        t["envelope"] = Envelope(**t["envelope"])
        out.append(Task(**t))
    return out


def task_to_dict(task: Task) -> dict[str, Any]:
    return asdict(task)


def task_summary(t: Task) -> dict[str, Any]:
    """A task as the console lists it (GET /api/tasks, and the replay's start page)."""
    return {"id": t.id, "goal": t.goal, "kind": t.kind, "variant": t.variant or "normal", "start": t.start, "session": t.session,
            "evidence": t.evidence.__dict__, "envelope": t.envelope.__dict__, "api": bool(t.api)}


def task_from_dict(data: dict[str, Any]) -> Task:
    """The inverse of task_to_dict: a task stored with a run, so the run can be started again."""
    d = dict(data)
    d["evidence"] = Evidence(**d["evidence"])
    d["envelope"] = Envelope(**d["envelope"])
    return Task(**d)
