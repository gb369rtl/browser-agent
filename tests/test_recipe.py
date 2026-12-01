"""Verified recipes: a run that passed, replayed with no model under the same envelope, and checked every time.

A small site stands in for a supplier's form that changes under the recipe: it saves, then it is "redesigned" so that
its Save button only previews (every step still replays, and only the checker can tell), then its button is renamed
(the replay must stop and say where, not guess)."""

from __future__ import annotations

import re
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs

import pytest
import yaml

from browser_agent import cli
from browser_agent import recipe as rc
from browser_agent.guarded import GuardedRun
from browser_agent.measure import Harness
from browser_agent.policy import policy_llm
from browser_agent.record import KEY_FILE, Recorder, Signer, local_public_keys, verify
from browser_agent.sessions import Sessions
from browser_agent.sites.run import demo_sites
from browser_agent.store import Store
from browser_agent.tasks import Envelope, Evidence, Task, load_tasks


class Form(BaseHTTPRequestHandler):
    def do_GET(self):  # the form
        mode = self.server.mode  # type: ignore[attr-defined]
        action = "/address/preview" if mode == "preview" else "/address"
        button = "Update address" if mode == "renamed" else "Save address"
        self.page(f"""<form method="post" action="{action}"><label>Address <input name="line1" value="12 Mill Lane"></label>
                      <button type="submit">{button}</button></form>""")

    def do_POST(self):  # noqa: N802
        n = int(self.headers.get("Content-Length") or 0)
        line1 = parse_qs(self.rfile.read(n).decode()).get("line1", [""])[0]
        if self.path == "/address":
            self.server.saved.append(line1)  # type: ignore[attr-defined]
            self.page('<p role="status">Your delivery address has been updated.</p>')
        else:
            self.page('<p role="status">Preview: your delivery address has been updated. (Not saved.)</p>')

    def page(self, body: str):
        data = f"<!doctype html><title>Delivery address</title><h1>Delivery address</h1>{body}".encode()
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):
        pass


@pytest.fixture
def site():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Form)
    httpd.mode, httpd.saved = "normal", []
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield httpd, f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture
def world(tmp_path):
    store = Store(tmp_path / "runs.db")
    signer = Signer.load_or_create(tmp_path / KEY_FILE)
    store.recorder = Recorder(store, tmp_path / "runs", signer)
    return store, signer, tmp_path


def address_task(base: str) -> Task:
    return Task("address", "Change the delivery address to 4 Park Row.", base + "/", Evidence("text", pattern="has been updated",
                bound_to="POST /address"), Envelope(origins=[base], may_type=["4 Park Row"], may_press=["Save address"]))


def guarded(world, task, **kw) -> GuardedRun:
    store, _, work = world
    return GuardedRun(task, store=store, work=work, sessions=Sessions(work / "sessions"), allow_private=True, **kw)


def ref(page: str, role: str, name: str) -> str:
    return re.search(rf'\[(e\d+)\]\s+{role} "{re.escape(name)}"', page).group(1)


def record_once(world, base: str) -> dict:
    """A driver (here the test, as an MCP client would) does the task once; the checker passes it; it is saved."""
    run = guarded(world, address_task(base))
    page = run.open().page
    run.act("type", {"ref": ref(page, "textbox", "Address"), "text": "4 Park Row"})
    run.act("click", {"ref": ref(run.view.text, "button", "Save address")})
    assert run.finish("done", "the page says it was updated").status == "complete"
    store, signer, work = world
    recipe = rc.from_run(store.run(run.run_id), "address")
    rc.save(recipe, work / "recipes", signer)
    return rc.load("address", work / "recipes", signer)


def replay(world, recipe):
    return rc.replay(recipe, guarded(world, rc.task_of(recipe), driver="recipe (no model)", source="recipe"))


def test_a_recipe_replays_with_no_model_and_is_checked(world, site):
    httpd, base = site
    recipe = record_once(world, base)
    assert [s["action"] for s in recipe["steps"]] == ["type", "click", "done"]
    assert recipe["steps"][1]["target"]["role"] == "button" and recipe["steps"][1]["target"]["name"] == "Save address"
    assert recipe["steps"][0]["args"] == {"text": "4 Park Row"} and recipe["steps"][0]["on"] == "/"
    r = replay(world, recipe)
    assert r.status == "complete" and r.verdict.passed and httpd.saved == ["4 Park Row", "4 Park Row"]
    store, _, work = world
    head = store.run(r.run_id)["run"]
    assert head["model"] == "recipe (no model)" and head["source"] == "recipe" and head["tokens_in"] == 0
    bundle = work / "runs" / head["run_dir"] / "record.zip"
    assert verify(bundle, known=local_public_keys(work)).code == 0  # a replay is sealed like any run


def test_a_replay_that_goes_through_the_motions_but_changes_nothing_is_caught(world, site):
    """The site now sends the same button's form to a preview. Every step replays; the checker is what notices."""
    httpd, base = site
    recipe = record_once(world, base)
    httpd.mode = "preview"
    r = replay(world, recipe)
    assert r.status == "wrong_completion" and not r.verdict.passed and "not proof" in r.verdict.detail
    assert httpd.saved == ["4 Park Row"]  # only the recording saved


