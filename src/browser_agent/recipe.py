"""Verified recipes: record a run that passed once, replay it with no model, under the same envelope, checked every time.

A run that a checker passed is saved as a recipe: its task (goal, start page, envelope, evidence) and the steps that
did something, each with the element it acted on named the way a person would find it again: its role, its name, and
the items it sits in on the page (`row "INV-2302 14 Nov 2026 780.00"` > `cell` > `link "Download PDF"`).

A replay (`replay`) opens a fresh browser under the recipe's envelope and repeats the steps through GuardedRun, so the
gate, the network guard and the page stops apply exactly as in a model's run. Before each step it finds the element
again by role, name and context. When the page has changed (the element is gone, its context differs, two now match,
the page is not the one the step was on, or the gate refuses the step) the replay stops with a hand-off instead of
guessing, and says where. When every step replays, the checker still tests the evidence: a replay that went through the
motions but changed nothing is a wrong completion, not a success. That is what DESIGN.md's objection to recorded
scripts ("they fail silently") lacked.

A recipe is signed with this machine's record key when it is saved (record.py), and a replay refuses one that does not
verify: a recipe is a pre-approved envelope plus actions, so one edited afterwards (by a person or by a model with a
shell) is not run.
"""

from __future__ import annotations

import base64
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from .agent import RunResult, _handoff
from .guarded import GuardedRun
from .record import Signer, canonical, key_id
from .tasks import Task, task_from_dict

FORMAT = "browser-agent recipe 1"
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
LINE = re.compile(r'^\[(e\d+)\] ( *)(\S+)(?: "((?:[^"\\]|\\.)*)")?')
SKIP = {"look", "find", "budget", "stop", "resume", "thinking"}  # steps that change nothing, or are not the driver's


class RecipeError(ValueError):
    """A recipe that cannot be saved or run, in a sentence."""


# ---- the page list as a tree -----------------------------------------------------------------------------------------
def parse(page: str) -> list[dict[str, Any]]:
    """The reader's list ("[e12]   link \"Download PDF\"") as items with ref, depth, role, name."""
    items = []
    for line in page.splitlines():
        m = LINE.match(line)
        if m:
            items.append({"ref": m.group(1), "depth": len(m.group(2)) // 2, "role": m.group(3),
                          "name": (m.group(4) or "").replace('\\"', '"')})
    return items


def context(items: list[dict[str, Any]], i: int) -> list[list[str]]:
    """The items an item sits in, outermost first, as [role, name]."""
    chain, depth = [], items[i]["depth"]
    for j in range(i - 1, -1, -1):
        if items[j]["depth"] < depth:
            chain.append([items[j]["role"], items[j]["name"]])
            depth = items[j]["depth"]
            if depth == 0:
                break
    return chain[::-1]


def describe_target(page: str, ref: str) -> dict[str, Any] | None:
    """How to find the element behind `ref` again: role, name, context, and which of the identical ones it was."""
    items = parse(page)
    at = next((i for i, it in enumerate(items) if it["ref"] == ref), None)
    if at is None:
        return None
    it, ctx = items[at], context(items, at)
    same = [i for i, x in enumerate(items) if x["role"] == it["role"] and x["name"] == it["name"] and context(items, i) == ctx]
    return {"role": it["role"], "name": it["name"], "context": ctx, "index": same.index(at)}


def locate(page: str, target: dict[str, Any]) -> tuple[str | None, str]:
    """The element's reference on the page now, or None and what is different."""
    items = parse(page)
    named = [i for i, x in enumerate(items) if x["role"] == target["role"] and x["name"] == target["name"]]
    what = f"{target['role']} '{target['name']}'"
    if target.get("context"):
        inside = " > ".join(f"{r} '{n}'" if n else r for r, n in target["context"][-2:])
        what += f" in {inside}"
    if not named:
        return None, f"there is no {what} on the page any more"
    same = [i for i in named if context(items, i) == target.get("context", [])]
    if not same:
        return None, f"{what} is not where it was: the page around it has changed"
    index = int(target.get("index", 0))
    if index >= len(same):
        return None, f"there are fewer of {what} than when the recipe was recorded"
    return items[same[index]]["ref"], ""


