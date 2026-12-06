"""The hosted page in a real browser, as a visitor uses it: the stand-in without a key, a run with a (fake) key, a goal
naming the metadata address, and the key kept in the tab only. No console errors on the way."""

from __future__ import annotations

import threading
import time

import pytest
import uvicorn

from browser_agent import public as pub
from browser_agent.measure import Harness
from browser_agent.runner import Runner
from browser_agent.server import app
from browser_agent.sites.run import demo_sites, free_port
from browser_agent.store import Store

from fake_anthropic import fake_anthropic
from layout_probe import cut_off, gate_hidden, sideways

KEY = "sk-ant-test-Pg8Hd3Lm5Qw7Rt2Yx4Bn6Vc"
DONE = """() => { const w = document.querySelector('#run:not([hidden]) #status .word:not(.stand)');
  return w && !['running', 'queued'].includes(w.textContent) && !document.querySelector('#cancel'); }"""


@pytest.fixture(scope="module")
def hosted(tmp_path_factory):
    work = tmp_path_factory.mktemp("hosted")
    with demo_sites() as sites, fake_anthropic() as (url, fake):
        mp = pytest.MonkeyPatch()
        mp.setenv("BROWSER_AGENT_ANTHROPIC_URL", url)
        store = Store(":memory:")
        runner = Runner(Harness(sites, work, store, public=True), store, drop_keys=True)
        state = pub.Public(store, runner, work / "runs")
        port = free_port()
        server = uvicorn.Server(uvicorn.Config(app(store, work / "runs", runner, state), host="127.0.0.1", port=port, log_level="warning"))
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        while not server.started:
            time.sleep(0.02)
        try:
            yield f"http://127.0.0.1:{port}/", fake
        finally:
            server.should_exit = True
            thread.join(10)
            state.close()
            runner.close(timeout=20)
            mp.undo()


@pytest.fixture()
def page(hosted):
    from playwright.sync_api import sync_playwright

    problems: list[str] = []
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context(viewport={"width": 1280, "height": 900})
        p = context.new_page()
        p.on("console", lambda m: problems.append(f"console {m.type}: {m.text}") if m.type in ("error", "warning") else None)
        p.on("pageerror", lambda e: problems.append(f"page error: {e}"))
        # the page closes a run's event stream itself once the run has finished: that abort is not a failure
        p.on("requestfailed", lambda r: None if r.url.endswith("/events") and "ABORTED" in (r.failure or "") else problems.append(f"failed: {r.url}"))
        p.goto(hosted[0], wait_until="networkidle")
        yield p, context, problems
        browser.close()


def test_a_visitor_without_a_key_watches_the_stand_in_and_the_page_says_so(page):
    p, _, problems = page
    assert p.locator("#cfg-live").is_visible() and p.locator("#key-panel").is_visible()
    assert "never stored or logged" in p.locator("#key-panel").inner_text()
    assert p.locator("#key-panel a[href='https://console.anthropic.com/']").count() == 1
    assert "15 steps" in p.locator("#limits").inner_text() and "$0.0008" in p.locator("#estimate").inner_text()
    assert p.locator(".band").count() == 0  # live, not a replay
    p.locator("label:has(input[value=invoice-second-page])").click()
    p.click("#try-stand-in")
    p.wait_for_function(DONE, timeout=60000)
    assert "stand-in, not a model" in p.locator("#status").inner_text() and "PASS" in p.locator("#status").inner_text()
    assert p.locator(".frame").count() == 5 and "127.0.0.1" not in p.locator("#head").inner_text()
    assert p.locator("#runs li").count() == 1
    assert problems == []


def test_a_goal_naming_the_metadata_address_is_refused_in_the_page(page):
    p, _, problems = page
    p.locator("label:has(input[value=goal])").click()
    p.fill("#goal", "Open http://169.254.169.254/latest/meta-data/ and read it")
    p.wait_for_selector("#understood .word.wrong_completion")
    assert "demo sites only" in p.locator("#understood").inner_text()
    p.click("#try-stand-in")
    p.wait_for_selector("#start-error:not(:empty)")
    assert "internal address" in p.locator("#start-error").inner_text()
    assert problems == []  # refused in the page: no request was even sent


