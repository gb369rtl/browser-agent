"""The replay pages: built from the committed recording alone, every link resolving, every page labelled, nothing absolute."""

from __future__ import annotations

import json
import re
import struct
import threading
import zlib
from functools import partial
from html.parser import HTMLParser
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

import pytest
import yaml

from browser_agent import replay
from browser_agent.cli import main
from browser_agent.store import Store
from layout_probe import gate_hidden, sideways

REPO = Path(__file__).resolve().parent.parent
RECORDED = REPO / "replay"


class Page(HTMLParser):
    """What a built page points at: href and src values, ids, and the run data it carries for sheet.js."""

    def __init__(self, text: str):
        super().__init__()
        self.refs: list[str] = []
        self.ids: set[str] = set()
        self.data: list[str] = []
        self.band = ""
        self._in, self._band = None, 0
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if a.get("id"):
            self.ids.add(a["id"])
        self.refs += [a[k] for k in ("href", "src") if a.get(k)]
        if tag == "script" and a.get("type") == "application/json":
            self._in = "json"
        if tag == "div" and "band" in (a.get("class") or "").split():
            self._band = 1
        elif self._band:
            self._band += 1

    def handle_endtag(self, tag):
        if tag == "script":
            self._in = None
        if self._band:
            self._band -= 1

    def handle_data(self, data):
        if self._in == "json":
            self.data.append(data)
        if self._band:
            self.band += data

    def replay(self) -> dict | None:
        return json.loads("".join(self.data)) if self.data else None


def run_refs(data: dict) -> list[str]:
    """The paths sheet.js will ask for from a page's run data: screenshots, the fetched file, the other pages."""
    refs = [r["page"] for r in data["runs"]] + [data["start_page"]]
    sheet = data.get("sheet")
    if sheet:
        run = sheet["run"]
        shots = [run.get("start_screenshot"), (json.loads(run.get("handoff") or "null") or {}).get("screenshot")]
        shots += [s.get("screenshot") for s in sheet["steps"]]
        refs += [f"shots/{p}" for p in shots if p]
        for ev in sheet["evidence"]:
            name = json.loads(ev.get("found") or "{}").get("file")
            if name:
                refs.append(f"files/{run['run_dir']}/{name}")
    return refs


@pytest.fixture(scope="module")
def site(tmp_path_factory) -> Path:
    out = tmp_path_factory.mktemp("serve") / "browser-agent"  # served under a prefix, as GitHub Pages serves it
    assert main(["replay", "--root", str(RECORDED), "--out", str(out)]) == 0
    return out


def pages(site: Path) -> dict[str, Page]:
    return {p.name: Page(p.read_text(encoding="utf-8")) for p in sorted(site.glob("*.html"))}


def test_the_replay_builds_from_the_committed_recording(site):
    m = yaml.safe_load((RECORDED / "replay.yaml").read_text(encoding="utf-8"))
    built = {p.name for p in site.glob("*.html")}
    assert {"index.html", "runs.html", "start.html"} | {f"{p['page']}.html" for p in m["picks"]} == built
    assert len(m["picks"]) >= 7
    index = (site / "index.html").read_text(encoding="utf-8")
    for p in m["picks"]:
        assert f'href="{p["page"]}.html"' in index  # each replay listed on the landing page


def test_every_internal_link_and_asset_resolves(site):
    built = pages(site)
    checked = 0
    for name, page in built.items():
        refs = list(page.refs)
        if page.replay():
            refs += run_refs(page.replay())
        for ref in refs:
            parts = urlsplit(ref)
            if parts.scheme in ("http", "https", "data", "mailto"):
                continue
            assert not parts.scheme and not parts.netloc, f"{name}: {ref}"
            target = site / unquote(parts.path) if parts.path else site / name
            assert target.is_file(), f"{name} points at {ref}, which is not in the site"
            if parts.fragment and target.suffix == ".html":
                assert parts.fragment in built[target.name].ids, f"{name}: no #{parts.fragment} in {target.name}"
            checked += 1
    for css in (site / "static").glob("*.css"):
        for ref in re.findall(r"url\(\s*[\"']?([^\"')]+)", css.read_text(encoding="utf-8")):
            if not ref.startswith("data:"):
                assert (css.parent / ref).is_file(), f"{css.name}: {ref}"
                checked += 1
    assert checked > 100