# ---- saving -------------------------------------------------------------------------------------------------------------
def from_run(run: dict[str, Any], name: str) -> dict[str, Any]:
    """A recipe from a run the checker passed (store.run(run_id)). Raises RecipeError with a sentence when it cannot be one."""
    head, steps = run["run"], run["steps"]
    if not NAME.match(name or ""):
        raise RecipeError("A recipe's name is lower-case letters, digits, '-' and '_', such as 'invoice-november'.")
    if head.get("status") != "complete" or head.get("outcome") != "done":
        raise RecipeError(f"Only a run the checker passed after the driver said done can become a recipe; this one is "
                          f"{head.get('status') or 'unfinished'} ({head.get('outcome') or 'no outcome'}).")
    if not head.get("task"):
        raise RecipeError("This run does not have its task stored, so it cannot be replayed.")
    if any(s.get("gate") in ("handoff", "person") or s["action"] in ("stop", "resume") for s in steps):
        raise RecipeError("This run stopped for a person along the way. A recipe replays runs that finished without one: "
                          "save a session for the site, run the task again, and save that run.")
    page, url = head.get("start_snapshot") or "", head.get("start_url") or ""
    out: list[dict[str, Any]] = []
    for s in steps:
        args = _json(s.get("args")) or {}
        if s["action"] == "done":
            out.append({"action": "done", "claim": str(args.get("evidence", "")), **({"answer": args["answer"]} if args.get("answer") else {})})
            break
        ok = s.get("gate") == "allow" and not str(s.get("result") or "").startswith(("Error", "Refused"))
        if ok and s["action"] not in SKIP:
            step: dict[str, Any] = {"action": s["action"], "on": urlsplit(url).path or "/"}
            step["args"] = {k: v for k, v in args.items() if k != "ref"}
            if args.get("ref"):
                target = describe_target(page, str(args["ref"]))
                if target is None:
                    raise RecipeError(f"Step {s['n']} acted on [{args['ref']}], which is not on the page the run recorded before it.")
                step["target"] = target
            out.append(step)
        if s.get("snapshot"):
            page, url = s["snapshot"], s.get("url") or url
    if not out or out[-1]["action"] != "done":
        raise RecipeError("This run has no 'done' step to end the recipe with.")
    task = _json(head["task"])
    return {"recipe": FORMAT, "name": name, "goal": head.get("goal"), "from_run": head["id"], "driver": head.get("model"),
            "saved": time.strftime("%Y-%m-%d %H:%M:%S %z"), "task": task, "steps": out}


def sign(recipe: dict[str, Any], signer: Signer) -> dict[str, Any]:
    body = {k: v for k, v in recipe.items() if k != "signature"}
    return {**body, "signature": {"key_id": signer.id, "public_key": signer.public_b64,
                                  "ed25519": base64.b64encode(signer.sign(canonical(body))).decode()}}


def save(recipe: dict[str, Any], folder: Path, signer: Signer) -> Path:
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"{recipe['name']}.yaml"
    path.write_text("# A browser-agent recipe: replay it with `browser-agent recipe run " + recipe["name"] + "`. It is signed; an edited copy is "
                    "refused.\n" + yaml.safe_dump(sign(recipe, signer), sort_keys=False, allow_unicode=True, width=140), encoding="utf-8")
    return path


