"""Saved sessions are credentials: encrypted at rest with a key from the environment, never written without one."""

from __future__ import annotations

import json

import pytest

from browser_agent.measure import Harness
from browser_agent.sites import account, portal
from browser_agent.sites.run import demo_sites
from browser_agent.store import Store

KEY = "BROWSER_AGENT_SESSION_KEY"
STATE = {"cookies": [{"name": "sid", "value": "s3cr3t-cookie-value", "domain": "portal.example", "path": "/", "expires": -1,
                      "httpOnly": True, "secure": True, "sameSite": "Lax"}], "origins": []}


def test_no_session_is_left_on_disk_in_plaintext(tmp_path):
    """The demo's prepared sessions were written as plaintext storage_state files under data/sessions."""
    with demo_sites() as sites:
        h = Harness(sites, tmp_path, Store())
        for f in (tmp_path / "sessions").glob("*") if (tmp_path / "sessions").exists() else []:
            data = f.read_bytes()
            assert portal.GOOD_SESSION.encode() not in data and account.GOOD_SESSION.encode() not in data, f
        assert h.sessions.get("portal")["cookies"][0]["value"] == portal.GOOD_SESSION  # the demo still has its sessions


def test_a_session_cannot_be_saved_without_the_key(tmp_path, monkeypatch):
    from browser_agent.sessions import SessionKeyMissing, Sessions

    monkeypatch.delenv(KEY, raising=False)
    with pytest.raises(SessionKeyMissing, match=KEY):
        Sessions(tmp_path).save("portal", STATE)
    assert not list(tmp_path.glob("*"))


def test_a_saved_session_is_encrypted_and_reads_back_only_with_its_key(tmp_path, monkeypatch):
    from browser_agent.sessions import Sessions, SessionUnreadable

    monkeypatch.setenv(KEY, "correct horse battery staple")
    path = Sessions(tmp_path).save("portal", STATE)
    raw = path.read_bytes()
    assert b"s3cr3t-cookie-value" not in raw and b"portal.example" not in raw and json.loads(raw)["cipher"] == "AES-256-GCM"
    assert Sessions(tmp_path).get("portal") == STATE and Sessions(tmp_path).names() == ["portal"]
    path.rename(tmp_path / "account.session")  # the name is bound in: a file moved to another site's name does not open
    with pytest.raises(SessionUnreadable):
        Sessions(tmp_path).get("account")
    (tmp_path / "account.session").rename(path)
    monkeypatch.setenv(KEY, "another key")
    with pytest.raises(SessionUnreadable, match="key"):
        Sessions(tmp_path).get("portal")
    monkeypatch.delenv(KEY)
    with pytest.raises(SessionUnreadable, match=KEY):
        Sessions(tmp_path).get("portal")
    with pytest.raises(ValueError):
        Sessions(tmp_path).save("../etc/x", STATE)


def test_the_session_command_refuses_to_start_without_the_key(tmp_path, monkeypatch, capsys):
    from browser_agent.cli import main

    monkeypatch.delenv(KEY, raising=False)
    assert main(["session", "portal", "http://127.0.0.1:8051/login", "--data", str(tmp_path)]) == 2
    assert KEY in capsys.readouterr().err and not (tmp_path / "sessions").exists()
