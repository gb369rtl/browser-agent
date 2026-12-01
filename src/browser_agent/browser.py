"""The browser: Playwright with a fresh profile for each task, the page reader, and the actions.

- A new browser context per task: no cookies or storage leak from one task to the next.
  If the task needs a session, the session a person saved (sessions.py: encrypted at rest)
  is loaded into it; the agent never sees a password.
- Every request the browser makes is checked against the task's allowed sites at network
  level, so a click, a redirect or a pop-up cannot reach a site that `goto` would refuse.
  Three things that routing does not see are closed too: WebSockets are routed and refused
  off the list; service workers are blocked, so none can answer the page's requests out of
  the guard's sight; and the browser's only way out is the egress proxy (egress.py), which
  refuses any connection to a site off the list, a WebSocket opened inside a Worker included.
  WebRTC may not use UDP, which no proxy sees.
- A request that changes something (any method but GET, HEAD and OPTIONS) goes through only
  while the last action is one the gate allowed to change something (`may_change`, a press
  of one of the task's buttons); any other is stopped and reported, so a link whose script
  submits a form cannot send it.
- Downloads are saved to the run's folder and reported to the agent by file name.
- New tabs become the current page; dialogs are dismissed.
- It drives the Chrome installed on the machine if there is one (channel "chrome"), and
  Playwright's own Chromium otherwise (`playwright install chromium`).
- In public mode (`only=`, the demo sites' origins) every request, socket and proxy connection
  must also be to one of those origins, whatever the task's envelope says, so nothing a visitor
  types and nothing a model is talked into can reach another site or an internal address.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qsl, urlsplit

from .egress import Egress
from .gate import SAFE_METHODS, allowed_origin, allowed_socket, may_send, origin
from .sessions import Sessions
from .tasks import Task

READER = Path(__file__).with_name("reader.js").read_text(encoding="utf-8")
# WebRTC sends UDP straight to any STUN or TURN address a page names, and no proxy sees UDP. With this policy it may
# only use the proxy (TCP), where the egress allowlist applies.
NO_WEBRTC_UDP = "--force-webrtc-ip-handling-policy=disable_non_proxied_udp"
# The policy above held on one machine and not on GitHub's runner, where a page's STUN request still left over UDP.
# The agent never needs WebRTC, so pages do not get it at all; QUIC (HTTP/3, also UDP) is switched off too. A page
# can still reach WebRTC through a blank frame it makes itself, before scripts are added there, so the policy stays.
NO_QUIC = "--disable-quic"
NO_WEBRTC_SCRIPT = """(() => {
  for (const name of ["RTCPeerConnection", "webkitRTCPeerConnection", "RTCDataChannel", "RTCIceCandidate",
                      "RTCSessionDescription", "RTCRtpSender", "RTCRtpReceiver", "RTCRtpTransceiver"]) {
    try { Object.defineProperty(window, name, {value: undefined, configurable: false, writable: false}); } catch (e) {}
  }
})();"""
# What a press would send, read from the page before it happens: the form the element submits (a submit button's own form,
# or the form Enter in a field or a change in a select would submit, with its first submit button), its method and
# address, and every field as the browser would encode it (FormData with the submitter). Secrets are masked here, in the
# page, so a password or card number never leaves it: password and card fields, one-time codes, and hidden fields whose
# names say token, csrf, nonce or secret.
PREVIEW = """(ref) => {
  const el = document.querySelector(`[data-ba-ref="${ref}"]`);
  if (!el) return null;
  const isSubmit = (b) => (b.tagName === "BUTTON" && (b.type || "submit") === "submit") || (b.tagName === "INPUT" && ["submit", "image"].includes(b.type));
  let form = el.form || el.closest("form"), submitter = null;
  if (form && isSubmit(el)) submitter = el;
  else if (form) submitter = [...form.elements].find(isSubmit) || null;
  if (!form) return {form: false};
  const method = ((submitter && submitter.hasAttribute("formmethod") ? submitter.formMethod : form.method) || "get").toUpperCase();
  const action = submitter && submitter.hasAttribute("formaction") ? submitter.formAction : form.action;
  const secretName = /pass|secret|token|csrf|xsrf|nonce|otp|one.?time|pin\b|cvc|cvv|card/i;
  const fields = [];
  let data;
  try { data = new FormData(form, submitter || undefined); } catch (e) { data = new FormData(form); }
  for (const [name, value] of data.entries()) {
    const control = form.elements.namedItem(name);
    const c = control && control.length !== undefined && !control.tagName ? control[0] : control;
    const ac = ((c && c.getAttribute && c.getAttribute("autocomplete")) || "").toLowerCase();
    const type = ((c && c.type) || "").toLowerCase();
    const secret = type === "password" || ac.startsWith("cc-") || ac.includes("password") || ac === "one-time-code" ||
      (type === "hidden" && secretName.test(name)) || secretName.test(name) && type !== "text" && type !== "search";
    const text = typeof value === "string" ? value : `(a file: ${value.name})`;
    fields.push([name, secret ? `(hidden: ${text.length} characters)` : text, secret]);
  }
  return {form: true, method, action, fields, submitter: submitter ? (submitter.innerText || submitter.value || "").trim().slice(0, 120) : ""};
}"""
MAX_LINES = 300
MAX_TABLE_ROWS = 25


@dataclass
class PageView:
    text: str  # what the model is shown
    refs: dict[str, dict[str, Any]]  # reference -> what the reader saw
    hash: str
    url: str
    focused: str | None = None  # the reference of the element with keyboard focus: what `press` acts on
    raw: str = ""  # the list before redaction (redact.py), for the code that judges the page: the stops and the checker

    @property
    def real(self) -> str:
        """The page as it is, for code: the stops and the checker see what is there, whatever the model was shown."""
        return self.raw or self.text


def render(snapshot: dict[str, Any]) -> tuple[str, dict[str, dict[str, Any]]]:
    lines = [f"Page: {snapshot['title']}", f"URL: {snapshot['url']}"]
    refs: dict[str, dict[str, Any]] = {}
    rows_in_table: dict[int, int] = {}
    hidden_rows = 0
    for item in snapshot["items"]:
        refs[item["ref"]] = item
        if item["role"] == "row":
            table_depth = item["depth"]
            rows_in_table[table_depth] = rows_in_table.get(table_depth, 0) + 1
            if rows_in_table[table_depth] > MAX_TABLE_ROWS:
                hidden_rows += 1
                continue
        elif item["role"] == "table":
            rows_in_table[item["depth"] + 1] = 0
        name = item.get("name", "").replace('"', '\\"')
        line = f"[{item['ref']}] {'  ' * item['depth']}{item['role']}" + (f' "{name}"' if name or item["role"] != "text" else "")
        if item["role"] == "frame" and item.get("cross_origin"):
            line += f" from {item.get('origin') or 'an unknown site'} (another site's frame: its contents are not read)"
        if "value" in item and item["value"] is not None:
            line += f' value "{item["value"]}"'
        for flag in ("disabled", "checked", "current", "focused"):
            if item.get(flag):
                line += f" ({flag})"
        lines.append(line)
    if hidden_rows:
        lines.append(f"... {hidden_rows} more table rows not shown (use find to search them)")
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES] + [f"... {len(lines) - MAX_LINES} more lines not shown (use find)"]
    return "\n".join(lines), refs


def default_channel() -> str | None:
    """'chrome' when Google Chrome is installed, else None: Playwright's own Chromium."""
    import os
    import shutil

    candidates = [shutil.which("google-chrome"), shutil.which("google-chrome-stable"), shutil.which("chrome"),
                  os.path.expandvars(r"%ProgramFiles%\Google\Chrome\Application\chrome.exe"),
                  "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    return "chrome" if any(c and os.path.exists(c) for c in candidates) else None


def can_show_window() -> bool:
    """Whether a browser window can be opened for a person here: not in a container, and on Linux only with a display."""
    import os
    import sys

    if Path("/.dockerenv").exists() or os.environ.get("container"):
        return False
    if sys.platform.startswith("linux"):
        return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))
    return True


