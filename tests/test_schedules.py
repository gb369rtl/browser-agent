"""Schedules: a task or a recipe that runs by itself, and a notification with a link when a run needs a person."""

from __future__ import annotations

import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from browser_agent import cli
from browser_agent import recipe as rc
from browser_agent.measure import Harness
from browser_agent.policy import policy_llm
from browser_agent.runner import Runner
from browser_agent.schedules import Schedule, Scheduler, Schedules, parse_every
from browser_agent.sites.run import demo_sites
from browser_agent.store import Store
from browser_agent.tasks import load_tasks


class Hook(BaseHTTPRequestHandler):
    def do_POST(self):  # noqa: N802
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0)).decode()
        self.server.got.append((self.headers.get("Title", ""), body))  # type: ignore[attr-defined]
        self.send_response(200)
        self.end_headers()

    def log_message(self, *args):
        pass


@pytest.fixture
def hook():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Hook)
    httpd.got = []
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield httpd, f"http://127.0.0.1:{httpd.server_address[1]}/topic"
    httpd.shutdown()


@pytest.fixture(scope="module")
def console(tmp_path_factory):
    work = tmp_path_factory.mktemp("schedules")
    with demo_sites() as sites:
        store = Store(work / "runs.db")
        h = Harness(sites, work, store)
        runner = Runner(h, store)
        yield work, h, runner
        runner.close()


def settle(runner, run_id, timeout=60):
    end = time.time() + timeout
    while time.time() < end:
        live = runner.live.get(run_id)
        if live is not None and live.finished:
            return runner.store.run(run_id)
        time.sleep(0.2)
    raise AssertionError("the scheduled run did not finish")


def test_how_often_is_read_and_too_often_is_refused():
    assert parse_every("30m") == 1800 and parse_every("1d") == 86400 and parse_every(" 2w ") == 14 * 86400
    for bad in ("", "1", "4m", "1y", "-1d"):
        with pytest.raises(ValueError):
            parse_every(bad)


def test_a_scheduled_run_that_stops_at_a_login_tells_the_person_with_a_link_and_waits(console, hook, tmp_path):
    work, h, runner = console
    httpd, url = hook
    book = Schedules(tmp_path / "schedules.json")
    book.add(Schedule("portal-monthly", parse_every("30d"), task="invoice-no-session", notify=url))
    s = Scheduler(book, runner, recipes=work / "recipes", signer=h.signer, base_url="http://127.0.0.1:8050")
    now = time.time()
    [run_id] = s.tick(now)
    settle(runner, run_id)
    assert s.tick(now + 60) == [] and len(httpd.got) == 1  # told once, not started again before it is due
    title, body = httpd.got[0]
    assert "'portal-monthly' needs you (a login)" in title
    assert f"http://127.0.0.1:8050/#run/{run_id}" in body and "same run goes on" in body
    assert runner.resumable(run_id)["kind"] == "login"  # waiting there for the person
    assert s.tick(now + 120) == [] and len(httpd.got) == 1
    [saved] = book.all()
    assert saved.last_run == run_id and saved.told and saved.next_at == pytest.approx(now + 30 * 86400)
    assert runner.store.run(run_id)["run"]["source"] == "schedule portal-monthly"


def test_a_scheduled_recipe_that_passes_says_nothing(console, hook, tmp_path):
    work, h, runner = console
    httpd, url = hook
    task = next(t for t in load_tasks(sites=h.sites) if t.id == "invoice-second-page")
    recorded = h.run(task, policy_llm())
    rc.save(rc.from_run(h.store.run(recorded.run_id), "october-invoice"), work / "recipes", h.signer)
    book = Schedules(tmp_path / "schedules.json")
    book.add(Schedule("october", parse_every("1d"), recipe="october-invoice", notify=url))
    s = Scheduler(book, runner, recipes=work / "recipes", signer=h.signer, base_url="http://x")
    now = time.time()
    [run_id] = s.tick(now)
    run = settle(runner, run_id)
    s.tick(now + 1)
    assert run["run"]["status"] == "complete" and run["run"]["model"] == "recipe (no model)" and httpd.got == []
    assert book.all()[0].last_status == "complete"


def test_a_schedule_whose_task_is_gone_says_so(console, hook, tmp_path):
    work, h, runner = console
    httpd, url = hook
    book = Schedules(tmp_path / "schedules.json")
    book.add(Schedule("old", parse_every("1d"), task="no-such-task", notify=url))
    s = Scheduler(book, runner, recipes=work / "recipes", signer=h.signer, base_url="http://x")
    assert s.tick() == [] and "could not start" in httpd.got[0][0] and "no-such-task" in httpd.got[0][1]


def test_the_command_line_adds_lists_and_removes(tmp_path, capsys):
    data = ["--data", str(tmp_path)]
    assert cli.main(["schedule", "add", "monthly", "--every", "30d", "--task", "invoice-november", "--notify", "https://ntfy.sh/x", *data]) == 0
    assert "every 43200 minutes" in capsys.readouterr().out
    assert cli.main(["schedule", "add", "bad", "--every", "1d", *data]) == 2  # neither a task nor a recipe
    assert cli.main(["schedule", "add", "bad", "--every", "1d", "--task", "x", "--notify", "file:///etc/passwd", *data]) == 2
    capsys.readouterr()
    assert cli.main(["schedule", "list", *data]) == 0 and "monthly" in capsys.readouterr().out
    assert cli.main(["schedule", "remove", "monthly", *data]) == 0 and Schedules(tmp_path / "schedules.json").all() == []


def test_the_hosted_version_never_starts_the_scheduler(monkeypatch, tmp_path):
    monkeypatch.setenv("PUBLIC_MODE", "1")
    with pytest.raises(RuntimeError, match="hosted version"):
        Scheduler(Schedules(tmp_path / "s.json"), None, recipes=tmp_path, signer=None, base_url="http://x").start()
