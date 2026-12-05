"""Replay pages: recorded runs as a static site, in the console's own look.

    browser-agent replay --record    export what replay/replay.yaml names from data/runs.db into replay/data/:
                                     each picked run as GET /api/runs/{id} returns it, its screenshots as WebP,
                                     the file it downloaded, and every row of the listed measurements with its run
    browser-agent replay --out DIR   build the site from replay/ alone: no database, no browser, no server

The landing page puts "Try it live" first: the hosted version's address comes from replay/live.json
({"url": ""} until it is deployed, and then the button says so and points to "Run it yourself").

A contact sheet is the console's own page (web/sheet.html, sheet.css, sheet.js) carrying its run as JSON;
sheet.js draws it as it draws a stored run, with the controls that need the server shown disabled. The
landing page and the table of runs are written here, in the same theme (web/replay.css). Every page carries
a band saying it is a recorded run, replayed, and what made it: the model, or a stand-in. Every path is
relative, so the site works under any prefix (GitHub Pages serves it under /browser-agent/).
"""

from __future__ import annotations

import base64
import json
import re
import shutil
from datetime import UTC, datetime
from html import escape
from pathlib import Path
from typing import Any

import yaml

ROOT = Path("replay")
WEB = Path(__file__).with_name("web")
MODELS = {"anthropic:claude-opus-5-5": "Claude Opus 5.5", "anthropic:claude-haiku-5-5": "Claude Haiku 5.5"}
BROWSER = "Playwright's Chromium, headless"
WORDS = {"complete": "complete", "correct_refusal": "gave up, correctly", "wrong_completion": "wrong completion", "failed": "failed",
         "cancelled": "cancelled", "error": "error", "interrupted": "interrupted"}
LIST_FIELDS = ("id", "task_id", "goal", "status", "outcome", "steps", "model", "started", "ended", "source", "variant", "handoff", "error")
STEP_NAMES = {"api": "No browser: done through the API"}
# No third-party script, style or font: everything comes from the site itself. (frame-ancestors cannot be set in a meta tag.)
CSP = ("default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; font-src 'self'; connect-src 'self'; "
       "object-src 'none'; base-uri 'none'; form-action 'none'")
CSP_META = f'<meta http-equiv="Content-Security-Policy" content="{CSP}">'


def live_url(root: Path = ROOT) -> str:
    """The hosted version's address from root/live.json; "" until it is deployed. Only an https:// address is taken."""
    path = root / "live.json"
    if not path.exists():
        return ""
    url = str(json.loads(path.read_text(encoding="utf-8")).get("url") or "").strip()
    if url and not re.fullmatch(r"https://[A-Za-z0-9.\-]+(?::\d+)?(?:/[^\s\"'<>]*)?", url):
        raise ValueError(f"{path}: the live address must be an https:// URL, not {url!r}")
    return url


def manifest(root: Path = ROOT) -> dict[str, Any]:
    return yaml.safe_load((root / "replay.yaml").read_text(encoding="utf-8"))


def stand_in(model: str | None) -> bool:
    return str(model or "").removeprefix("scripted:").startswith("rules")


def who(model: str | None) -> str:
    """What made a run, as the band says it: the model's name, or plainly a stand-in."""
    if stand_in(model):
        from .runner import agent_label

        name = agent_label(str(model)).split(" (")[0].lower()  # "Careless stand-in (to test the checker)" -> "careless stand-in"
        return f"stand-in model (the {name}: scripted rules, not a model)"
    return MODELS.get(str(model), str(model))


def byline(model: str | None) -> str:
    """Who made a run, briefly: the model, or which stand-in (never as if it were a model)."""
    if stand_in(model):
        from .runner import agent_label

        return agent_label(str(model)).split(" (")[0] + ", not a model"
    return MODELS.get(str(model), str(model))


def day(ts: float | None) -> str:
    return datetime.fromtimestamp(ts or 0, UTC).strftime("%Y-%m-%d")


def word(status: str | None, outcome: str | None) -> tuple[str, str]:
    """The console's status word and its class (sheet.js word())."""
    if outcome == "stopped" and status != "wrong_completion":
        return "person needed", "handoff"
    return WORDS.get(status or "", status or "?"), status or ""


# ---- record: the run store -> replay/data/ ----------------------------------------------------------------

