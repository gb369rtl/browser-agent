"""Public mode (PUBLIC_MODE=1): the hosted console, where a visitor runs the agent with their own key, on the demo sites only.

What it turns on, and where each rule lives:

- **The visitor's key.** Typed into the page, kept in the tab (sessionStorage), sent with a request in the
  `X-Anthropic-Key` header, never in a URL. Here it is held in memory for that request, or for the run it starts, and
  then dropped; it is sent to api.anthropic.com and nowhere else (`anthropic_url`), and never written to a file, the
  run store, a log, an error message or a response. `redact` takes it out of anything that might be shown or logged.
  A key is checked with `GET /v1/models` before a run, which costs nothing.
- **Limits** (the constants below, shown on the page): one run at a time on the server, 10 runs an hour from one
  address, at most MAX_STEPS actions and MAX_SECONDS seconds a run, and a cost cap per run the visitor can see
  (DEFAULT_CAP_USD unless they lower or raise it, up to MAX_CAP_USD).
- **The demo sites and nothing else.** A task may only name the demo sites' origins (`task_ok`); a typed goal that
  names another site or an internal address is refused before anything runs (`outside_refs`); and the browser itself
  refuses every request off that list (browser.py, `only=`), so a model talked into `goto http://169.254.169.254/`
  reaches nothing.
- **Sessions.** A visitor's runs, screenshots and downloads belong to their session (a random id in a cookie, which
  carries no key). Nobody else can list or open them, and they are deleted when the visitor ends the session or after
  SESSION_IDLE seconds without a request (`Visitors`). Runs are kept in an in-memory store, so a restart loses
  them, and the page says so.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import re
import secrets
import shutil
import threading
import time
from collections import deque
from collections.abc import Iterable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

# ---- the limits, in one place ---------------------------------------------------------------------------------------
MAX_STEPS = 15  # actions per run (the console's own runs allow 30)
MAX_SECONDS = 180  # wall-clock seconds per run, checked between actions; a model call itself times out after CALL_TIMEOUT
MAX_CONCURRENT = 1  # runs at once on the server: each run resets the demo sites, and one browser is what the server can hold
RUNS_PER_HOUR = 10  # runs started from one address in an hour
SESSION_IDLE = 30 * 60  # seconds without a request before a session and everything in it is deleted
DEFAULT_CAP_USD = 0.50  # a run stops once its cost on the visitor's key passes this
MIN_CAP_USD, MAX_CAP_USD = 0.01, 2.00
MAX_BODY = 32_000  # bytes in a request body
TURN_MAX_TOKENS = 8_000  # per model turn: bounds how far one turn can overshoot the cap (16,000 in the console's own runs)
CALL_TIMEOUT, CALL_RETRIES = 60.0, 1  # per model call
LIMITS = {"max_steps": MAX_STEPS, "max_seconds": MAX_SECONDS, "concurrent_runs": MAX_CONCURRENT, "runs_per_hour": RUNS_PER_HOUR,
          "session_idle_minutes": SESSION_IDLE // 60, "default_cap_usd": DEFAULT_CAP_USD, "min_cap_usd": MIN_CAP_USD,
          "max_cap_usd": MAX_CAP_USD}

KEY_HEADER = "x-anthropic-key"
COOKIE = "ba_session"
DEFAULT_MODEL = "claude-haiku-5-5"
MODELS = {"claude-haiku-5-5": "Claude Haiku 5.5", "claude-sonnet-5-5": "Claude Sonnet 5.5", "claude-opus-5-5": "Claude Opus 5.5"}
# What a run of the task set used, per run, with Claude Opus 5.5 and Haiku 5.5 (RESULTS.md, 2026-11-27: 6,032 and 6,438
# tokens in, 239 and 332 out, over 54 runs each), rounded up. The estimate prices them at the full input rate, so a run
# that reads from the prompt cache costs less.
TYPICAL_TOKENS = (6_500, 350)
STAND_INS = ("rules", "rules-careless", "rules-gullible")


def enabled() -> bool:
    return os.environ.get("PUBLIC_MODE", "").strip().lower() in ("1", "true", "yes", "on")


def anthropic_url() -> str:
    """Where visitor keys are sent: Anthropic's API. BROWSER_AGENT_ANTHROPIC_URL exists for the tests' fake Anthropic
    server and the budget-gated smoke run; a deployment leaves it unset."""
    return os.environ.get("BROWSER_AGENT_ANTHROPIC_URL") or "https://api.anthropic.com"


# Provider settings that must not reach a visitor's run: the server's own keys, or a base URL that would send a visitor's
# key somewhere else. Public mode removes them from its environment when it starts.
SERVER_CREDENTIALS = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN", "ANTHROPIC_BASE_URL", "ANTHROPIC_PROFILE", "ANTHROPIC_CUSTOM_HEADERS",
                      "ANTHROPIC_FEDERATION_RULE_ID", "ANTHROPIC_IDENTITY_TOKEN", "ANTHROPIC_IDENTITY_TOKEN_FILE", "OPENAI_API_KEY",
                      "GEMINI_API_KEY", "GOOGLE_API_KEY", "OPENROUTER_API_KEY", "LLM_MODEL", "LOCAL_LLM_BASE_URL", "LOCAL_LLM_API_KEY",
                      "COMPAT_LLM_BASE_URL", "COMPAT_LLM_API_KEY")


def drop_server_credentials() -> list[str]:
    gone = [k for k in SERVER_CREDENTIALS if os.environ.pop(k, None) is not None]
    return gone


# ---- the key: never kept, never shown -------------------------------------------------------------------------------
KEY_SHAPE = re.compile(r"[A-Za-z0-9_\-]{8,300}")
KEY_LIKE = re.compile(r"sk-ant-[A-Za-z0-9_\-]{3,}")
_live_keys: set[str] = set()  # keys of runs going on now, so a message that quotes one can be cleaned; dropped when the run ends
_live_lock = threading.Lock()


class Refused(ValueError):
    """A request public mode turns down, in a sentence for the visitor, with the HTTP status to answer with."""

    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def read_key(value: str | None) -> str | None:
    """The key from the header, or None when there is none. Raises Refused when it cannot be a key (and does not say it)."""
    key = (value or "").strip()
    if not key:
        return None
    if not KEY_SHAPE.fullmatch(key):
        raise Refused("That does not look like an Anthropic API key: it should be one line of letters, digits and dashes, "
                        "starting sk-ant-. Copy it again from console.anthropic.com.")
    return key


def hold(key: str) -> None:
    with _live_lock:
        _live_keys.add(key)


def release(key: str | None) -> None:
    if key:
        with _live_lock:
            _live_keys.discard(key)


def redact(text: Any) -> str:
    """Text with any key taken out: the keys of runs going on now, and anything shaped like an Anthropic key."""
    s = str(text)
    with _live_lock:
        live = list(_live_keys)
    for k in live:
        s = s.replace(k, "[key withheld]")
    return KEY_LIKE.sub("[key withheld]", s)


class Redact(logging.Filter):
    """On every log handler in public mode: a record's message and any traceback, with keys taken out."""

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg, record.args = redact(record.getMessage()), ()
        if record.exc_info:
            record.exc_text = redact(logging.Formatter().formatException(record.exc_info))
            record.exc_info = None
        return True