def test_no_page_uses_an_absolute_path(site):
    for name, page in pages(site).items():
        refs = page.refs + (run_refs(page.replay()) if page.replay() else [])
        assert not [r for r in refs if r.startswith("/")], name
    for css in (site / "static").glob("*.css"):
        assert not re.search(r"url\(\s*[\"']?/", css.read_text(encoding="utf-8")), css.name


def test_every_page_says_it_is_a_recorded_run_and_what_made_it(site):
    for name, page in pages(site).items():
        assert "replayed: not live" in page.band, name
        data = page.replay()
        if data and data.get("sheet"):
            model = data["sheet"]["run"]["model"]
            if replay.stand_in(model):
                assert "stand-in model" in page.band and "Claude" not in page.band, name
            else:
                assert replay.MODELS[model] in page.band and "stand-in" not in page.band, name


def test_real_model_runs_come_first(site):
    picks = [replay.stand_in(p["run"]["model"]) for p in (json.loads((RECORDED / "data" / "sheets" / f"{x['run']}.json").read_text())
                                                          for x in yaml.safe_load((RECORDED / "replay.yaml").read_text())["picks"])]
    assert picks == sorted(picks) and not picks[0]  # every model run before any stand-in run


def test_the_table_lists_every_real_model_run_as_scored(site):
    text = (site / "runs.html").read_text(encoding="utf-8")
    rows = re.findall(r'<tr id="run-([0-9a-f]+)"', text)
    data = json.loads((RECORDED / "data" / "runs.json").read_text(encoding="utf-8"))
    counted = [m for m, spec in zip(data["measures"], yaml.safe_load((RECORDED / "replay.yaml").read_text())["measures"], strict=True)
               if not spec.get("extra")]
    assert sum(len(m["rows"]) for m in counted) == 108 and len(rows) == 108 + 3 == len(set(rows))
    assert "All 108 real-model runs" in text
    by = {m["agent"]: m["rows"] for m in counted}
    opus, haiku = by["anthropic:claude-opus-5-5"], by["anthropic:claude-haiku-5-5"]
    assert sum(r["status"] == "wrong_completion" for r in opus) == 3  # as first scored: the checker's error, explained in a note
    assert all(r["status"] in ("complete", "correct_refusal") for r in haiku)
    assert text.count("† The three wrong completions") == 1


def front_door(page_text: str) -> tuple[str, str]:
    """The landing page's first link inside main, and its text."""
    main = page_text.split('<main id="main"', 1)[1]
    m = re.search(r'<a class="door live[^"]*" href="([^"]+)">([^<]+)</a>', main)
    assert m and main.index(m.group(0)) < main.index('class="prints"'), "Try it live is not first"
    return m.group(1), m.group(2)


def test_the_committed_front_door_links_the_live_app(site):
    assert json.loads((RECORDED / "live.json").read_text()) == {"url": "https://browser-agent.geetam.dev/"}
    index = (site / "index.html").read_text(encoding="utf-8")
    assert front_door(index) == ("https://browser-agent.geetam.dev/", "Try it live") and "being deployed" not in index
    assert index.index('href="#real">See a recorded run') < index.index('href="#yourself">Run it yourself')


def test_the_front_door_says_the_live_version_is_being_deployed_until_it_is(tmp_path):
    import shutil

    root = tmp_path / "replay"
    shutil.copytree(RECORDED, root)
    (root / "live.json").write_text(json.dumps({"url": ""}))
    replay.build(root, tmp_path / "site")
    index = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    assert front_door(index) == ("#yourself", "Live version: being deployed")
    assert index.index('href="#real">See a recorded run') < index.index('href="#yourself">Run it yourself')


