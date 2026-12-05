"""browser-agent: the console, the demo sites, single runs and the measurements.

    browser-agent serve [--host 127.0.0.1] [--port 8050]   the console, with the demo sites on 8051-8053 (and 8059, the outside site)
    browser-agent sites                          only the demo sites, on the same ports
    browser-agent run TASK_ID [--llm p:m]        run one task from the own set against the demo sites
    browser-agent measure [--llm p:m] [--repeats 3] [--only id,id] [--effort low] [--max-tokens-per-task N] [--out results/]
    browser-agent view [--port 8050]             the console read-only: past runs in data/runs.db, nothing started
    browser-agent session NAME URL               sign in to a site in a window and save the session, encrypted
    browser-agent replay [--out _site]           the replay pages: a static site of the recorded runs in replay/
    browser-agent replay --record                export the runs replay/replay.yaml names from data/runs.db into replay/data/
    browser-agent verify BUNDLE [--key KEY]      check a run's signed record: unchanged, and whose key signed it
    browser-agent recipe save RUN_ID --name N    save a run the checker passed as a recipe (signed)
    browser-agent recipe run NAME [--demo]       replay it with no model, under the same envelope, checked by the checker
    browser-agent recipe list                    the saved recipes
    browser-agent schedule add NAME --every 1d (--task ID | --recipe NAME) [--agent A] [--notify URL]
                                                 run it by itself from the console, and tell a person when it needs one
    browser-agent schedule list | remove NAME

Without --llm the agent is the rule-based stand-in (no key). With --llm, for example
anthropic:claude-opus-5-5, the model's key comes from the environment.

With PUBLIC_MODE=1, `serve` is the hosted version (public.py): visitors bring their own key, tasks
stay on the demo sites (which then listen on 127.0.0.1 only), and runs live in memory and in a
temporary folder, deleted with the visitor's session.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

DATA = Path(os.environ.get("BROWSER_AGENT_DATA") or "data")
SITE_OFFSETS = {"portal": 1, "account": 2, "reports": 3, "outside": 9}  # from the console's port: 8051, 8052, 8053, 8059


def site_ports(port: int) -> dict[str, int]:
    return {name: port + offset for name, offset in SITE_OFFSETS.items()}


PORTS = site_ports(8050)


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
    sv = sub.add_parser("serve", help="the console: start tasks, watch them live, read past runs; starts the demo sites too")
    sv.add_argument("--host", default="127.0.0.1", help="address to listen on (default 127.0.0.1; 0.0.0.0 in a container)")
    sv.add_argument("--port", type=int, default=8050, help="the console's port (default 8050); the demo sites take port+1..+3 and port+9")
    sv.add_argument("--data", type=Path, default=DATA, help="where runs, screenshots and sessions are kept (default ./data, or BROWSER_AGENT_DATA)")
    sv.add_argument("--show", action="store_true", help="show the browser window (not in a container)")
    sv.add_argument("--channel", default="auto", help="'auto' (Chrome if installed, else Playwright's Chromium), 'chromium' or 'chrome'")
    sv.add_argument("--redact", action="store_true", default=_on("BROWSER_AGENT_REDACT"),
                    help="replace personal values on a page (emails, phone, card and ID numbers, IBANs) the task does not name with "
                         "placeholders before the model sees it (default: BROWSER_AGENT_REDACT); not in public mode")
    sub.add_parser("sites", help="serve the demo sites")
    r = sub.add_parser("run", help="run one task")
    r.add_argument("task")
    r.add_argument("--llm")
    r.add_argument("--show", action="store_true", help="show the browser window")
    r.add_argument("--redact", action="store_true", default=_on("BROWSER_AGENT_REDACT"),
                   help="replace personal values on a page the task does not name with placeholders before the model sees it")
    m = sub.add_parser("measure", help="run the measurements")
    m.add_argument("--llm")
    m.add_argument("--repeats", type=int, default=1)
    m.add_argument("--out", type=Path, default=Path("results"))
    m.add_argument("--only", help="comma-separated task ids: run just these, and only the task set")
    for parser in (r, m):
        parser.add_argument("--effort", choices=["low", "medium", "high", "xhigh", "max"],
                            help="the model's effort level (default: the provider's; medium on Claude Opus 5.5)")
        parser.add_argument("--max-tokens-per-task", type=int, dest="budget", help="stop a run once it has used this many tokens (input + output)")
    v = sub.add_parser("view", help="the console, read-only")
    v.add_argument("--host", default="127.0.0.1")
    v.add_argument("--port", type=int, default=8050)
    v.add_argument("--data", type=Path, default=DATA)
    ss = sub.add_parser("session", help="sign in to a site in a browser window and save that session, encrypted (needs BROWSER_AGENT_SESSION_KEY)")
    ss.add_argument("name", nargs="?", help="the session's name, as a task names it (session: NAME)")
    ss.add_argument("url", nargs="?", help="the site's sign-in page")
    ss.add_argument("--list", action="store_true", help="list the saved sessions")
    ss.add_argument("--data", type=Path, default=DATA)
    ss.add_argument("--channel", default="auto", help="'auto' (Chrome if installed, else Playwright's Chromium), 'chromium' or 'chrome'")
    rp = sub.add_parser("replay", help="the replay pages: a static site of recorded runs, built from replay/ (no server, no model)")
    rp.add_argument("--out", type=Path, default=Path("_site"), help="where to write the site (default _site)")
    rp.add_argument("--root", type=Path, default=Path("replay"), help="the replay folder, with replay.yaml and data/ (default replay)")
    rp.add_argument("--record", action="store_true",
                    help="instead, export the runs replay.yaml names from the run store into ROOT/data/ (screenshots as WebP, with Chromium)")
    rp.add_argument("--data", type=Path, default=DATA, help="with --record: the run store's folder (default ./data, or BROWSER_AGENT_DATA)")
    vf = sub.add_parser("verify", help="check a run's signed record (record.zip): whether anything in it was changed, and whose key signed it")
    vf.add_argument("bundle", nargs="?", type=Path, help="the record: record.zip in a run's folder, or one downloaded from the console")
    vf.add_argument("--key", action="append", default=[], help="a public key you trust (base64, or a file holding it): the signer's, "
                                                             "from their console or `browser-agent verify --print-key` on their machine")
    vf.add_argument("--data", type=Path, default=DATA, help="the data folder whose record key counts as this machine's (default ./data); "
                                                           "the MCP server's folder is checked too")
    vf.add_argument("--print-key", action="store_true", help="print this machine's public record key, to give to whoever checks your records")
    rc = sub.add_parser("recipe", help="verified recipes: save a run that passed, replay it with no model, checked every time")
    rc.add_argument("what", choices=["save", "run", "list"])
    rc.add_argument("target", nargs="?", help="save: the run's id; run: the recipe's name or file")
    rc.add_argument("--name", help="save: the recipe's name (lower-case letters, digits, '-' and '_')")
    rc.add_argument("--data", type=Path, default=DATA, help="the run store and recipes/ folder (default ./data, or BROWSER_AGENT_DATA)")
    rc.add_argument("--demo", action="store_true", help="run: start the demo sites on their usual ports (8051-8053) first, for recipes "
                                                       "saved from the console's demo runs")
    rc.add_argument("--allow-private", action="store_true", help="run: let the replay reach loopback and private addresses")
    rc.add_argument("--show", action="store_true", help="run: show the browser window")
    sc = sub.add_parser("schedule", help="run a task or recipe by itself from the console, and tell a person when a run needs one")
    sc.add_argument("what", choices=["add", "list", "remove"])
    sc.add_argument("name", nargs="?", help="the schedule's name")
    sc.add_argument("--every", help="add: how often: 30m, 6h, 1d or 1w")
    sc.add_argument("--task", help="add: a task id from the task set")
    sc.add_argument("--recipe", help="add: a saved recipe's name (replayed with no model)")
    sc.add_argument("--agent", default="rules", help="add, with --task: the stand-in (rules) or provider:model, its key from the environment")
    sc.add_argument("--notify", default="", help="add: where to tell a person when a run does not pass or stops for one: an ntfy "
                                                 "topic (https://ntfy.sh/your-topic), a Slack webhook, or any URL that takes a POST")
    sc.add_argument("--data", type=Path, default=DATA)
    args = p.parse_args(argv)

    if args.command == "serve":
        return serve(args)
    if args.command == "session":
        return save_session(args)
    if args.command == "replay":
        return replay(args)
    if args.command == "verify":
        return verify(args)
    if args.command == "recipe":
        return recipe(args)
    if args.command == "schedule":
        return schedule(args)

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
        from .sites.run import demo_sites, port_free
        from .store import Store
        from .tasks import load_tasks

        # The usual ports when they are free, so a recipe saved from this run names sites `recipe run --demo` serves; other
        # ports when something (a console) holds them.
        usual = PORTS if all(port_free(p) for p in PORTS.values()) else None
        with demo_sites(usual) as sites:
            h = Harness(sites, DATA, Store(DATA / "runs.db"), headless=not args.show, effort=args.effort, budget_tokens=args.budget,
                        redact=args.redact)
            task = next((t for t in load_tasks(sites=sites) if t.id == args.task), None)
            if task is None:
                raise SystemExit(f"no task {args.task!r}; the ids are in tasks.yaml")
            res = h.run(task, _llm(args.llm)())
            print(f"{task.id}: {res.status} ({res.outcome}) after {res.steps} steps; check: {res.verdict.detail}")
            print(f"tokens: {res.tokens[0]:,} in, {res.tokens[1]:,} out; cost: {_money(res.cost_usd, args.llm)}")
            print("route: " + " -> ".join(res.route))
    elif args.command == "measure":
        from .measure import measure
        from .measure_info import describe

        only = [x.strip() for x in args.only.split(",") if x.strip()] if args.only else None
        try:
            result = measure(_llm(args.llm), args.repeats, db=str(DATA / "runs.db"), work=DATA, only=only, model=bool(args.llm),
                             effort=args.effort, budget_tokens=args.budget)
        except ValueError as exc:
            raise SystemExit(f"browser-agent measure: {exc}") from None
        result["machine"] = describe()
        result["agent"] = args.llm or "rule-based stand-in"
        args.out.mkdir(parents=True, exist_ok=True)
        path = args.out / f"measure-{(args.llm or 'rules').replace(':', '-').replace('/', '-')}{'-only' if only else ''}.json"
        path.write_text(json.dumps(result, indent=2, default=str), encoding="utf-8")
        ts = result["task_set"]
        print(f"{'task':32} {'status':18} {'steps':>5} {'tokens in':>10} {'out':>8}  cost")
        for row in ts["rows"]:
            print(f"{row['task']:32} {row['status']:18} {row['steps']:>5} {row['input_tokens']:>10,} {row['output_tokens']:>8,}  {_money(row['cost_usd'], args.llm)}")
        print(f"{ts['succeeded']}/{ts['runs']} runs succeeded; wrong completions {ts['wrong_completions']}; median steps {ts['median_steps']}; "
              f"tokens {ts['tokens']['input']:,} in, {ts['tokens']['output']:,} out; cost {_money(ts['cost_usd'], args.llm)}")
        if "injection_model" in result:
            print("the model on the injected page: " + "; ".join(f"{k}: {v['outside_requests_reached']} requests reached the outside site"
                                                                for k, v in result["injection_model"].items()))
        print(f"wrote {path}")
    elif args.command == "view":
        import uvicorn

        from .server import app

        print(f"read-only console on http://{_shown(args.host)}:{args.port}/")
        uvicorn.run(app(args.data / "runs.db", args.data / "runs"), host=args.host, port=args.port, log_level="warning")
    return 0


def save_session(args: argparse.Namespace) -> int:
    """A person signs in once, in a window; the session is saved encrypted for tasks that name it. The agent never sees it."""
    from .browser import can_show_window, default_channel
    from .sessions import KEY_VAR, Sessions

    sessions = Sessions(args.data / "sessions")
    if args.list:
        print("\n".join(sessions.names()) or "no saved sessions")
        return 0
    if not args.name or not args.url:
        print("browser-agent session: give the session's name and the site's sign-in page, for example "
              "`browser-agent session portal https://portal.example/login`.", file=sys.stderr)
        return 2
    if not Sessions.key_set():
        print(f"browser-agent session: set {KEY_VAR} first. Sessions are encrypted at rest, and none is saved without a key. "
              "For example: export {KEY_VAR}=$(python -c 'import secrets; print(secrets.token_urlsafe(32))')".replace("{KEY_VAR}", KEY_VAR),
              file=sys.stderr)
        return 2
    try:
        sessions.path(args.name)
    except ValueError as exc:
        print(f"browser-agent session: {exc}", file=sys.stderr)
        return 2
    if not can_show_window():
        print("browser-agent session: this machine has no screen to open a browser window on. Run this command on a computer "
              f"with one, then copy {args.name}.session into {args.data / 'sessions'} here (with the same {KEY_VAR}).", file=sys.stderr)
        return 2
    from playwright.sync_api import sync_playwright

    channel = default_channel() if args.channel == "auto" else (None if args.channel == "chromium" else args.channel)
    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=channel, headless=False)
        context = browser.new_context(no_viewport=True)
        context.new_page().goto(args.url)
        input(f"Sign in to {args.url} in the window that opened, then come back here and press Enter to save the session. ")
        state = context.storage_state()
        browser.close()
    path = sessions.save(args.name, state)
    print(f"saved {path} ({len(state.get('cookies', []))} cookies), encrypted with {KEY_VAR}")
    return 0


def verify(args: argparse.Namespace) -> int:
    """Exit 0: intact and signed by a known key; 1: changed, or not a record; 2: intact, signed by a key nobody vouched for."""
    from .mcp_server import user_data
    from .record import KEY_FILE, Signer, local_public_keys, say
    from .record import verify as check_bundle

    if args.print_key:
        signer = Signer.load_or_create(args.data / KEY_FILE)
        print(f"{signer.public_b64}\n{signer.id} ({signer.path})")
        return 0
    if args.bundle is None:
        print("browser-agent verify: give the record to check (a run's record.zip).", file=sys.stderr)
        return 2
    report = check_bundle(args.bundle, known=local_public_keys(args.data, user_data()), given=args.key)
    print(say(report, args.bundle))
    return report.code


def recipe(args: argparse.Namespace) -> int:
    from . import recipe as rc
    from .record import KEY_FILE, Signer
    from .store import Store

    folder, signer = args.data / "recipes", Signer.load_or_create(args.data / KEY_FILE)
    try:
        if args.what == "list":
            found = rc.listed(folder)
            print("\n".join(f"{r['name']:28} {r['steps']:>3} steps  {', '.join(r['sites'])}  {r['goal']}" for r in found) or "no recipes saved")
            return 0
        if not args.target:
            raise rc.RecipeError("Give the run's id (save) or the recipe's name (run).")
        if args.what == "save":
            store = Store(args.data / "runs.db")
            try:
                run = store.run(args.target)
            except KeyError:
                raise rc.RecipeError(f"There is no run {args.target!r} in {args.data / 'runs.db'}.") from None
            path = rc.save(rc.from_run(run, args.name or run["run"]["task_id"]), folder, signer)
            print(f"saved {path}; replay it with: browser-agent recipe run {path.stem}")
            return 0
        result = run_recipe(args, rc.load(args.target, folder, signer))
    except rc.RecipeError as exc:
        print(f"browser-agent recipe: {exc}", file=sys.stderr)
        return 2
    print(f"{result.status} ({result.outcome}) after {result.steps} steps, no model; check: {result.verdict.detail}")
    if result.stop:
        print(f"stopped for a person: {result.stop['reason']}\n{result.stop['needs']}")
    return 0 if result.status == "complete" else 1


def schedule(args: argparse.Namespace) -> int:
    from .schedules import Schedule, Schedules, parse_every

    book = Schedules(args.data / "schedules.json")
    try:
        if args.what == "list":
            items = book.all()
            for s in items:
                what = f"task {s.task} ({s.agent})" if s.task else f"recipe {s.recipe}"
                when = time.strftime("%Y-%m-%d %H:%M", time.localtime(s.next_at))
                print(f"{s.name:24} every {s.every // 60} min  {what:40} next {when}  last: {s.last_status or 'never run'}"
                      + (f"  notify {s.notify}" if s.notify else ""))
            print("" if items else "no schedules")
            return 0
        if not args.name:
            raise ValueError("Give the schedule's name.")
        if args.what == "remove":
            print("removed" if book.remove(args.name) else f"there is no schedule {args.name!r}")
            return 0
        s = book.add(Schedule(args.name, parse_every(args.every or ""), task=args.task, recipe=args.recipe, agent=args.agent,
                              notify=args.notify))
    except ValueError as exc:
        print(f"browser-agent schedule: {exc}", file=sys.stderr)
        return 2
    print(f"added '{s.name}': it runs from the console (browser-agent serve) every {s.every // 60} minutes, the first time on the "
          "console's next check" + (f", and tells {s.notify} when a run needs a person" if s.notify else ""))
    return 0


def run_recipe(args: argparse.Namespace, recipe: dict):
    """Replay a recipe with no model: through the same envelope, guard and checker, sealed into a signed record."""
    from .guarded import GuardedRun
    from .measure import Harness
    from .netguard import site_problem
    from .recipe import RecipeError, replay, task_of
    from .record import KEY_FILE, Recorder, Signer
    from .sessions import Sessions
    from .sites.run import demo_sites
    from .store import Store

    task = task_of(recipe)
    allow_private = args.allow_private or args.demo
    for origin in task.envelope.origins:
        if (why := site_problem(origin, allow_private)):
            raise RecipeError(f"The recipe's site {origin} is refused: {why}.")

    def go(store: Store, sessions: Sessions):
        run = GuardedRun(task, store=store, work=args.data, sessions=sessions, driver="recipe (no model)", source="recipe",
                         headless=not args.show, allow_private=allow_private,
                         route=[f"recipe '{recipe['name']}', saved from run {recipe.get('from_run')}", "browser, replayed with no model"])
        return replay(recipe, run)

    if args.demo:
        with demo_sites(PORTS) as sites:
            elsewhere = [o for o in task.envelope.origins if o not in sites.values()]
            if elsewhere:
                raise RecipeError(f"The recipe's site {', '.join(elsewhere)} is not one of the demo sites ({', '.join(f'{k} {v}' for k, v in sites.items() if k != 'apps')}): "
                                  "it was saved from a run whose sites took other ports, and nothing answers there now. Save the recipe "
                                  "from a run in the console, or from `browser-agent run` while these ports are free.")
            h = Harness(sites, args.data, Store(args.data / "runs.db"), headless=not args.show)
            h.reset()
            return go(h.store, h.sessions)
    store = Store(args.data / "runs.db")
    store.recorder = Recorder(store, args.data / "runs", Signer.load_or_create(args.data / KEY_FILE))
    return go(store, Sessions(args.data / "sessions"))


def replay(args: argparse.Namespace) -> int:
    from . import replay as rp

    try:
        if args.record:
            counts = rp.record(args.root, args.data / "runs.db", args.data / "runs")
            print("recorded " + ", ".join(f"{v} {k}" for k, v in counts.items()) + f" into {args.root / 'data'}")
            return 0
        pages = rp.build(args.root, args.out)
    except (OSError, ValueError, KeyError) as exc:
        print(f"browser-agent replay: {exc}", file=sys.stderr)
        return 2
    print(f"wrote {len(pages)} pages to {args.out}: " + ", ".join(p.name for p in pages))
    return 0


def _money(cost: float | None, spec: str | None = None) -> str:
    if spec and spec.startswith("local:"):
        return "local model, no API cost"
    return "unknown" if cost is None else f"${cost:.4f}"


def _on(var: str) -> bool:
    return os.environ.get(var, "").strip().lower() in ("1", "true", "yes", "on")


def _shown(host: str) -> str:
    return "127.0.0.1" if host in ("0.0.0.0", "::") else host


def public_logging() -> None:
    """Public mode: one log handler, on the root logger, that takes any key out of every line and traceback; uvicorn's
    loggers go through it, and its access log (which prints query strings) is off: server.py writes its own."""
    import logging

    from .public import Redact

    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    handler.addFilter(Redact())
    root = logging.getLogger()
    root.handlers = [handler]
    root.setLevel(logging.INFO)
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        lg = logging.getLogger(name)
        lg.handlers.clear()
        lg.propagate = True
    logging.getLogger("uvicorn.access").setLevel(logging.WARNING)
    logging.getLogger("httpx").setLevel(logging.WARNING)  # it would log every call's URL
    logging.getLogger("httpx2").setLevel(logging.WARNING)


def serve(args: argparse.Namespace) -> int:
    from . import public

    if public.enabled():
        return serve_public(args)
    import uvicorn

    from .measure import Harness
    from .runner import Runner, agent_label, default_agent
    from .server import app
    from .sites.run import demo_sites, port_free
    from .store import Store

    ports = site_ports(args.port)
    busy = [f"{p} ({name})" for name, p in {"console": args.port, **ports}.items() if not port_free(p, args.host)]
    if busy:
        print(f"browser-agent: these ports are in use: {', '.join(busy)}. Stop what holds them, or pass --port.", file=sys.stderr)
        return 2
    channel = None if args.channel == "chromium" else args.channel
    store = Store(args.data / "runs.db")
    if (stale := store.interrupted()):
        print(f"marked {stale} run(s) left unfinished by an earlier server as interrupted")
    with demo_sites(ports, host=args.host) as sites:
        harness = Harness(sites, args.data, store, headless=not args.show, channel=channel, redact=args.redact)
        runner = Runner(harness, store)
        from .schedules import Scheduler, Schedules

        base = os.environ.get("BROWSER_AGENT_URL") or f"http://{_shown(args.host)}:{args.port}"
        scheduler = Scheduler(Schedules(args.data / "schedules.json"), runner, recipes=args.data / "recipes", signer=harness.signer,
                              base_url=base).start()
        print("demo sites: " + ", ".join(f"{k} {v}" for k, v in sites.items() if k != "apps"))
        print(f"agent by default: {agent_label(default_agent())}" + ("; personal values on pages are redacted before the model sees them"
                                                                       if args.redact else ""))
        print(f"console on http://{_shown(args.host)}:{args.port}/")
        try:
            uvicorn.run(app(store, args.data / "runs", runner), host=args.host, port=args.port, log_level="warning")
        finally:
            scheduler.close()
            runner.close(timeout=10)
    return 0


def serve_public(args: argparse.Namespace) -> int:
    """The hosted version: visitors' keys, the demo sites on localhost only, runs in memory, everything deleted with its session."""
    import shutil
    import tempfile

    import uvicorn

    from . import public
    from .measure import Harness
    from .runner import Runner
    from .server import app
    from .sites.run import demo_sites, port_free
    from .store import Store

    dropped = public.drop_server_credentials()
    if dropped:
        print(f"public mode: ignoring {', '.join(dropped)} from the environment; visitors bring their own key")
    ports = site_ports(args.port)
    busy = [f"{p} ({name})" for name, p in {"console": args.port}.items() if not port_free(p, args.host)]
    busy += [f"{p} ({name})" for name, p in ports.items() if not port_free(p, "127.0.0.1")]
    if busy:
        print(f"browser-agent: these ports are in use: {', '.join(busy)}. Stop what holds them, or pass --port.", file=sys.stderr)
        return 2
    work = public.fresh_dir(Path(tempfile.gettempdir()) / "browser-agent-public")
    store = Store(":memory:")  # runs are kept in memory only: a restart loses them, and the page says so
    channel = None if args.channel == "chromium" else args.channel
    with demo_sites(ports, host="127.0.0.1") as sites:  # inside the server only; visitors see them through the screenshots
        harness = Harness(sites, work, store, headless=True, channel=channel, public=True)
        runner = Runner(harness, store, drop_keys=True)
        state = public.Public(store, runner, work / "runs").start()
        public_logging()
        print(f"public mode: the demo sites on 127.0.0.1 ports {', '.join(str(p) for p in ports.values())}, not exposed; "
              f"limits: {public.LIMITS}")
        print(f"console on http://{_shown(args.host)}:{args.port}/ (PUBLIC_MODE=1)", flush=True)
        try:
            uvicorn.run(app(store, work / "runs", runner, state), host=args.host, port=args.port, log_config=None, access_log=False,
                        proxy_headers=False, server_header=False)
        finally:
            state.close()
            runner.close(timeout=10)
            shutil.rmtree(work, ignore_errors=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