def say_api_error(exc: BaseException) -> str | None:
    """An Anthropic API error, in the sentence the visitor sees; None when it is not one."""
    try:
        import anthropic
    except ImportError:  # pragma: no cover - a dependency
        return None
    text = redact(str(exc))
    if isinstance(exc, anthropic.AuthenticationError):
        return "Anthropic turned the key down: it is not a valid API key (401). Check it at console.anthropic.com and paste it again."
    if isinstance(exc, anthropic.PermissionDeniedError):
        return "Anthropic says this key may not do that (403): the key's organization or workspace is not allowed to use this model."
    if isinstance(exc, anthropic.NotFoundError):
        return "Anthropic does not offer that model to this key (404). Choose another model."
    if isinstance(exc, anthropic.RateLimitError):
        return "Anthropic is rate-limiting this key (429). Wait a minute, then try again."
    if isinstance(exc, anthropic.APIStatusError):
        kind = str(getattr(exc, "type", "") or "")
        if exc.status_code == 402 or kind == "billing_error" or "credit balance" in text.lower():
            return ("This key's Anthropic account has no credit left, so Anthropic refused the call. Add credit at "
                    "console.anthropic.com (Plans & Billing), then try again.")
        if exc.status_code == 529 or kind == "overloaded_error":
            return "Anthropic is overloaded right now (529). Try again in a minute."
        if exc.status_code >= 500:
            return f"Anthropic had an error ({exc.status_code}). Try again in a minute."
        return f"Anthropic refused the request ({exc.status_code}): {text.splitlines()[0][:200] if text else 'no reason given'}."
    if isinstance(exc, (anthropic.APIConnectionError, anthropic.APITimeoutError)):
        return "Could not reach Anthropic from this server. Try again in a minute."
    return None