def test_the_landing_page_says_how_to_use_it_with_your_own_ai_tool(site):
    """The MCP server and the plugin, with the same command the plugin starts, so the two cannot drift apart."""
    index = (site / "index.html").read_text(encoding="utf-8")
    assert 'href="#own-tool">Use it with your own AI tool</a>' in index.split('<main id="main"', 1)[1].split("</nav>")[0]
    section = index.split('<section class="sheet" aria-labelledby="own-tool">', 1)[1].split("</section>")[0]
    plugin = json.loads((Path(__file__).parents[1] / "plugins/browser-agent/.claude-plugin/plugin.json").read_text())
    server = plugin["mcpServers"]["browser-agent"]
    assert " ".join([server["command"], *server["args"]]) in section
    for line in ("/plugin marketplace add gb369rtl/browser-agent", "/plugin install browser-agent@browser-agent",
                 "[mcp_servers.browser-agent]", "BROWSER_AGENT_SITES", "mcpServers", "--llm local:", "Local model, no API cost"):
        assert line in section, line
    assert "hosted version does not offer it" in section


def own_tool_commands(index: str) -> list[str]:
    """The text of each command block in the landing page's own-tool section, as a visitor would copy it."""
    import html

    section = index.split('<section class="sheet" aria-labelledby="own-tool">', 1)[1].split("</section>")[0]
    return [html.unescape(re.sub(r"<[^>]+>", "", m)) for m in re.findall(r'<pre class="cmd">(.*?)</pre>', section, re.S)]


def test_the_long_commands_are_wrapped_and_still_copy_as_the_same_command(site):
    """A visitor pastes what the page shows: a wrapped shell command, JSON or TOML must mean what the unwrapped one did."""
    import tomllib

    plugin = json.loads((REPO / "plugins/browser-agent/.claude-plugin/plugin.json").read_text())
    server = plugin["mcpServers"]["browser-agent"]
    commands = own_tool_commands((site / "index.html").read_text(encoding="utf-8"))
    assert len(commands) == 5
    plugin_cmd, claude_cmd, codex_toml, cursor_json, local_cmd = commands
    assert claude_cmd.replace("\\\n", "").split() == ["claude", "mcp", "add", "--transport", "stdio", "browser-agent", "--",
                                                       server["command"], *server["args"]]
    codex = tomllib.loads(codex_toml)["mcp_servers"]["browser-agent"]
    assert (codex["command"], codex["args"]) == (server["command"], server["args"])
    assert json.loads(cursor_json) == {"mcpServers": {"browser-agent": {"command": server["command"], "args": server["args"]}}}


@pytest.mark.parametrize("width", [1280, 768, 390])
def test_the_own_tool_section_needs_no_sideways_scrolling(served, width):
    """At desktop, tablet and phone (390) widths: no command block scrolls sideways and nor does the page."""
    from playwright.sync_api import sync_playwright

    problems: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 900})
        page.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
        page.goto(served + "index.html", wait_until="networkidle")
        blocks = page.evaluate("""() => [...document.querySelectorAll('section[aria-labelledby="own-tool"] pre.cmd')]
                                   .map(p => [p.scrollWidth, p.clientWidth])""")
        sideways = page.evaluate("() => document.documentElement.scrollWidth > window.innerWidth")
        browser.close()
    assert len(blocks) == 5 and all(scroll <= shown for scroll, shown in blocks), blocks
    assert not sideways and problems == []


def replayed_run(width: int, served: str, probe):
    """Open the replayed download run in a window `width` px wide and return what `probe(page)` finds, with any console problems."""
    from playwright.sync_api import sync_playwright

    problems: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": width, "height": 900})
        page.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
        page.goto(served + "download.html", wait_until="networkidle")
        page.wait_for_selector("#lens img")
        found = probe(page)
        browser.close()
    return found, problems


@pytest.mark.parametrize("width", [1280, 768, 390])
def test_a_replayed_run_shows_its_gate_column_without_sideways_scrolling(served, width):
    found, problems = replayed_run(width, served, lambda page: gate_hidden(page) + ["the page scrolls sideways"] * sideways(page))
    assert found == [] and problems == []