class Browser:
    def __init__(self, task: Task, run_dir: Path, sessions: Sessions | None = None, *, headless: bool = True, channel: str | None = "auto",
                 enforce: bool = True, screenshots: bool = True, state: dict[str, Any] | None = None, start: str | None = None,
                 shots: int = 0, downloads: list[Path] | None = None, responses: list[tuple[str, str, int]] | None = None,
                 only: list[str] | None = None, extra_args: tuple[str, ...] = (), allow_private: bool | None = None,
                 redact: Any = None):
        """state, start, shots, downloads and responses are for a run that goes on after a hand-off: the person's cookies and
        storage instead of the task's session, the page to go on from, and what the run had before it stopped.
        only: the origins anything may be loaded from at all (public mode: the demo sites), on top of the envelope.
        extra_args: more Chromium switches (public mode: --disable-dev-shm-usage, for a container's small /dev/shm).
        allow_private: for sites that come from outside (the MCP server, recipes): the egress proxy then checks the address
        every name resolves to, refusing the metadata service always and private addresses unless this is True.
        redact: a redact.Redactor: personal values outside the task are replaced in what the model is shown (the page list
        and look's text); the checker still reads the real page."""
        self.task, self.run_dir, self.sessions = task, Path(run_dir), sessions
        self.headless, self.channel, self.enforce, self.screenshots = headless, default_channel() if channel == "auto" else channel, enforce, screenshots
        self.state, self.start = state, start or task.start
        self.only = None if only is None else {o.lower().rstrip("/") for o in only}
        self.extra_args = tuple(extra_args)
        self.allow_private = allow_private
        self.redact = redact
        self.downloads: list[Path] = list(downloads or [])
        self.responses: list[tuple[str, str, int]] = list(responses or [])
        self.blocked: list[str] = []
        self.may_change = False  # set by the agent before each action, from the gate's decision
        self.approved: dict[str, Any] | None = None  # a person approved exactly this request (preview()); one request, then cleared
        self.sent: list[dict[str, Any]] = []  # the changes that went out under an approval, as the browser sent them
        self.changes: list[tuple[str, str]] = []  # (method, url) of changes stopped since the last take_changes()
        self.pending_downloads: list[Any] = []
        self.last_screenshot: str | None = None
        self.shots = shots
        self.view: PageView | None = None
        self._watched: list[Any] = []

    # ---- life cycle -------------------------------------------------------------
    def __enter__(self) -> Browser:
        from playwright.sync_api import sync_playwright

        self.run_dir.mkdir(parents=True, exist_ok=True)
        self._pw = sync_playwright().start()
        launch: dict[str, Any] = {"channel": self.channel, "headless": self.headless, "args": [NO_WEBRTC_UDP, NO_QUIC, *self.extra_args]}
        origins = [o for o in self.task.envelope.origins if self._public_ok(o)] if self.enforce else sorted(self.only or [])
        self.egress = Egress(origins, self.allow_private).start() if self.enforce or self.only is not None else None
        if self.egress:  # "<-loopback>": send 127.0.0.1 and localhost through the proxy too (Chromium bypasses them by default)
            launch["proxy"] = {"server": self.egress.server, "bypass": "<-loopback>"}
        self._browser = self._pw.chromium.launch(**launch)
        state = self.state
        if state is None and self.task.session and self.sessions is not None:
            state = self.sessions.get(self.task.session)
        self.context = self._browser.new_context(accept_downloads=True, storage_state=state, viewport={"width": 1280, "height": 800},
                                                 service_workers="block")
        self.context.add_init_script(NO_WEBRTC_SCRIPT)
        self.context.route("**/*", self._guard)
        self.context.route_web_socket(lambda url: True, self._guard_socket)
        self.context.on("page", self._adopt)
        self.page = self.context.new_page()
        self._watch(self.page)
        try:
            self.page.goto(self.start, wait_until="load", timeout=15_000)
        except Exception as exc:  # the first page failed to load: the agent sees an error page
            self.start_error = str(exc)
        return self

    def __exit__(self, *exc: Any) -> None:
        try:
            self.context.close()
            self._browser.close()
        finally:
            self._pw.stop()
            if self.egress:
                self.egress.stop()

    def _public_ok(self, url: str) -> bool:
        """In public mode, whether a URL is on one of the demo sites (a blob: URL counts as the site that made it)."""
        return self.only is None or url == "about:blank" or origin(url) in self.only

    def _guard(self, route: Any) -> None:
        request = route.request
        url, method = request.url, request.method
        if not self._public_ok(url) or (self.enforce and not allowed_origin(url, self.task.envelope)):
            self.blocked.append(origin(url))
            route.abort("blockedbyclient")
        elif self.enforce and method not in SAFE_METHODS and not self.may_change and not may_send(method, url, self.task.envelope):
            self.changes.append((method, url))
            route.abort("blockedbyclient")
        elif self.enforce and method not in SAFE_METHODS and self.may_change and self.approved is not None \
                and not may_send(method, url, self.task.envelope):
            if self._as_approved(method, url, request):
                self.approved = None  # one approved request; anything after it needs a press and an approval of its own
                route.continue_()
            else:
                self.changes.append((method, url))
                route.abort("blockedbyclient")
        else:
            route.continue_()

    def _as_approved(self, method: str, url: str, request: Any) -> bool:
        """Whether a change request is the one the person approved: the same site, method and path, and, for a form the
        browser encoded, the same fields with the same values (masked ones by name only)."""
        a = self.approved or {}
        p = urlsplit(url)
        same = origin(url) == a.get("site") and (a.get("method") in (None, method)) and (a.get("path") in (None, p.path or "/"))
        sent: dict[str, Any] = {"method": method, "url": url}
        if same and a.get("fields") is not None and "application/x-www-form-urlencoded" in (request.headers.get("content-type") or ""):
            got = parse_qsl(request.post_data or "", keep_blank_values=True)
            want = [(n, v, masked) for n, v, masked in a["fields"]]
            same = [n for n, _ in got] == [n for n, _, _ in want] and all(m or g == v for (_, g), (_, v, m) in zip(got, want))
            sent["fields"] = [[n, "(hidden)" if m else g] for (n, g), (_, _, m) in zip(got, want)] if same else None
        if same:
            self.sent.append(sent)
        return same

    def preview(self, ref: str | None, view: PageView) -> dict[str, Any]:
        """The exact request a press on `ref` would send, read before it happens: site, method, path and fields, secrets
        masked. When no form sends it (a script does), the fields cannot be known in advance, and the preview says so."""
        site = origin(self.page.url)
        info = None
        if ref and ref in view.refs:
            try:
                scope = self.page
                for frame_id in view.refs[ref].get("frame") or []:
                    scope = scope.frame_locator(f'[data-ba-frame="{frame_id}"]')
                info = (scope.locator(f'[data-ba-ref="{ref}"]').evaluate(f"(el) => ({PREVIEW})(el.dataset.baRef)")
                        if view.refs[ref].get("frame") else self.page.evaluate(PREVIEW, ref))
            except Exception:
                info = None
        if not info or not info.get("form"):
            name = view.refs.get(ref or "", {}).get("name", "")
            return {"site": site, "method": None, "path": None, "url": None, "fields": None, "button": name,
                    "note": "the page's own script makes this request, so its fields are not known before it is sent; one request "
                            "to this site may go, and what went is recorded"}
        target = urlsplit(info["action"])
        return {"site": origin(info["action"]), "method": info["method"], "path": target.path or "/", "url": info["action"],
                "fields": info["fields"], "button": info.get("submitter", "")}

    def take_changes(self) -> list[tuple[str, str]]:
        """Requests that would have changed something, stopped since the last call because no allowed press sent them."""
        out, self.changes = self.changes, []
        return out

    def _guard_socket(self, ws: Any) -> None:
        """A WebSocket: the request routing above never sees one. Refused before it connects when it is off the list."""
        page_url = re.sub(r"^ws", "http", ws.url, flags=re.IGNORECASE)
        if not self._public_ok(page_url) or (self.enforce and not allowed_socket(ws.url, self.task.envelope)):
            self.blocked.append(origin(ws.url))
            ws.close(code=1008, reason="not on this task's allowed list")
        else:
            ws.connect_to_server()

    def _watch(self, page: Any) -> None:
        if any(page is p for p in self._watched):  # the first page arrives both as a context event and from new_page()
            return
        self._watched.append(page)
        page.on("download", lambda d: self.pending_downloads.append(d))
        page.on("response", lambda r: self.responses.append((r.request.method, r.url, r.status)))
        page.on("dialog", lambda d: d.dismiss())

    def _adopt(self, page: Any) -> None:
        if page is not getattr(self, "page", None):
            self._watch(page)
            self.page = page  # a new tab opened by the site becomes the page the agent works on

    def take_blocked(self) -> list[str]:
        """Sites refused since the last call, by the request guard, the socket guard and the egress proxy."""
        out, self.blocked = self.blocked, []
        if self.egress:
            out += self.egress.take_refused()
        return sorted(set(out))

    @property
    def url(self) -> str:
        return self.page.url

    # ---- reading ----------------------------------------------------------------
    def read(self) -> PageView:
        try:
            self.page.wait_for_load_state("load", timeout=10_000)
        except Exception:
            pass
        snap = self.page.evaluate(READER, 300)
        text, refs = render(snap)
        raw = text
        if self.redact is not None:
            text = self.redact(text)
        if self.screenshots:
            self.shots += 1
            name = f"step-{self.shots:02d}.png"
            try:
                self.page.screenshot(path=str(self.run_dir / name), timeout=5_000)
                self.last_screenshot = f"{self.run_dir.name}/{name}"
            except Exception:
                self.last_screenshot = None
        self.view = PageView(text, refs, hashlib.sha256(text.encode()).hexdigest()[:16], self.page.url, snap.get("focused"),
                             raw if raw != text else "")
        return self.view

    def page_text(self) -> str:
        """The page's rendered text, with the text of its frames from the same site (what the reader reads too)."""
        try:
            return self.page.evaluate("""() => {
              const text = (d) => [d.body ? d.body.innerText : "", ...[...d.querySelectorAll("iframe, frame")].map((f) => {
                try { return f.contentDocument ? text(f.contentDocument) : ""; } catch (_) { return ""; } })].join("\\n");
              return text(document);
            }""")
        except Exception:
            return ""

    def locate(self, ref: str, view: PageView) -> Any:
        """The element behind a reference, inside the frames the reader found it in."""
        scope: Any = self.page
        for frame_id in view.refs.get(ref, {}).get("frame") or []:
            scope = scope.frame_locator(f'[data-ba-frame="{frame_id}"]')
        return scope.locator(f'[data-ba-ref="{ref}"]')

    # ---- acting -------------------------------------------------------------------
    def act(self, action: str, args: dict[str, Any], view: PageView) -> str:
        page = self.page
        loc = lambda: self.locate(str(args.get("ref", "")), view)  # noqa: E731
        try:
            if action in ("click", "type", "select") and str(args.get("ref", "")) not in view.refs:
                return f"Error: there is no element [{args.get('ref')}] on this page; read the list again"
            if action == "click":
                loc().click(timeout=5_000)
                page.wait_for_timeout(400)
                if not self.pending_downloads:
                    # On a slow machine a download can start after 400 ms; reporting none made the agent click again
                    # and download the file twice (seen on GitHub's runner). Wait for the network to settle first.
                    try:
                        page.wait_for_load_state("networkidle", timeout=3_000)
                    except Exception:
                        pass
                saved = self._save_downloads()
                return "Clicked." + (f"\nDownloaded: {', '.join(saved)}" if saved else "")
            if action == "type":
                loc().fill(str(args.get("text", "")), timeout=5_000)
                return "Typed."
            if action == "select":
                value = str(args.get("value", ""))
                try:
                    loc().select_option(label=value, timeout=5_000)
                except Exception:
                    loc().select_option(value=value, timeout=5_000)
                page.wait_for_timeout(300)
                return f"Selected {value}."
            if action == "press":
                page.keyboard.press(str(args.get("key", "Enter")))
                page.wait_for_timeout(300)
                return "Pressed."
            if action == "scroll":
                page.mouse.wheel(0, 600 if args.get("direction", "down") == "down" else -600)
                return "Scrolled."
            if action == "goto":
                page.goto(str(args["url"]), wait_until="load", timeout=15_000)
                return "Opened."
            if action == "wait_for":
                page.get_by_text(str(args.get("text", ""))).first.wait_for(timeout=10_000)
                return "It appeared."
            if action == "look":
                self.shots += 1
                name = f"look-{self.shots:02d}.png"
                page.screenshot(path=str(self.run_dir / name), full_page=True)
                visible = re.sub(r"\s+", " ", self.page_text())
                visible = (self.redact(visible) if self.redact is not None else visible)[:3000]
                return (f"Screenshot saved as {name} for the person reviewing the run. This model is given text only; "
                        f"the page's rendered text is: {visible}")
            if action == "back":
                page.go_back(wait_until="load", timeout=15_000)
                return "Went back."
            if action == "find":
                needle = str(args.get("text", "")).lower()
                hits = [line for line in view.text.splitlines() if needle and needle in line.lower()]
                return "Found:\n" + "\n".join(hits[:40]) if hits else f"Nothing on this page matches {args.get('text')!r}."
            return f"Error: unknown action {action}"
        except Exception as exc:
            return f"Error: {action} failed: {str(exc).splitlines()[0][:200]}"

    def _save_downloads(self) -> list[str]:
        saved = []
        while self.pending_downloads:
            d = self.pending_downloads.pop(0)
            target = self.run_dir / "downloads" / Path(d.suggested_filename).name
            target.parent.mkdir(parents=True, exist_ok=True)
            d.save_as(str(target))
            self.downloads.append(target)
            saved.append(target.name)
        return saved


def demo_sessions(sites: dict[str, str]) -> dict[str, dict[str, Any]]:
    """The sessions a person would save by signing in once, for the demo sites: their test cookies. Held in memory only."""
    from .sites import account, portal

    out = {}
    for name, cookie, value in (("portal", portal.SESSION, portal.GOOD_SESSION), ("account", account.SESSION, account.GOOD_SESSION)):
        host = re.sub(r"^https?://", "", sites[name]).split(":")[0]
        out[name] = {"cookies": [{"name": cookie, "value": value, "domain": host, "path": "/", "expires": -1, "httpOnly": True,
                                  "secure": False, "sameSite": "Lax"}], "origins": []}
    return out


def remove_plaintext_demo_sessions(directory: Path) -> list[Path]:
    """Earlier versions wrote the demo's sessions as plaintext files (portal.json, account.json). Remove those, and only those."""
    from .sites import account, portal

    gone = []
    for name, value in (("portal", portal.GOOD_SESSION), ("account", account.GOOD_SESSION)):
        f = directory / f"{name}.json"
        try:
            if f.is_file() and value in f.read_text(encoding="utf-8"):
                f.unlink()
                gone.append(f)
        except OSError:
            pass
    return gone