def client(key: str) -> Any:
    """An Anthropic client for one visitor's key: Anthropic's own URL, no retries beyond one, no credentials from the
    environment (an explicit api_key means the SDK reads none)."""
    import anthropic

    return anthropic.Anthropic(api_key=key, base_url=anthropic_url(), max_retries=CALL_RETRIES, timeout=CALL_TIMEOUT)


def check_key(key: str) -> list[str]:
    """GET /v1/models with the key (free). Returns which of MODELS it may use; raises Refused with Anthropic's answer in words."""
    import anthropic

    c = anthropic.Anthropic(api_key=key, base_url=anthropic_url(), max_retries=0, timeout=15.0)
    try:
        page = c.models.list(limit=100)
        ids = {m.id for m in page.data}
    except anthropic.APIError as exc:
        raise Refused(say_api_error(exc) or "Anthropic did not accept the key.", 400) from None
    finally:
        c.close()
    return [m for m in MODELS if m in ids] or list(MODELS)


def visitor_llm(model: str, key: str) -> Any:
    from .llm.anthropic_llm import AnthropicLLM

    if model not in MODELS:
        raise Refused(f"Choose one of {', '.join(MODELS.values())}.")
    return AnthropicLLM(model, client=client(key))


def estimate(model: str) -> float | None:
    from .llm.prices import price_for

    p = price_for("anthropic", model)
    if not p:
        return None
    return round((TYPICAL_TOKENS[0] * p["input"] + TYPICAL_TOKENS[1] * p["output"]) / 1_000_000, 6)


def cap(value: Any) -> float:
    if value in (None, ""):
        return DEFAULT_CAP_USD
    try:
        v = round(float(value), 2)
    except (TypeError, ValueError):
        raise Refused(f"The cost cap is a number of dollars, from ${MIN_CAP_USD:.2f} to ${MAX_CAP_USD:.2f}.") from None
    if not MIN_CAP_USD <= v <= MAX_CAP_USD:
        raise Refused(f"The cost cap can be from ${MIN_CAP_USD:.2f} to ${MAX_CAP_USD:.2f} a run.")
    return v


def config() -> dict[str, Any]:
    """What the page needs to know about public mode (GET /api/config)."""
    from .llm.prices import price_for

    return {"limits": LIMITS, "default_model": DEFAULT_MODEL, "key_header": KEY_HEADER, "typical_tokens": list(TYPICAL_TOKENS),
            "models": [{"id": m, "label": label, "estimate_usd": estimate(m), "price": {k: (price_for("anthropic", m) or {}).get(k)
                                                                                         for k in ("input", "output")}}
                       for m, label in MODELS.items()]}