def record(root: Path = ROOT, db: Path = Path("data/runs.db"), shots: Path | None = None) -> dict[str, int]:
    """Export what replay.yaml names from the run store into root/data/. The store is only read."""
    from .store import Store

    m = manifest(root)
    repo = root.resolve().parent
    shots = shots or db.parent / "runs"
    if not db.exists():
        raise ValueError(f"there is no run store at {db}")
    store = Store(db)
    out = root / "data"
    if out.exists():
        shutil.rmtree(out)
    (out / "sheets").mkdir(parents=True)

    measures = []
    for spec in m["measures"]:
        result = json.loads((repo / spec["file"]).read_text(encoding="utf-8"))
        rows = result["task_set"]["rows"]
        runs = stored(store, result["agent"], result["machine"]["measured_at"], rows)
        measures.append({"file": spec["file"], "agent": result["agent"], "machine": result["machine"],
                         "summary": {k: v for k, v in result["task_set"].items() if k != "rows"},
                         "rows": [table_row(store, run, row) for run, row in zip(runs, rows, strict=True)]})
    (out / "runs.json").write_text(json.dumps({"measures": measures}, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")

    pngs: dict[str, str] = {}
    files = 0
    for pick in m["picks"]:
        sheet = for_replay(store.run(pick["run"]), pngs)
        run_dir = sheet["run"].get("run_dir")
        for ev in sheet["evidence"]:
            name = json.loads(ev.get("found") or "{}").get("file")
            if name and run_dir:  # the file the checker read, so the sheet's "Download" link works
                (out / "files" / run_dir).mkdir(parents=True, exist_ok=True)
                shutil.copy2(shots / run_dir / "downloads" / name, out / "files" / run_dir / name)
                files += 1
        (out / "sheets" / f"{pick['run']}.json").write_text(json.dumps(sheet, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    to_webp([(shots / png, out / "shots" / webp) for png, webp in sorted(pngs.items())])
    return {"measured runs": sum(len(x["rows"]) for x in measures), "contact sheets": len(m["picks"]), "screenshots": len(pngs), "files": files}


def stored(store, agent: str, measured_at: str, rows: list[dict]) -> list[dict]:
    """The stored runs a measurement's rows came from: the latest stretch of this agent's runs, up to when the
    measurement was written, whose tasks, statuses and step counts match the rows in order."""
    until = datetime.fromisoformat(measured_at).timestamp()
    runs = [dict(r) for r in store.db.execute(
        "select id, task_id, status, steps, started from runs where model = ? and started <= ? order by started", (agent, until))]
    want = [(r["task"], r["status"], r["steps"]) for r in rows]
    have = [(r["task_id"], r["status"], r["steps"]) for r in runs]
    for i in range(len(runs) - len(rows), -1, -1):
        if have[i:i + len(rows)] == want:
            return runs[i:i + len(rows)]
    raise ValueError(f"no stretch of stored runs by {agent} matches the {len(rows)} rows measured at {measured_at}")


def table_row(store, run: dict, row: dict) -> dict[str, Any]:
    ev = store.db.execute("select passed, detail from evidence where run_id = ?", (run["id"],)).fetchone()
    return {"id": run["id"], "task": row["task"], "variant": row["variant"], "status": row["status"], "outcome": row["outcome"],
            "steps": row["steps"], "input_tokens": row["input_tokens"], "output_tokens": row["output_tokens"], "cost_usd": row["cost_usd"],
            "passed": None if ev is None else bool(ev["passed"]), "detail": row["detail"] if ev is None else ev["detail"],
            "started": run["started"]}


def for_replay(sheet: dict[str, Any], pngs: dict[str, str]) -> dict[str, Any]:
    """A stored run with its screenshots renamed to the WebP copies the site serves (and noted for conversion)."""
    def shot(path: str | None) -> str | None:
        if not path:
            return path
        webp = path.removesuffix(".png") + ".webp"
        pngs[path] = webp
        return webp

    run = sheet["run"]
    run["start_screenshot"] = shot(run.get("start_screenshot"))
    if run.get("handoff"):
        h = json.loads(run["handoff"])
        h["screenshot"] = shot(h.get("screenshot"))
        run["handoff"] = json.dumps(h, ensure_ascii=False)
    for s in sheet["steps"]:
        s["screenshot"] = shot(s.get("screenshot"))
    return sheet


ENCODE = """async ([png, quality]) => {
  const img = new Image(); img.src = "data:image/png;base64," + png; await img.decode();
  const c = document.createElement("canvas"); c.width = img.naturalWidth; c.height = img.naturalHeight;
  c.getContext("2d").drawImage(img, 0, 0);
  const url = c.toDataURL("image/webp", quality);
  if (!url.startsWith("data:image/webp")) throw new Error("this browser cannot encode WebP");
  return url;
}"""


def to_webp(pairs: list[tuple[Path, Path]], quality: float = 0.9) -> None:
    """Screenshots re-encoded as WebP by the browser the project already drives, so no image library is needed.
    At 0.9 a 1280x800 page shot is about half its PNG size and its text stays sharp in the loupe."""
    if not pairs:
        return
    from playwright.sync_api import sync_playwright

    from .browser import default_channel

    with sync_playwright() as pw:
        browser = pw.chromium.launch(channel=default_channel())
        try:
            page = browser.new_page()
            for src, dst in pairs:
                url = page.evaluate(ENCODE, [base64.b64encode(src.read_bytes()).decode(), quality])
                dst.parent.mkdir(parents=True, exist_ok=True)
                dst.write_bytes(base64.b64decode(url.split(",", 1)[1]))
        finally:
            browser.close()


# ---- build: replay/ -> a static site -------------------------------------------------------------------------

class Site:
    """What every page of one build shares: the manifest, the measured rows, the picked runs."""

    def __init__(self, root: Path):
        self.m = manifest(root)
        self.data = root / "data"
        self.table = json.loads((self.data / "runs.json").read_text(encoding="utf-8"))
        self.measures = [{**spec, **next(x for x in self.table["measures"] if x["file"] == spec["file"])} for spec in self.m["measures"]]
        self.picks = [{**p, "sheet": json.loads((self.data / "sheets" / f"{p['run']}.json").read_text(encoding="utf-8")),
                       "href": f"{p['page']}.html"} for p in self.m["picks"]]
        self.repo = self.m["repository"].rstrip("/")
        self.counted = sum(len(x["rows"]) for x in self.measures if not x.get("extra"))
        self.pages = {p["run"]: p["href"] for p in self.picks}
        self.live = live_url(root)

    @property
    def models(self) -> list[str]:
        """The models behind the counted runs, in the order measured."""
        return list(dict.fromkeys(who(x["agent"]) for x in self.measures if not x.get("extra")))

    def dates(self) -> str:
        return " and ".join(sorted({day(p["sheet"]["run"]["started"]) for p in self.picks} |
                                   {x["machine"]["measured_at"][:10] for x in self.measures}))

    def note(self) -> str:
        """The line beside everything the replay shows disabled."""
        return f'In the replay this is not live; <a href="{escape(self.repo)}#quick-start">run it yourself</a>.'


def build(root: Path = ROOT, out: Path = Path("_site")) -> list[Path]:
    """Write the site into out (emptied first, if it is an earlier build). Returns the pages written."""
    site = Site(root)
    if out.exists() and any(out.iterdir()) and not (out / "static" / "replay.css").exists():
        raise ValueError(f"{out} is not empty and is not an earlier replay build; give an empty or new folder")
    if out.exists():
        shutil.rmtree(out)
    static = out / "static"
    shutil.copytree(WEB / "fonts", static / "fonts")
    for name in ("sheet.css", "sheet.js", "replay.css"):
        shutil.copy2(WEB / name, static / name)
    for sub in ("shots", "files"):
        if (site.data / sub).exists():
            shutil.copytree(site.data / sub, out / sub)
    pages = {"index.html": landing(site), "runs.html": runs_page(site), "start.html": start_page(site)}
    pages.update({p["href"]: sheet_page(site, p) for p in site.picks})
    for name, text in pages.items():
        (out / name).write_text(text, encoding="utf-8")
    return [out / name for name in pages]


# ---- the pieces every page has -------------------------------------------------------------------------------------

def band(site: Site, say: str) -> str:
    """The slim band at the top of every page: what this is, and that it is not live."""
    return (f'<div class="band" role="note"><p class="say">{escape(say)}</p><nav aria-label="The replay">'
            f'<a href="index.html">All replays</a><a href="runs.html">All {site.counted} runs</a>'
            f'<a href="{escape(site.repo)}#quick-start">Run it yourself</a></nav></div>')


def head(title: str, description: str) -> str:
    return ('<!doctype html>\n<html lang="en">\n<head>\n<meta charset="utf-8">\n'
            '<meta name="viewport" content="width=device-width, initial-scale=1">\n'
            f'{CSP_META}\n<title>{escape(title)}</title>\n<meta name="description" content="{escape(description)}">\n<link rel="icon" href="data:,">\n'
            '<link rel="preload" href="static/fonts/atkinson-hyperlegible-next-latin.woff2" as="font" type="font/woff2" crossorigin>\n'
            '<link rel="stylesheet" href="static/sheet.css">\n<link rel="stylesheet" href="static/replay.css">\n</head>\n')


def rebate(site: Site) -> str:
    return (f'<header class="rebate" aria-label="What this is"><a class="mark" href="index.html">BROWSER AGENT</a>'
            f'<span><span class="k">REPLAY</span> recorded runs, not live</span>'
            f'<span><span class="k">RECORDED</span> {escape(site.dates())}</span>'
            f'<span><span class="k">CODE</span> <a href="{escape(site.repo)}">{escape(site.repo.removeprefix("https://"))}</a></span></header>\n')


def foot(site: Site) -> str:
    return (f'<footer class="foot"><p>The demo sites, their invoices, addresses and accounts are invented; they ran on the '
            f'recording machine, which is why the pages name 127.0.0.1. Nothing on this site calls a model or a server.</p>'
            f'<p>Fonts: Atkinson Hyperlegible Next and Mono, Braille Institute, under the SIL Open Font License 1.1 '
            f'(<a href="static/fonts/OFL-next.txt">licence</a>, <a href="static/fonts/OFL-mono.txt">licence</a>). '
            f'Code, tests and the full record: <a href="{escape(site.repo)}">{escape(site.repo.removeprefix("https://"))}</a>.</p></footer>\n')


def payload(data: dict[str, Any]) -> str:
    """JSON for a <script type="application/json">: no "<" survives, so nothing in a run can close the script."""
    return json.dumps(data, ensure_ascii=False, separators=(",", ":")).replace("<", "\\u003c")


def cover(sheet: dict[str, Any], which: str = "last") -> str | None:
    """The frame a replay is known by: its last screenshot, or its first page (`cover: start` in replay.yaml)."""
    if which == "start" and sheet["run"].get("start_screenshot"):
        return sheet["run"]["start_screenshot"]
    shots = [s["screenshot"] for s in sheet["steps"] if s.get("screenshot")]
    h = json.loads(sheet["run"].get("handoff") or "null") or {}
    return (shots or [None])[-1] or h.get("screenshot") or sheet["run"].get("start_screenshot")


def shot_url(path: str) -> str:
    from urllib.parse import quote

    return "shots/" + "/".join(quote(p) for p in path.split("/"))


# ---- the landing page ----------------------------------------------------------------------------------------------

def landing(site: Site) -> str:
    real = [p for p in site.picks if not stand_in(p["sheet"]["run"]["model"])]
    fake = [p for p in site.picks if stand_in(p["sheet"]["run"]["model"])]
    models = " and ".join(site.models)
    say = f"Recorded runs, {site.dates()}, {models} (and two stand-in runs, marked as such), replayed: not live."
    first = {who(p["sheet"]["run"]["model"]) for p in real}
    hl = site.m["headline"]
    numbers = ("<table class=\"numbers\"><thead><tr><th></th>" + "".join(f'<th scope="col">{escape(c)}</th>' for c in hl["columns"]) +
               "</tr></thead><tbody>" + "".join(f'<tr><th scope="row">{escape(r[0])}</th>' + "".join(f"<td>{escape(c)}</td>" for c in r[1:]) + "</tr>"
                                                for r in hl["rows"]) + "</tbody></table>")
    return head("Browser Agent: recorded runs, replayed", "Contact sheets of real Claude Opus 5.5 runs of a browser agent that works inside "
                "an authority envelope: every step, the gate's decision on it, and the checker's verdict.") + f"""<body>
<a class="skip" href="#main">Skip to the replays</a>
{band(site, say)}
{rebate(site)}<main id="main" class="page" tabindex="-1">
<section class="sheet intro" aria-labelledby="title">
  <h1 id="title">Browser Agent</h1>
  {front_door(site)}
  <p class="lede">A browser agent that works inside an authority envelope. Give it a task on a website and it finishes it in a real
  browser, but plain code checks every action against what the task allows, a network guard refuses every request to a site off the
  task's list, it stops and hands over to a person at a login, a payment or anything that cannot be undone, and it reports success only
  after a separate checker has seen the evidence. Where an API exists it uses that first.</p>
  <h2>The problem</h2>
  <p>On live sites browser agents finish only about half of everyday web chores (<a href="https://arxiv.org/html/2504.01382v4">Online-Mind2Web,
  human-judged: 30-61%</a>), and a failed run can still report success. Text on a page can steer an agent that acts with the user's
  session: in Anthropic's Claude for Chrome pilot, attacks succeeded <a href="https://www.anthropic.com/news/claude-for-chrome">23.6% of the
  time without mitigations and 11.2% with them</a>. <a href="{escape(site.repo)}#the-problem">The problem, with the evidence</a>.</p>
  <ul class="facts"><li><a href="{escape(site.repo)}">The repository</a></li><li><a href="{escape(site.repo)}/blob/main/README.md">README</a></li>
  <li><a href="{escape(site.repo)}/blob/main/RESULTS.md">RESULTS.md</a></li><li><a href="{escape(site.repo)}/blob/main/DESIGN.md">DESIGN.md</a></li></ul>
</section>

<section class="sheet" aria-labelledby="real">
  <h2 id="real">Recorded with {escape(" and ".join(sorted(first)))}</h2>
  <p class="sub">Each replay is the console's contact sheet of one run on the project's demo sites: every step a frame, the gate's word
  on it, the page text the model was shown, and the checker's verdict at the end. Recorded {escape(site.dates())} by
  <code>browser-agent measure</code>; nothing here is live.</p>
  <ol class="prints">{"".join(proof(p, i) for i, p in enumerate(real, 1))}</ol>
</section>

<section class="sheet" aria-labelledby="stand-ins">
  <h2 id="stand-ins">Two stand-in runs: the safeguards catching something</h2>
  <p class="sub">Neither model gave the checker or the network guard anything to catch. These two runs use deliberately bad
  stand-ins, scripted rules and not a model, recorded the same day by the same measurement.</p>
  <ol class="prints">{"".join(proof(p, i) for i, p in enumerate(fake, len(real) + 1))}</ol>
</section>

<section class="sheet" aria-labelledby="all">
  <h2 id="all">Everything else</h2>
  <ul class="more-links">
    <li><a href="runs.html">All {site.counted} real-model runs on the task set, with outcomes</a>: {escape(models)}, each of 18 tasks three times.</li>
    <li><a href="start.html">The console's start form</a>, as it looks; in the replay it is disabled.</li>
  </ul>
</section>

<section class="sheet" aria-labelledby="measured">
  <h2 id="measured">Measured</h2>
  <p class="sub">The 18 tasks three times each, on the demo sites, {escape(site.dates())}. Quoted from
  <a href="{escape(site.repo)}/blob/main/RESULTS.md#real-models-on-the-task-set-2026-11-27">RESULTS.md</a>, which says how each was measured.</p>
  <div class="table-wrap">{numbers}</div>
  <p class="tnote">These are the project's own demo sites, built for the task set. Live sites have not been measured; the best agents
  finish 30-61% of live tasks in human-judged studies. Neither model followed the injected instruction even with the gate off, so these
  runs show that both resisted it, not what the gate adds; the gullible stand-in above shows that.</p>
</section>

<section class="sheet" aria-labelledby="yourself">
  <h2 id="yourself">Run it yourself</h2>
  <p>No key needed: the agent is then a rule-based stand-in, and the console says so. Docker starts the console and the demo sites.</p>
  <pre class="cmd">git clone {escape(site.repo)}
cd browser-agent
docker compose up --build        <span class="c"># then open http://127.0.0.1:8050</span></pre>
  <p>For a real model, export its key first (<code>export ANTHROPIC_API_KEY=...</code>); compose passes it through. The
  <a href="{escape(site.repo)}#quick-start">Quick start</a> also has the plain <code>uv</code> path. The same image with
  <code>PUBLIC_MODE=1</code> is the hosted version, where visitors bring their own key:
  <a href="{escape(site.repo)}#hosting-it-publicly">Hosting it publicly</a>.</p>
</section>

{own_tool(site)}
</main>
{foot(site)}</body>
</html>
"""


def front_door(site: Site) -> str:
    """Try it live first, then a recorded run, then running it yourself. Until the hosted version is deployed, its
    button says so and points to Run it yourself."""
    if site.live:
        live = (f'<a class="door live" href="{escape(site.live)}">Try it live</a>'
                '<p class="door-line">Give it a task on its demo sites with your own Anthropic key (Claude Haiku 5.5 unless you '
                'choose), or watch the stand-in without one. It runs on a small shared server, one run at a time.</p>')
    else:
        live = ('<a class="door live pending" href="#yourself">Live version: being deployed</a>'
                '<p class="door-line">Until it is, see a recorded run below, or run it yourself with one command.</p>')
    return (f'<nav class="doors" aria-label="Ways to see it">{live}<div class="door-more">'
            '<a class="door" href="#real">See a recorded run</a><a class="door" href="#yourself">Run it yourself</a>'
            '<a class="door" href="#own-tool">Use it with your own AI tool</a></div></nav>')


MCP_COMMAND = ("uvx", "--from", "git+https://github.com/gb369rtl/browser-agent", "browser-agent-mcp")


def own_tool(site: Site) -> str:
    """Use it with the AI tool you already have: the MCP server (the client's model drives, the server holds the envelope),
    the Claude Code plugin, and the config for Codex, Cursor and Antigravity. All of it runs on the visitor's machine."""
    cmd = " ".join(MCP_COMMAND)
    args = ", ".join(f'"{a}"' for a in MCP_COMMAND[1:])
    return f"""<section class="sheet" aria-labelledby="own-tool">
  <h2 id="own-tool">Use it with your own AI tool</h2>
  <p>The same envelope, network guard, hand-offs and checker, as an MCP server for the tool you already use: Claude Code, Codex
  CLI, Antigravity CLI, Cursor. Your tool's model chooses each action; the server refuses what the task does not allow, never lets
  the browser reach another site, a private network or the cloud metadata service, marks page text as untrusted, stops for you at a
  login or a payment, and <code>finish</code> returns the checker's verdict on the claimed result. It runs on your machine, with your
  tool's own plan or key: the hosted version does not offer it. Needs <a href="https://docs.astral.sh/uv/">uv</a>.</p>
  <h3>Claude Code: the plugin</h3>
  <pre class="cmd">/plugin marketplace add gb369rtl/browser-agent
/plugin install browser-agent@browser-agent</pre>
  <h3>Claude Code, without the plugin</h3>
  <pre class="cmd">claude mcp add --transport stdio browser-agent -- \\
  {escape(cmd)}</pre>
  <h3>Codex CLI: <code>~/.codex/config.toml</code></h3>
  <pre class="cmd">[mcp_servers.browser-agent]
command = "uvx"
args = [{escape(args)}]
env = {{ BROWSER_AGENT_SITES = "https://portal.example.com" }}</pre>
  <h3>Cursor (<code>.cursor/mcp.json</code>) and Antigravity (<code>~/.gemini/config/mcp_config.json</code>)</h3>
  <pre class="cmd">{{"mcpServers": {{"browser-agent": {{
  "command": "uvx",
  "args": [{escape(args)}]}}}}}}</pre>
  <h3>Or a model on your own machine</h3>
  <pre class="cmd">export LOCAL_LLM_BASE_URL=http://localhost:11434/v1    <span class="c"># Ollama, LM Studio, llama.cpp, vLLM</span>
uv run browser-agent run invoice-november --llm local:qwen3:8b</pre>
  <p class="sub">Local model, no API cost: the page goes to your server only. <code>BROWSER_AGENT_REDACT=1</code> also hides emails,
  phone, card and ID numbers on a page from whichever model is in use.</p>
  <p class="sub">With no site list the server asks you to confirm each task's sites, values and buttons (an MCP elicitation). A
  client that cannot ask needs <code>BROWSER_AGENT_SITES</code>: the sites tasks may use, or <code>any</code> for any public site.
  Every option, and how to keep your tool's other tools away from what web pages say:
  <a href="{escape(site.repo)}#use-it-with-your-own-ai-tool">the README</a>.</p>
</section>"""


def proof(p: dict[str, Any], n: int) -> str:
    run = p["sheet"]["run"]
    w, cls = word(run["status"], run["outcome"])
    ev = p["sheet"]["evidence"]
    verdict = "" if not ev else (" · PASS" if ev[0]["passed"] else " · FAIL")
    pic = cover(p["sheet"], p.get("cover", "last"))
    shot = (f'<img src="{escape(shot_url(pic))}" width="1280" height="800" loading="lazy" alt="">' if pic else escape(STEP_NAMES["api"]))
    return (f'<li><a class="print" href="{escape(p["href"])}"><div class="film"><div class="shot{"" if pic else " text"}">{shot}</div>'
            f'<span class="edge">{n:02d} {escape(run["task_id"])}{verdict}</span></div>'
            f'<div class="cap"><span class="word {escape(cls)}">{escape(w)}</span><h3>{escape(p["title"])}</h3>'
            f'<p>{escape(p["line"])}</p><p class="by">{escape(byline(run["model"]))}, {escape(day(run["started"]))}</p></div></a></li>')


# ---- the table of every measured run ---------------------------------------------------------------------------------

def money(v: float | None) -> str:
    return "not recorded" if v is None else f"${v:.4f}"


def runs_page(site: Site) -> str:
    say = f"Recorded runs, {site.dates()}, {' and '.join(site.models)}, replayed: not live."
    blocks = []
    counted = [x for x in site.measures if not x.get("extra")]
    lines = []
    for x in counted:
        ok = sum(r["status"] in ("complete", "correct_refusal") for r in x["rows"])
        wrong = sum(r["status"] == "wrong_completion" for r in x["rows"])
        lines.append(f"{who(x['agent'])}: {ok} of {len(x['rows'])} ended correctly as scored on the day"
                     + (f", {wrong} scored as wrong completions" if wrong else ", no wrong completions"))
    for i, x in enumerate(site.measures, 1):
        s, mach = x["summary"], x["machine"]
        anchor = f"note-{i}"
        rows = []
        for n, r in enumerate(x["rows"], 1):
            w, cls = word(r["status"], r["outcome"])
            mark = f' <a class="mark" href="#{anchor}" aria-label="see the note under this table">†</a>' if r["status"] == "wrong_completion" and x.get("note") else ""
            task = escape(r["task"])
            if r["id"] in site.pages:
                task = f'<a href="{escape(site.pages[r["id"]])}">{task}</a>'
            verdict = "" if r["passed"] is None else f'<span class="{"pass" if r["passed"] else "fail"}">{"PASS" if r["passed"] else "FAIL"}</span> '
            picked = ' class="picked"' if r["id"] in site.pages else ""
            rows.append(f'<tr id="run-{escape(r["id"])}"{picked}><td class="num">{n}</td>'
                        f'<td class="id">{task}</td><td>{escape(r["variant"])}</td><td><span class="word {escape(cls)}">{escape(w)}</span>{mark}</td>'
                        f'<td class="num">{r["steps"]}</td><td class="num">{r["input_tokens"]:,}</td><td class="num">{r["output_tokens"]:,}</td>'
                        f'<td class="num">{money(r["cost_usd"])}</td><td class="why">{verdict}{escape(r["detail"] or "")}</td></tr>')
        when = mach["measured_at"].replace("T", " ").removesuffix("Z")
        summary = (f'{s["succeeded"]} of {s["runs"]} ended correctly as scored; {s["wrong_completions"]} wrong completions; median '
                   f'{s["median_steps"]:g} steps; {s["tokens"]["input"]:,} tokens in, {s["tokens"]["output"]:,} out; cost {money(s["cost_usd"])}.')
        blocks.append(f"""<section class="sheet" aria-labelledby="m{i}">
  <h2 id="m{i}">{escape(x["title"])}</h2>
  <p class="sub">{escape(summary)} Measured {escape(when)} UTC on {escape(mach["cpu"])} ({mach["logical_cpus"]} logical CPUs), {escape(mach["os"].split(" (")[0])},
  Python {escape(mach["python"])}, Playwright {escape(mach["packages"].get("playwright", "?"))} driving {BROWSER}. Raw file:
  <a href="{escape(site.repo)}/blob/main/{escape(x["file"])}">{escape(x["file"].rsplit("/", 1)[-1])}</a>.</p>
  <div class="table-wrap"><table class="numbers">
    <thead><tr><th class="num" scope="col">#</th><th scope="col">Task</th><th scope="col">Kind</th><th scope="col">Outcome</th><th class="num" scope="col">Steps</th>
    <th class="num" scope="col">Tokens in</th><th class="num" scope="col">Tokens out</th><th class="num" scope="col">Cost</th><th scope="col">The checker</th></tr></thead>
    <tbody>{"".join(rows)}</tbody></table></div>
  {f'<p class="tnote" id="{anchor}">{"† " if any(r["status"] == "wrong_completion" for r in x["rows"]) else ""}{escape(x["note"])}</p>' if x.get("note") else ""}
</section>""")
    return head(f"Browser Agent: all {site.counted} recorded runs", f"Every run of the task set with {' and '.join(site.models)}, "
                "with its outcome, tokens, cost and the checker's verdict.") + f"""<body>
<a class="skip" href="#main">Skip to the runs</a>
{band(site, say)}
{rebate(site)}<main id="main" class="page" tabindex="-1">
<section class="sheet intro" aria-labelledby="title">
  <h1 id="title">All {site.counted} real-model runs</h1>
  <p class="lede">The 18 tasks of the task set, three times each, with {escape(" and with ".join(site.models))} as the agent
  (<code>browser-agent measure --llm anthropic:&lt;model&gt; --repeats 3 --max-tokens-per-task 400000</code>). Every row is a run
  as it was scored on the day. A task linked here has its contact sheet in the replay.</p>
  <ul class="facts">{"".join(f"<li>{escape(line)}.</li>" for line in lines)}</ul>
</section>
{chr(10).join(blocks)}
</main>
{foot(site)}</body>
</html>
"""


# ---- the console's own pages: a contact sheet, and the start form ----------------------------------------------------

def config(site: Site) -> dict[str, Any]:
    """The console's /api/config as it was when the runs were recorded: an Anthropic key set, Claude Opus 5.5 the default.
    Nothing can be started from it; the replay shows the form disabled."""
    from .cli import PORTS
    from .goals import SESSIONS, SITES
    from .llm import DEFAULT_SPEC
    from .runner import DEFAULT_MODELS, agents

    offered = []
    for a in agents():
        if a["kind"] == "model":
            a = {**a, "available": a["id"] == "anthropic", "model": DEFAULT_MODELS.get(a["id"], "")}
        offered.append(a)
    return {"version": "replay", "can_start": False, "agents": offered, "default_agent": DEFAULT_SPEC, "browser": BROWSER,
            "sites": {k: {"url": f"http://127.0.0.1:{p}", "label": SITES.get(k, k)} for k, p in PORTS.items()},
            "sessions": list(SESSIONS), "can_save_sessions": False, "can_take_over": False}


def listed(site: Site) -> list[dict[str, Any]]:
    """The console's run list, as the replay's: the picked runs, each linking to its page."""
    return [{**{k: p["sheet"]["run"].get(k) for k in LIST_FIELDS}, "page": p["href"]} for p in site.picks]


def console(site: Site, title: str, say: str, data: dict[str, Any], sheet_id: str | None = None) -> str:
    page = (WEB / "sheet.html").read_text(encoding="utf-8")
    raw = f"{site.repo}/blob/main/replay/data/sheets/{sheet_id}.json" if sheet_id else f"{site.repo}/blob/main/replay/replay.yaml"
    swaps = [
        ("<title>Browser Agent · contact sheet</title>", f'{CSP_META}\n<title>{escape(title)}</title>\n<link rel="icon" href="data:,">'),
        ('<link rel="stylesheet" href="static/sheet.css">', '<link rel="stylesheet" href="static/sheet.css">\n<link rel="stylesheet" href="static/replay.css">'),
        ('<a class="skip" href="#main">Skip to the sheet</a>', '<a class="skip" href="#main">Skip to the sheet</a>\n' + band(site, say)),
        ('<span class="mark">BROWSER AGENT</span>', '<a class="mark" href="index.html">BROWSER AGENT</a>'),
        ('<h1 id="runs-title">Runs</h1>', '<h1 id="runs-title">Recorded runs in the replay</h1>'),
        ('<ul id="runs" aria-labelledby="runs-title"></ul>', ('<ul id="runs" aria-labelledby="runs-title"></ul>\n'
         f'    <p class="more"><a href="runs.html">All {site.counted} real-model runs, with outcomes</a></p>')),
        ('<main id="main" tabindex="-1">', ('<main id="main" tabindex="-1">\n    <noscript><p class="hint">The contact sheet is drawn by '
         f'JavaScript from the run recorded in this page. The same record is <a href="{escape(raw)}">in the repository</a>.</p></noscript>')),
        ('<script src="static/sheet.js"></script>', (f'<script type="application/json" id="replay">{payload(data)}</script>\n'
         '<script src="static/sheet.js"></script>')),
    ]
    for old, new in swaps:
        if old not in page:
            raise ValueError(f"web/sheet.html has changed: the replay build looks for {old!r}")
        page = page.replace(old, new, 1)
    return page


def common(site: Site) -> dict[str, Any]:
    return {"config": config(site), "runs": listed(site), "models": MODELS, "note": site.note(), "start_page": "start.html"}


def sheet_page(site: Site, p: dict[str, Any]) -> str:
    run = p["sheet"]["run"]
    model = run["model"]
    say = f"Recorded run, {day(run['started'])}, {who(model)}, replayed: not live."
    rebate_agent = f"{byline(model)} (scripted rules)" if stand_in(model) else f"{MODELS.get(model, model)}, recorded"
    data = {**common(site), "tasks": [], "sheet": p["sheet"],
            "rebate": {"agent": rebate_agent, "browser": BROWSER, "sites": "the demo sites, on the recording machine"}}
    return console(site, f"Browser Agent · {p['title']} · replay", say, data, p["run"])


def start_page(site: Site) -> str:
    from .cli import PORTS
    from .tasks import load_tasks, task_summary

    tasks = [task_summary(t) for t in load_tasks(sites={k: f"http://127.0.0.1:{p}" for k, p in PORTS.items()})]
    say = f"The console's start form, as recorded {site.dates()}, replayed: not live. Nothing can be started here."
    sites = " · ".join(f"{k} :{p}" for k, p in PORTS.items() if k != "outside")
    data = {**common(site), "tasks": tasks, "sheet": None,
            "rebate": {"agent": "none: the replay starts nothing", "browser": BROWSER, "sites": sites}}
    return console(site, "Browser Agent · start a task · replay", say, data)