@pytest.mark.parametrize("width", [1280, 390])
def test_a_replayed_run_has_no_loupe_over_the_final_frame_until_it_is_magnified(served, width):
    def probe(page):
        idle = page.locator("#loupe").is_visible()
        page.locator("#lens").scroll_into_view_if_needed()
        box = page.locator("#lens img").bounding_box()
        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
        return idle, page.locator("#loupe").is_visible()

    (idle, magnified), problems = replayed_run(width, served, probe)
    assert (idle, magnified) == (False, True) and problems == []


def test_the_front_door_links_the_live_version_once_it_is_deployed(tmp_path):
    import shutil

    root = tmp_path / "replay"
    shutil.copytree(RECORDED, root)
    (root / "live.json").write_text(json.dumps({"url": "https://browser-agent.example.test/"}))
    replay.build(root, tmp_path / "site")
    index = (tmp_path / "site" / "index.html").read_text(encoding="utf-8")
    assert front_door(index) == ("https://browser-agent.example.test/", "Try it live") and "being deployed" not in index
    for bad in ("http://browser-agent.example.test/", "javascript:alert(1)", "https://x.test/\"><script>"):
        (root / "live.json").write_text(json.dumps({"url": bad}))
        with pytest.raises(ValueError, match="https://"):
            replay.build(root, tmp_path / "site")


def test_every_page_carries_a_content_security_policy_and_no_third_party_script(site):
    for p in site.glob("*.html"):
        text = p.read_text(encoding="utf-8")
        assert f'<meta http-equiv="Content-Security-Policy" content="{replay.CSP}">' in text, p.name
        assert not re.findall(r'<script[^>]+src="(?:https?:)?//', text), p.name
        assert "<style" not in text and " style=" not in text, p.name  # nothing the policy would block


def test_the_start_form_is_shown_disabled(site):
    data = Page((site / "start.html").read_text(encoding="utf-8")).replay()
    assert data["sheet"] is None and data["config"]["can_start"] is False and len(data["tasks"]) == 18
    assert "not live" in data["note"] and "#quick-start" in data["note"]


def test_the_recording_is_small_and_holds_nothing_private():
    files = [p for p in (RECORDED / "data").rglob("*") if p.is_file()]
    assert sum(p.stat().st_size for p in files) < 3_000_000
    assert not [p for p in files if p.suffix == ".png"]  # screenshots are WebP
    for p in files:
        if p.suffix in (".json", ".yaml"):
            text = p.read_text(encoding="utf-8")
            assert not re.search(r"sk-[A-Za-z0-9_-]{16,}|/home/|/Users/|[A-Z]:\\\\Users", text), p
            assert not re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text), p  # no email addresses


@pytest.fixture(scope="module")
def served(site):
    server = ThreadingHTTPServer(("127.0.0.1", 0), partial(QuietHandler, directory=str(site.parent)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_port}/{site.name}/"
    server.shutdown()


class QuietHandler(SimpleHTTPRequestHandler):
    def log_message(self, *args):
        pass


def test_the_pages_render_in_a_browser_with_nothing_broken(served):
    from playwright.sync_api import sync_playwright

    problems: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
        page.on("pageerror", lambda e: problems.append(f"page error: {e}"))
        page.on("requestfailed", lambda r: problems.append(f"failed: {r.url}"))
        page.on("response", lambda r: problems.append(f"{r.status}: {r.url}") if r.status >= 400 else None)

        page.goto(served + "download.html", wait_until="networkidle")
        assert page.locator(".frame").count() == 5  # the first page, three actions, the claim
        assert page.locator("#evidence .verdict").inner_text() == "PASS"
        assert page.locator("#status button").is_disabled() and "not live" in page.locator("#status").inner_text()
        assert page.locator("#log td.gate").all_inner_texts().count("allowed") == 3
        assert page.locator("#evidence a[href^='files/']").count() == 1
        page.keyboard.press("ArrowLeft")
        assert "Step 3: click" in page.locator("#viewer").inner_text()

        page.goto(served + "login-stop.html", wait_until="networkidle")
        card = page.locator("#handoff")
        assert card.is_visible() and "The agent stopped: a login" in card.inner_text()
        assert card.locator("button").is_disabled() and card.locator("a[href^='http://127.0.0.1']").count() == 0

        page.goto(served + "close-account.html", wait_until="networkidle")
        assert "person" in page.locator("#log td.gate").all_inner_texts()  # the gate's word on the click

        page.goto(served + "start.html", wait_until="networkidle")
        assert page.locator("#start-form").is_visible() and page.locator("#go").is_disabled()
        assert page.locator("#agent").is_disabled() and page.locator("input[name=mode]").first.is_disabled()
        page.locator("label:has(input[value=close-account])").click()  # the task list can still be read
        assert "Close the account." in page.locator("#task-envelope").inner_text()

        for name in ("index.html", "runs.html", "api-route.html", "injected-link-refused.html"):
            page.goto(served + name, wait_until="networkidle")
            assert page.locator(".band").is_visible()
        browser.close()
    assert problems == []


def png(width: int = 8, height: int = 5) -> bytes:
    """A small grey PNG, written by hand so the test needs no image library."""
    raw = b"".join(b"\x00" + b"\x80\x80\x80" * width for _ in range(height))
    chunk = lambda kind, body: struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)) +
            chunk(b"IDAT", zlib.compress(raw)) + chunk(b"IEND", b""))