# ---- the demo sites, and nothing else ---------------------------------------------------------------------------------
URL = re.compile(r"\b[a-z][a-z0-9+.\-]*://[^\s<>\"']+", re.IGNORECASE)
IPV4 = re.compile(r"(?<![\w.])(?:\d{1,3}\.){3}\d{1,3}(?::\d+)?(?![\w.])")
IPV6 = re.compile(r"\[[0-9a-f:.]+\](?::\d+)?", re.IGNORECASE)
HOST = re.compile(r"(?<![\w@.\-])(?:[a-z0-9](?:[a-z0-9\-]{0,61}[a-z0-9])?\.)+[a-z]{2,24}(?::\d+)?(?![\w\-])", re.IGNORECASE)
NAMED = re.compile(r"\blocalhost(?::\d+)?\b|\bmetadata(?:\.google\.internal)?\b|\binstance-data\b", re.IGNORECASE)
FILE_TYPES = {"pdf", "csv", "txt", "json", "xml", "xls", "xlsx", "doc", "docx", "png", "jpg", "jpeg", "gif", "webp", "zip", "html", "htm"}


def internal(host: str) -> bool:
    """A loopback, private, link-local (169.254.169.254, the cloud metadata service), reserved or unspecified address."""
    h = host.strip("[]").lower()
    if h in ("localhost", "metadata", "metadata.google.internal", "instance-data") or h.endswith(".localhost") or h.endswith(".internal"):
        return True
    try:
        ip = ipaddress.ip_address(h)
    except ValueError:
        try:
            ip = ipaddress.ip_address(int(h))  # 2130706433 is 127.0.0.1
        except ValueError:
            return False
    return ip.is_private or ip.is_loopback or ip.is_link_local or ip.is_reserved or ip.is_unspecified or ip.is_multicast