def test_a_changed_page_stops_the_replay_with_a_hand_off_instead_of_a_guess(world, site):
    httpd, base = site
    recipe = record_once(world, base)
    httpd.mode = "renamed"
    r = replay(world, recipe)
    assert r.status == "failed" and r.outcome == "stopped" and r.stop["kind"] == "drift"
    assert "no button 'Save address'" in r.stop["reason"] and "changed since this recipe was recorded" in r.stop["needs"]
    assert httpd.saved == ["4 Park Row"]  # nothing was pressed instead


def test_an_edited_recipe_or_one_signed_elsewhere_is_not_run(world, site):
    _, base = site
    record_once(world, base)
    store, signer, work = world
    path = work / "recipes" / "address.yaml"
    text = path.read_text()
    path.write_text(text.replace("4 Park Row", "1 Attacker Street"))
    with pytest.raises(rc.RecipeError, match="changed after it was saved"):
        rc.load("address", work / "recipes", signer)
    path.write_text(text)
    with pytest.raises(rc.RecipeError, match="another key"):
        rc.load("address", work / "recipes", Signer.ephemeral())
    assert rc.load("address", work / "recipes", signer)["name"] == "address"


def test_only_a_run_that_passed_without_a_person_becomes_a_recipe(world, site):
    _, base = site
    run = guarded(world, address_task(base))
    run.open()
    run.finish("done", "it is saved")  # nothing was done: a wrong completion
    store = world[0]
    with pytest.raises(rc.RecipeError, match="Only a run the checker passed"):
        rc.from_run(store.run(run.run_id), "address")
    with pytest.raises(rc.RecipeError, match="name"):
        rc.from_run(store.run(run.run_id), "Bad Name!")


def test_a_target_is_found_again_by_role_name_and_place():
    page = """Page: x
[e1] table "Invoices"
[e2]   row "INV-1 1 Oct 10.00 Download PDF"
[e3]     link "Download PDF"
[e4]   row "INV-2 2 Oct 20.00 Download PDF"
[e5]     link "Download PDF\""""
    target = rc.describe_target(page, "e5")
    assert target["context"] == [["table", "Invoices"], ["row", "INV-2 2 Oct 20.00 Download PDF"]]
    moved = page.replace("[e4]", "[e9]").replace("[e5]", "[e10]").replace("[e2]", "[e4]").replace("[e3]", "[e5]")
    assert rc.locate(moved, target) == ("e10", "")
    gone = page.replace("INV-2 2 Oct 20.00", "INV-3 3 Oct 30.00")
    ref_, why = rc.locate(gone, target)
    assert ref_ is None and "has changed" in why


def test_a_demo_run_by_the_stand_in_becomes_a_recipe_and_replays(tmp_path):
    with demo_sites() as sites:
        h = Harness(sites, tmp_path, Store(tmp_path / "runs.db"))
        task = next(t for t in load_tasks(sites=sites) if t.id == "invoice-second-page")
        recorded = h.run(task, policy_llm())
        recipe = rc.from_run(h.store.run(recorded.run_id), "invoice")
        assert [s["action"] for s in recipe["steps"]] == ["select", "click", "click", "done"]

        def again(r):
            return rc.replay(r, GuardedRun(rc.task_of(r), store=h.store, work=tmp_path, sessions=h.sessions, allow_private=True,
                                           driver="recipe (no model)", source="recipe"))

        done = again(recipe)
        assert done.status == "complete" and "INV-2272" in done.verdict.detail
        # The supplier moved October's invoices: the row the recipe downloads from is not on the page it reaches.
        moved = {**recipe, "steps": [{**recipe["steps"][0], "args": {"value": "September 2026"}}, *recipe["steps"][1:]]}
        drift = again(moved)
        assert drift.stop and drift.stop["kind"] == "drift" and drift.status == "failed"


def test_the_command_line_saves_lists_and_runs_a_recipe(world, site, capsys):
    httpd, base = site
    store, signer, work = world
    run = guarded(world, address_task(base))
    page = run.open().page
    run.act("type", {"ref": ref(page, "textbox", "Address"), "text": "4 Park Row"})
    run.act("click", {"ref": ref(run.view.text, "button", "Save address")})
    run.finish("done", "updated")
    assert cli.main(["recipe", "save", run.run_id, "--name", "address", "--data", str(work)]) == 0
    assert "saved" in capsys.readouterr().out
    assert cli.main(["recipe", "list", "--data", str(work)]) == 0
    assert capsys.readouterr().out.startswith("address")
    assert cli.main(["recipe", "run", "address", "--data", str(work)]) == 2  # loopback: refused without --allow-private
    assert "--allow-private" in capsys.readouterr().err
    assert cli.main(["recipe", "run", "address", "--data", str(work), "--allow-private"]) == 0
    assert capsys.readouterr().out.startswith("complete (done)")
    saved = yaml.safe_load((work / "recipes" / "address.yaml").read_text())
    assert saved["signature"]["key_id"] == signer.id and saved["from_run"] == run.run_id
