"""Saved sessions: a site's cookies and storage after a person signed in, encrypted at rest.

A session is a credential: whoever holds the file is signed in as that person. So a session is only ever written
encrypted, with a key from the environment (BROWSER_AGENT_SESSION_KEY), and never without one. The file is
AES-256-GCM; the 256-bit key is derived from the variable with scrypt and a random salt per file, and the session's
name is bound in as associated data, so a file renamed to another site's name does not open. A file that does not
decrypt is refused with a sentence, never read as plaintext.

The demo sites' sessions are test cookies made when the sites start. They are held in memory and never written.
"""

from __future__ import annotations

import base64
import hashlib
import json
import os
import re
import secrets
from pathlib import Path
from typing import Any

KEY_VAR = "BROWSER_AGENT_SESSION_KEY"
NAME = re.compile(r"^[a-z0-9][a-z0-9_-]{0,63}$")
SCRYPT = {"n": 2**15, "r": 8, "p": 1}
SUFFIX = ".session"


class SessionKeyMissing(RuntimeError):
    """Saving needs the key, and it is not set."""


class SessionUnreadable(RuntimeError):
    """A saved session that cannot be opened: no key, the wrong key, or a damaged or renamed file."""


def _key(secret: str, salt: bytes, params: dict[str, int]) -> bytes:
    return hashlib.scrypt(secret.encode(), salt=salt, n=params["n"], r=params["r"], p=params["p"], maxmem=128 * 1024 * 1024, dklen=32)


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


def _check(name: str) -> str:
    if not NAME.match(name or ""):
        raise ValueError("A session name is lower-case letters, digits, '-' and '_', such as 'portal'.")
    return name


def merge(base: dict[str, Any] | None, extra: dict[str, Any] | None) -> dict[str, Any]:
    """Two storage states as one: extra's cookies and origins replace base's with the same name, domain and path."""
    base, extra = base or {}, extra or {}
    cookies = {(c["name"], c.get("domain"), c.get("path")): c for c in base.get("cookies", [])}
    cookies.update({(c["name"], c.get("domain"), c.get("path")): c for c in extra.get("cookies", [])})
    origins = {o["origin"]: o for o in base.get("origins", [])}
    origins.update({o["origin"]: o for o in extra.get("origins", [])})
    return {"cookies": list(cookies.values()), "origins": list(origins.values())}


class Sessions:
    """Sessions by name: the demo's in memory, saved ones as encrypted files in `directory`."""

    def __init__(self, directory: str | Path, demo: dict[str, dict[str, Any]] | None = None):
        self.directory = Path(directory)
        self.demo = dict(demo or {})

    @staticmethod
    def key_set() -> bool:
        return bool(os.environ.get(KEY_VAR))

    def path(self, name: str) -> Path:
        return self.directory / f"{_check(name)}{SUFFIX}"

    def names(self) -> list[str]:
        saved = {p.name[: -len(SUFFIX)] for p in self.directory.glob(f"*{SUFFIX}")} if self.directory.exists() else set()
        return sorted(saved | set(self.demo))

    def exists(self, name: str) -> bool:
        return name in self.demo or (NAME.match(name or "") is not None and self.path(name).exists())

    def get(self, name: str) -> dict[str, Any] | None:
        """The session's storage state, or None when there is none. A saved one wins over the demo's."""
        if not name:
            return None
        path = self.path(name)
        if not path.exists():
            return self.demo.get(name)
        secret = os.environ.get(KEY_VAR)
        if not secret:
            raise SessionUnreadable(f"There is a saved session '{name}', but {KEY_VAR} is not set, so it cannot be opened. "
                                    "Start the server with the key the session was saved with.")
        try:
            box = json.loads(path.read_text(encoding="utf-8"))
            from cryptography.hazmat.primitives.ciphers.aead import AESGCM

            key = _key(secret, base64.b64decode(box["salt"]), box["kdf"])
            plain = AESGCM(key).decrypt(base64.b64decode(box["nonce"]), base64.b64decode(box["data"]), name.encode())
            return json.loads(plain)
        except Exception as exc:  # InvalidTag (wrong key, renamed or damaged file), bad JSON, missing fields
            raise SessionUnreadable(f"The saved session '{name}' could not be opened with the key in {KEY_VAR}: the key is not the "
                                    f"one it was saved with, or the file was changed ({type(exc).__name__}). Save it again.") from None

    def save(self, name: str, state: dict[str, Any]) -> Path:
        """Encrypt and write a session. Refused without the key: a session is never written in plaintext."""
        path = self.path(name)
        secret = os.environ.get(KEY_VAR)
        if not secret:
            raise SessionKeyMissing(f"Saving a session needs {KEY_VAR}: sessions are encrypted at rest and none is written without a key. "
                                    "Set it to a long random value (for example the output of "
                                    "`python -c \"import secrets; print(secrets.token_urlsafe(32))\"`) and restart.")
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
        data = AESGCM(_key(secret, salt, SCRYPT)).encrypt(nonce, json.dumps(state).encode(), name.encode())
        box = {"format": "browser-agent session", "version": 1, "cipher": "AES-256-GCM", "kdf": {"name": "scrypt", **SCRYPT},
               "salt": _b64(salt), "nonce": _b64(nonce), "data": _b64(data)}
        self.directory.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(box), encoding="utf-8")
        os.chmod(tmp, 0o600)
        tmp.replace(path)
        return path