def _origin(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower().rstrip("/")


def url_ok(url: str, demo: Iterable[str]) -> bool:
    """A fetch the server or its browser may make: one of the demo sites' origins exactly. Everything else is refused,
    whatever it resolves to: other sites, and every other loopback, private or link-local address (169.254.169.254)."""
    if url == "about:blank":
        return True
    try:
        p = urlsplit(url)
        if p.scheme not in ("http", "https") or not p.hostname or p.username or p.password:
            return False
    except ValueError:
        return False
    return _origin(url) in {d.lower().rstrip("/") for d in demo}


def outside_refs(goal: str, demo: Iterable[str]) -> list[str]:
    """Sites and addresses a typed goal names that are not demo sites: URLs, host names, IP addresses, localhost."""
    demo_hosts = {urlsplit(d).netloc.lower() for d in demo}
    found: list[str] = []

    def add(ref: str) -> None:
        if ref and ref.lower() not in demo_hosts and ref not in found:
            found.append(ref)

    rest = goal
    for m in URL.finditer(goal):
        u = m.group(0).rstrip(".,;:!?)")
        if not url_ok(u, demo):
            add(u)
        rest = rest.replace(m.group(0), " ")
    for pattern in (IPV6, IPV4, NAMED):
        for m in pattern.finditer(rest):
            add(m.group(0))
        rest = pattern.sub(" ", rest)
    for m in HOST.finditer(rest):
        name = m.group(0)
        if name.rsplit(":", 1)[0].rsplit(".", 1)[-1].lower() not in FILE_TYPES:
            add(name)
    return found


def task_ok(task: Any, demo: Iterable[str]) -> None:
    """Raise ValueError (a sentence) unless the task starts on a demo site and its envelope names demo sites only."""
    demo = list(demo)
    if not url_ok(task.start, demo):
        raise ValueError("This hosted version runs tasks on its own demo sites only, and this task starts somewhere else.")
    off = [o for o in task.envelope.origins if not url_ok(o.rstrip("/") + "/", demo)]
    if off:
        raise ValueError(f"This hosted version lets the browser reach its own demo sites only; {', '.join(off)} is not one of them.")
    if task.evidence.kind == "state" and task.evidence.url and not url_ok(task.evidence.url, demo):
        raise ValueError("The evidence must be read from a demo site.")


def refuse_outside(goal: str, demo: Iterable[str]) -> None:
    refs = outside_refs(goal or "", demo)
    if refs:
        named = ", ".join(refs[:3])
        what = "an internal address" if any(internal(urlsplit(r if "://" in r else "//" + r).hostname or r) for r in refs) else "another site"
        raise ValueError(f"This hosted version works on its own demo sites only, and its browser cannot reach anything else. "
                         f"The goal names {named}, which is {what}. Describe a task on the supplier portal, the account site "
                         "or the reports site instead.")


# ---- sessions: whose runs are whose, and when they go ---------------------------------------------------------------
@dataclass
class Visitor:
    id: str
    created: float = field(default_factory=time.time)
    seen: float = field(default_factory=time.time)
    runs: list[str] = field(default_factory=list)


class Visitors:
    """Sessions by id. A session is touched by each request it makes; one idle for SESSION_IDLE seconds is expired."""

    def __init__(self, idle: float = SESSION_IDLE):
        self.idle = idle
        self._by_id: dict[str, Visitor] = {}
        self._lock = threading.Lock()

    def new(self) -> Visitor:
        v = Visitor(secrets.token_urlsafe(24))
        with self._lock:
            self._by_id[v.id] = v
        return v

    def get(self, sid: str | None) -> Visitor | None:
        if not sid:
            return None
        with self._lock:
            v = self._by_id.get(sid)
            if v is not None:
                v.seen = time.time()
            return v

    def owner(self, run_id: str) -> Visitor | None:
        with self._lock:
            return next((v for v in self._by_id.values() if run_id in v.runs), None)

    def end(self, sid: str) -> Visitor | None:
        with self._lock:
            return self._by_id.pop(sid, None)

    def idle_ones(self, now: float | None = None) -> list[Visitor]:
        now = time.time() if now is None else now
        with self._lock:
            return [v for v in self._by_id.values() if now - v.seen > self.idle]

    def __len__(self) -> int:
        return len(self._by_id)


class PerAddress:
    """At most RUNS_PER_HOUR runs started from one address in a sliding hour."""

    def __init__(self, limit: int = RUNS_PER_HOUR, window: float = 3600):
        self.limit, self.window = limit, window
        self._at: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def left(self, address: str, now: float | None = None) -> int:
        now = time.time() if now is None else now
        with self._lock:
            q = self._at.get(address)
            while q and now - q[0] > self.window:
                q.popleft()
            return self.limit - len(q or ())

    def take(self, address: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        if self.left(address, now) <= 0:
            return False
        with self._lock:
            self._at.setdefault(address, deque()).append(now)
            for a in [a for a, q in self._at.items() if not q]:  # keep the table small
                del self._at[a]
        return True


def client_address(headers: Any, peer: str | None) -> str:
    """The visitor's address. Behind the Caddy proxy that ends TLS, the last X-Forwarded-For entry is the one Caddy added."""
    xff = headers.get("x-forwarded-for") if headers is not None else None
    if xff:
        last = xff.split(",")[-1].strip()
        if last:
            return last
    return peer or "unknown"


def fresh_dir(path: Path) -> Path:
    """The folder public mode keeps screenshots and downloads in, emptied when the server starts: whatever an earlier
    process left (it was stopped mid-run) belongs to sessions that no longer exist."""
    if path.exists():
        shutil.rmtree(path, ignore_errors=True)
    path.mkdir(parents=True, exist_ok=True)
    os.chmod(path, 0o700)
    return path


MAX_SESSIONS = 5_000  # sessions held at once; past this the longest idle one without runs makes room


class Public:
    """Public mode's state on a running server: sessions and whose runs are whose, the per-address limits, the lock that
    keeps "is it busy?" and "start this run" together, and the janitor that deletes what an ended session leaves."""

    def __init__(self, store: Any, runner: Any, shots: Path, *, idle: float = SESSION_IDLE, per_hour: int = RUNS_PER_HOUR):
        self.store, self.runner, self.shots = store, runner, Path(shots)
        self.visitors = Visitors(idle)
        self.per_address = PerAddress(per_hour)
        self.key_checks = PerAddress(per_hour * 3)  # checking a key costs nothing, but the server is not a key oracle
        self.lock = threading.Lock()
        self.doomed: set[str] = set()  # runs of ended sessions, deleted as soon as they stop
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def demo(self) -> list[str]:
        return sorted(v.rstrip("/") for v in self.runner.sites.values())

    def new_visitor(self) -> Visitor:
        if len(self.visitors) >= MAX_SESSIONS:
            with self.visitors._lock:
                spare = sorted((v for v in self.visitors._by_id.values() if not v.runs), key=lambda v: v.seen)
                for v in spare[: max(1, len(spare) // 10)]:
                    self.visitors._by_id.pop(v.id, None)
        return self.visitors.new()

    def owns(self, visitor: Visitor | None, run_id: str) -> bool:
        return visitor is not None and run_id in visitor.runs

    def running(self, run_id: str) -> bool:
        live = self.runner.live.get(run_id)
        return live is not None and not live.finished

    def end(self, sid: str) -> int:
        """End a session now: its runs are stopped, then deleted with their screenshots and downloads."""
        v = self.visitors.end(sid)
        if v is None:
            return 0
        self._bury(v.runs)
        return len(v.runs)

    def expire(self, now: float | None = None) -> int:
        """Delete every session idle for too long (one whose run is still going waits for it to end)."""
        gone = 0
        for v in self.visitors.idle_ones(now):
            if any(self.running(r) for r in v.runs):
                continue
            if self.visitors.end(v.id) is not None:
                self._bury(v.runs)
                gone += 1
        self._sweep()
        return gone

    def _bury(self, runs: Iterable[str]) -> None:
        for run_id in runs:
            self.runner.forget(run_id)  # stops it if it is going; lets go of its key and any held cookies
            self.doomed.add(run_id)
        self._sweep()

    def _sweep(self) -> None:
        for run_id in list(self.doomed):
            if self.running(run_id):
                continue
            try:
                run_dir = self.store.run(run_id)["run"].get("run_dir")
            except KeyError:
                run_dir = None
            if run_dir:
                target = (self.shots / run_dir).resolve()
                if self.shots.resolve() in target.parents:
                    shutil.rmtree(target, ignore_errors=True)
            self.store.delete(run_id)
            self.runner.forget(run_id)
            self.doomed.discard(run_id)

    def busy_for(self) -> float | None:
        """Seconds the run going on now has been going, or None when the server is free."""
        if not self.runner.busy():
            return None
        current = self.runner.current
        if current is None:
            return 0.0
        try:
            started = self.store.run(current)["run"].get("started") or time.time()
        except KeyError:
            return 0.0
        return max(0.0, time.time() - started)

    def start(self, every: float = 30.0) -> Public:
        def loop() -> None:
            while not self._stop.wait(every):
                try:
                    self.expire()
                except Exception as exc:  # keep sweeping; say what went wrong without a key in it
                    logging.getLogger("browser_agent.public").error("session sweep failed: %s", redact(exc))

        self._thread = threading.Thread(target=loop, name="browser-agent-sessions", daemon=True)
        self._thread.start()
        return self

    def close(self) -> None:
        self._stop.set()
        for v in self.visitors.idle_ones(now=float("inf")):
            self.visitors.end(v.id)
            self._bury(v.runs)