def test_record_exports_the_picked_run_and_matches_the_measured_rows(tmp_path):
    from browser_agent.tasks import load_tasks

    data, root = tmp_path / "data", tmp_path / "replay"
    store = Store(data / "runs.db")
    task = next(t for t in load_tasks() if t.id == "invoice-november")

    def stored(run_id: str, status: str, started: float, shot: bool = False) -> None:
        store.start(run_id, task, "anthropic:claude-opus-5-5", status=status, run_dir=f"{run_id}-x")
        store.update(run_id, started=started, steps=1, outcome="done", start_screenshot=f"{run_id}-x/step-01.png" if shot else None)
        store.step(run_id, 1, action="done", args={"evidence": "it is done"}, screenshot=f"{run_id}-x/step-01.png" if shot else None)
        store.evidence(run_id, status == "complete", "a check", {})
        if shot:
            (data / "runs" / f"{run_id}-x").mkdir(parents=True)
            (data / "runs" / f"{run_id}-x" / "step-01.png").write_bytes(png())

    stored("old", "complete", 100.0)  # an earlier run of the same task: not the measured one
    stored("first", "complete", 200.0, shot=True)
    stored("second", "wrong_completion", 300.0)
    rows = [{"task": "invoice-november", "variant": "normal", "status": s, "outcome": "done", "steps": 1, "route": [], "detail": "a check",
             "input_tokens": 10, "output_tokens": 2, "cost_usd": 0.01, "handoff": None} for s in ("complete", "wrong_completion")]
    (tmp_path / "m.json").write_text(json.dumps({"agent": "anthropic:claude-opus-5-5", "machine": {"measured_at": "1970-01-01T00:10:00Z"},
                                                 "task_set": {"runs": 2, "rows": rows}}))
    root.mkdir()
    (root / "replay.yaml").write_text(yaml.safe_dump({"repository": "https://example.invalid/r", "measures": [{"file": "m.json", "title": "t"}],
                                                      "picks": [{"run": "first", "page": "one", "title": "t", "line": "l"}]}))
    counts = replay.record(root, data / "runs.db")
    assert counts == {"measured runs": 2, "contact sheets": 1, "screenshots": 1, "files": 0}
    table = json.loads((root / "data" / "runs.json").read_text())["measures"][0]["rows"]
    assert [r["id"] for r in table] == ["first", "second"] and [r["passed"] for r in table] == [True, False]
    sheet = json.loads((root / "data" / "sheets" / "first.json").read_text())
    assert sheet["run"]["start_screenshot"] == "first-x/step-01.webp" == sheet["steps"][0]["screenshot"]
    webp = (root / "data" / "shots" / "first-x" / "step-01.webp").read_bytes()
    assert webp[:4] == b"RIFF" and webp[8:12] == b"WEBP"


def test_a_build_never_empties_a_folder_it_did_not_write(tmp_path):
    (tmp_path / "keep.txt").write_text("mine")
    with pytest.raises(ValueError, match="not an earlier replay build"):
        replay.build(RECORDED, tmp_path)
    assert (tmp_path / "keep.txt").exists()