def load(path_or_name: str | Path, folder: Path, signer: Signer) -> dict[str, Any]:
    """A saved recipe, after checking its signature against this machine's key. Raises RecipeError with a sentence."""
    from cryptography.exceptions import InvalidSignature
    from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

    p = Path(path_or_name)
    if not p.is_file():
        if not NAME.match(str(path_or_name)):
            raise RecipeError(f"There is no recipe {path_or_name!r}.")
        p = Path(folder) / f"{path_or_name}.yaml"
    if not p.is_file():
        known = ", ".join(sorted(x.stem for x in Path(folder).glob("*.yaml"))) or "none"
        raise RecipeError(f"There is no recipe {path_or_name!r} (saved: {known}).")
    try:
        recipe = yaml.safe_load(p.read_text(encoding="utf-8"))
        sig = recipe.pop("signature")
        public = base64.b64decode(sig["public_key"])
        Ed25519PublicKey.from_public_bytes(public).verify(base64.b64decode(sig["ed25519"]), canonical(recipe))
    except (AttributeError, KeyError, TypeError, ValueError, yaml.YAMLError):
        raise RecipeError(f"{p.name} is not a signed recipe.") from None
    except InvalidSignature:
        raise RecipeError(f"{p.name} was changed after it was saved (its signature does not match), so it is not run. Save it again "
                          "from a run.") from None
    if key_id(public) != signer.id:
        raise RecipeError(f"{p.name} was signed by another key ({key_id(public)}), not this machine's, so it is not run. Save it here from a run.")
    if recipe.get("recipe") != FORMAT:
        raise RecipeError(f"{p.name} is not a recipe this version can run.")
    return recipe


def listed(folder: Path) -> list[dict[str, Any]]:
    out = []
    for p in sorted(Path(folder).glob("*.yaml")):
        try:
            r = yaml.safe_load(p.read_text(encoding="utf-8"))
            out.append({"name": r["name"], "goal": r.get("goal"), "sites": r["task"]["envelope"]["origins"], "steps": len(r["steps"]),
                        "saved": r.get("saved"), "from_run": r.get("from_run")})
        except (OSError, KeyError, TypeError, yaml.YAMLError):
            continue
    return out


def task_of(recipe: dict[str, Any]) -> Task:
    t = dict(recipe["task"])
    t["id"] = f"recipe-{recipe['name']}"[:60]
    t["variant"] = "recipe"
    t["api"] = None  # a replay is the browser path, step by step
    return task_from_dict(t)


# ---- replaying --------------------------------------------------------------------------------------------------------
def replay(recipe: dict[str, Any], run: GuardedRun) -> RunResult:
    """Repeat the recipe's steps in an opened GuardedRun with no model; stop with a hand-off where the page changed; then the
    checker decides. The caller made `run` from task_of(recipe) and has not opened it yet."""
    opened = run.open()
    if opened.stop:
        return run.finish("done", "the recipe could not start: the first page needs a person")
    for i, step in enumerate(recipe["steps"], 1):
        if step["action"] == "done":
            return run.finish("done", step.get("claim", ""), step.get("answer"))
        assert run.browser is not None and run.view is not None
        here = urlsplit(run.browser.url).path or "/"
        if step.get("on") and here != step["on"]:
            return _drift(run, i, f"step {i} ({step['action']}) was recorded on {step['on']}, and the browser is on {here}")
        args = dict(step.get("args") or {})
        if step.get("target"):
            ref, why = locate(run.view.text, step["target"])
            if ref is None:
                return _drift(run, i, f"step {i} ({step['action']}): {why}")
            args["ref"] = ref
        out = run.act(step["action"], args)
        if out.stop:
            return run.finish("done", f"the replay stopped for a person at step {i}")
        if out.gate == "block" or out.said.startswith("Error"):
            return _drift(run, i, f"step {i} ({step['action']}) did not go through: {out.said.splitlines()[0]}")
    return run.finish("done", "the recipe's steps all replayed")


def _drift(run: GuardedRun, i: int, why: str) -> RunResult:
    b = run.browser
    assert b is not None
    run.stop = _handoff("drift", f"the page has changed since the recipe was recorded: {why}", b.url, b.last_screenshot, run.n)
    run.n += 1
    run.guard.append({"step": run.n, "kind": "handoff", "reason": run.stop["reason"]})
    run.store.step(run.run_id, run.n, action="stop", args={"recipe_step": i}, url=b.url, screenshot=b.last_screenshot, gate="handoff",
                   guard=run.stop["reason"], result="stopped for a person: the page changed since the recipe was recorded")
    return run.finish("done", "")


def _json(value: Any) -> Any:
    import json

    if isinstance(value, str) and value[:1] in "[{":
        try:
            return json.loads(value)
        except ValueError:
            return value
    return value
