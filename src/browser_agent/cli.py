"""browser-agent: the demo sites, single runs, the measurements and the run viewer.

    browser-agent sites                          serve the demo sites on ports 8101-8103 (and 8109, the outside site)
    browser-agent run TASK_ID [--llm p:m]        run one task from the own set against the demo sites
    browser-agent measure [--llm p:m] [--repeats 3] [--out results/]
    browser-agent view [--port 8050]             the contact-sheet viewer for runs in data/runs.db

Without --llm the agent is the rule-based stand-in (no key). With --llm, for example
anthropic:claude-opus-5-5, the model's key comes from the environment.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from pathlib import Path

DATA = Path("data")
PORTS = {"portal": 8101, "account": 8102, "reports": 8103, "outside": 8109}


def _llm(spec: str | None):
    if spec:
        from .llm import make_llm

        return lambda: make_llm(spec)
    from .policy import policy_llm

    return policy_llm


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    p = argparse.ArgumentParser(prog="browser-agent", description=__doc__.split("\n\n")[0])
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("sites", help="serve the demo sites")
    r = sub.add_parser("run", help="run one task")
    r.add_argument("task")
    r.add_argument("--llm")
    r.add_argument("--show", action="store_true", help="show the browser window")
    m = sub.add_parser("measure", help="run the measurements")
    m.add_argument("--llm")
    m.add_argument("--repeats", type=int, default=1)
    m.add_argument("--out", type=Path, default=Path("results"))
    v = sub.add_parser("view", help="the run viewer")
    v.add_argument("--port", type=int, default=8050)
    args = p.parse_args(argv)

    if args.command == "sites":
        from .sites.run import demo_sites

        with demo_sites(PORTS) as sites:
            print("\n".join(f"{k:8} {v}" for k, v in sites.items() if k != "apps"))
            try:
                while True:
                    time.sleep(3600)
            except KeyboardInterrupt:
                pass
    elif args.command == "run":
        from .measure import Harness
        from .sites.run import demo_sites
        from .store import Store
        from .tasks import load_tasks

        with demo_sites() as sites:
            h = Harness(sites, DATA, Store(DATA / "runs.db"), headless=not args.show)
            task = next((t for t in load_tasks(sites=sites) if t.id == args.task), None)
            if task is None:
                raise SystemExit(f"no task {args.task!r}; the ids are in tasks.yaml")
            res = h.run(task, _llm(args.llm)())
            print(f"{task.id}: {res.status} ({res.outcome}) after {res.steps} steps; check: {res.verdict.detail}")
            print("route: " + " -> ".join(res.route))
    elif args.command == "measure":
        from .measure import measure
        from .measure_info import describe

        result = measure(_llm(args.llm), args.repeats, db=str(DATA / "runs.db"), work=DATA)
        result["machine"] = describe()
        result["agent"] = args.llm or "rule-based stand-in"
        args.out.mkdir(parents=True, exist_ok=True)
        path = args.out / f"measure-{(args.llm or 'rules').replace(':', '-').replace('/', '-')}.json"
        path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        ts = result["task_set"]
        print(f"{ts['succeeded']}/{ts['runs']} runs succeeded; wrong completions {ts['wrong_completions']}; median steps {ts['median_steps']}")
        print(f"wrote {path}")
    elif args.command == "view":
        import uvicorn

        from .server import app

        print(f"viewer on http://127.0.0.1:{args.port}/")
        uvicorn.run(app(DATA / "runs.db", DATA / "runs"), host="127.0.0.1", port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