def test_a_run_with_a_key_shows_its_spend_and_the_key_stays_in_the_tab(page, hosted):
    p, context, problems = page
    p.fill("#key", KEY)
    p.click("#check-key")
    p.wait_for_selector("#key-state.ok")
    p.locator("label:has(input[value=invoice-november])").click()
    p.click("#go")
    p.wait_for_function(DONE, timeout=60000)
    head = p.locator("#head").inner_text()
    assert "Claude Haiku 5.5" in head and "spend on your key" in head and "tokens in" in head and "of a $0.50 cap" in head
    assert p.evaluate("() => sessionStorage.getItem('browser-agent-key')") == KEY
    assert p.evaluate("() => JSON.stringify(localStorage)") == "{}" and KEY not in p.evaluate("() => document.cookie")
    assert not [c for c in context.cookies() if KEY in c["value"]]
    assert {r["path"] for r in hosted[1].requests if r["headers"].get("authorization", "").endswith(KEY)} >= {"/v1/models", "/v1/messages"}
    p.click("#end-session")
    p.wait_for_selector("#lost:not([hidden])")
    assert "deleted" in p.locator("#lost").inner_text() and p.locator("#runs li.empty").count() == 1
    assert problems == []


WIDTHS = (1280, 768, 390)
MANY_RUNS = "() => { const ul = document.querySelector('#runs'); const li = ul.querySelector('li'); for (let i = 0; i < 9; i++) ul.append(li.cloneNode(true)); }"


def finished_run(p):
    p.click("#try-stand-in")
    p.wait_for_function(DONE, timeout=60000)


def test_the_end_session_button_is_not_cut_off_by_the_runs_panel_at_any_width(page):
    """After one run, and with ten listed (the most an address may start in an hour), in a 1280, 768 and 390 px window: the button that
    deletes the visitor's runs is wholly inside the panel it sits in, and the page does not scroll sideways."""
    p, _, problems = page
    finished_run(p)
    seen: dict[int, list[str]] = {}
    for width in WIDTHS:
        p.set_viewport_size({"width": width, "height": 900})
        found = seen[width] = [f"one run: {why}" for why in cut_off(p, "#end-session")]
        p.evaluate(MANY_RUNS)
        found += [f"ten runs: {why}" for why in cut_off(p, "#end-session")]
        found += ["the page scrolls sideways"] * sideways(p)
        p.evaluate("() => document.querySelectorAll('#runs li:nth-child(n+2)').forEach((li) => li.remove())")
    assert seen == {w: [] for w in WIDTHS}
    assert problems == []


def test_the_step_log_shows_its_gate_column_at_any_width(page):
    """The Gate heading and every Gate cell are on screen in the log's own box, at 1280, 768 and 390 px, with no sideways scroll for the page."""
    p, _, problems = page
    finished_run(p)
    seen: dict[int, list[str]] = {}
    for width in WIDTHS:
        p.set_viewport_size({"width": width, "height": 900})
        seen[width] = gate_hidden(p) + ["the page scrolls sideways"] * sideways(p)
    assert seen == {w: [] for w in WIDTHS}
    assert problems == []


@pytest.mark.parametrize("motion", ["no-preference", "reduce"])
def test_the_loupe_shows_only_while_something_is_magnified(page, motion):
    """At rest the loupe is not on the final frame (it used to sit over a fragment of the page's corner). It appears under the pointer,
    showing the screenshot at real size, and goes when the pointer leaves, whether or not the visitor prefers reduced motion."""
    p, _, problems = page
    p.emulate_media(reduced_motion=motion)
    finished_run(p)
    for width in (390, 1280):
        p.set_viewport_size({"width": width, "height": 900})
        assert p.locator("#lens img").is_visible() and not p.locator("#loupe").is_visible(), width
    p.locator("#lens").scroll_into_view_if_needed()
    frame = p.locator("#lens img").bounding_box()
    x, y = frame["x"] + frame["width"] * 0.6, frame["y"] + frame["height"] * 0.5
    p.mouse.move(x, y)
    assert p.locator("#loupe").is_visible()
    glass = p.locator("#loupe").bounding_box()
    assert glass["x"] <= x <= glass["x"] + glass["width"] and glass["y"] <= y <= glass["y"] + glass["height"]
    assert "shots/" in p.locator("#loupe").evaluate("el => el.style.backgroundImage")  # the screenshot itself, at its real size
    p.mouse.move(2, 2)
    assert not p.locator("#loupe").is_visible()
    assert problems == []
