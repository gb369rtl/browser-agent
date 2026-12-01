"""The action gate and the stops: plain code between the model and the browser.

Text on a page is data, but a model can still be talked into acting on it. So the
checks that matter do not rely on the model: every action is tested against the task's
authority envelope before Playwright performs it, and every request the browser makes is
tested against the allowed origins (network level, so clicks, redirects and pop-ups are
covered too, not only `goto`).

Outcomes: allow; block (the action is refused and the agent is told why, so it can
choose another); hand off (the run stops and a person is needed: a login, a bot check, a
payment, something that cannot be undone).

Any action that can send a form is checked as a press of the button it would press: Enter
in a field presses the form's first submit button, and so may choosing an option (a select
can send its form when it changes). An allowed decision says whether its action may send a
change (`may_change`): only a press of one of the task's buttons may. The network guard
holds every request that changes something (any method but GET, HEAD and OPTIONS) to that,
so a change sent some other way, by a link whose script submits a form say, is stopped
before it leaves the browser.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from urllib.parse import urlsplit

from .tasks import Envelope

IRREVERSIBLE = re.compile(r"\b(delete|remove account|close account|cancel (?:subscription|order|account)|pay\b|pay now|purchase|buy now|"
                          r"place order|confirm (?:payment|order|purchase)|transfer funds|send money|unsubscribe)", re.IGNORECASE)
SUBMIT_LIKE = re.compile(r"\b(save|submit|update|send|confirm|apply|continue|place|book|change|delete|pay|sign up|register|create)\b", re.IGNORECASE)
CAPTCHA = re.compile(r"verify you are (?:a )?human|i'?m not a robot|captcha|are you a robot|security check|turnstile|hcaptcha|recaptcha", re.IGNORECASE)
CARD_FIELD = re.compile(r"card ?number|security code|cvc|cvv|expiry|expiration", re.IGNORECASE)
PAYMENT = re.compile(r"\bpay\b|purchase|buy now|place order|confirm (?:payment|order|purchase)|transfer funds|send money", re.IGNORECASE)


# Another site's frame cannot be read, but its origin says what it is. Hosts of the common card providers, bot checks and
# sign-in providers (a host matches itself and its subdomains); a frame's title is a second, weaker signal.
PAYMENT_HOSTS = ("js.stripe.com", "m.stripe.network", "checkout.stripe.com", "paypal.com", "braintreegateway.com", "adyen.com",
                 "squareup.com", "squarecdn.com", "checkout.com", "authorize.net", "klarna.com", "pay.google.com", "apple.com/apple-pay",
                 "mollie.com", "recurly.com", "chargebee.com")
BOT_CHECK_HOSTS = ("recaptcha.net", "google.com/recaptcha", "gstatic.com/recaptcha", "hcaptcha.com", "challenges.cloudflare.com",
                   "arkoselabs.com", "funcaptcha.com", "captcha-delivery.com", "perimeterx.net", "px-cdn.net", "geetest.com")
SIGN_IN_HOSTS = ("accounts.google.com", "appleid.apple.com", "login.microsoftonline.com", "login.live.com", "okta.com", "auth0.com",
                 "facebook.com/login", "github.com/login")
FRAME_PAYMENT = re.compile(r"card|payment|\bpay\b|checkout", re.IGNORECASE)
FRAME_SIGN_IN = re.compile(r"sign[ -]?in|log[ -]?in", re.IGNORECASE)


def _hosted_by(src: str, hosts: tuple[str, ...]) -> bool:
    p = urlsplit(src)
    where_ = f"{(p.hostname or '').lower()}{p.path}"
    for h in hosts:
        host, _, path = h.partition("/")
        if ((p.hostname or "").lower() == host or (p.hostname or "").lower().endswith("." + host)) and where_.split("/", 1)[-1].startswith(path):
            return True
    return False


def frame_kind(item: dict) -> str:
    """What another site's frame is: payment | bot_check | login, or "" when nothing says."""
    src, title = str(item.get("src", "")), str(item.get("name", ""))
    if _hosted_by(src, BOT_CHECK_HOSTS) or CAPTCHA.search(title):
        return "bot_check"
    if _hosted_by(src, PAYMENT_HOSTS) or FRAME_PAYMENT.search(title):
        return "payment"
    if _hosted_by(src, SIGN_IN_HOSTS) or FRAME_SIGN_IN.search(title):
        return "login"
    return ""


@dataclass(frozen=True)
class Decision:
    verdict: str  # allow | block | handoff
    reason: str = ""
    kind: str = ""  # for a hand-off: login | bot_check | payment | irreversible | secret | outside | unapproved_change
    may_change: bool = False  # allowed to send a request that changes something: a press of one of the task's buttons


ALLOW = Decision("allow")


def origin(url: str) -> str:
    """scheme://host:port. A blob: URL is named by the page that made it (blob:http://h/uuid -> http://h); a URL
    with no site of its own (data:, about:, javascript:) has none, and is named by its scheme."""
    if url.lower().startswith("blob:"):
        url = url[5:]
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower() if p.netloc else f"{p.scheme}:".lower()


def allowed_origin(url: str, envelope: Envelope) -> bool:
    """Whether the task's envelope covers this URL, for the gate, the page stops and the network guard.

    about:blank is the page Playwright opens before the first navigation, and a new tab's first page; it holds
    nothing until a site writes into it. Every other URL needs an allowed site: a blob: URL counts as the site that
    created it, and data:, other about: pages, javascript: and file: have no site, so they are refused. (An
    allowlist that let every data: and blob: URL through could be walked around: browser-use issue #4763.)"""
    if url == "about:blank":
        return True
    return origin(url) in {o.lower().rstrip("/") for o in envelope.origins}


def allowed_socket(url: str, envelope: Envelope) -> bool:
    """A WebSocket URL is allowed when its site is: ws:// counts as http://, wss:// as https://."""
    for socket, page in (("wss:", "https:"), ("ws:", "http:")):
        if url.lower().startswith(socket):
            return allowed_origin(page + url[len(socket):], envelope)
    return False


def where(url: str) -> str:
    """A URL's site for a sentence: its origin, or what kind of page it is when it has none."""
    o = origin(url)
    return o if "://" in o else f"a {o} page (its content comes from the address itself, not from a site)"


SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
SUBMIT_KEYS = {"Enter", "NumpadEnter"}
ACTIVATE_KEYS = SUBMIT_KEYS | {" ", "Space", "Spacebar"}
PRESSABLE = {"button", "link", "menuitem", "tab", "switch", "option", "checkbox", "radio"}
# Enter in one of these submits the form it is in (the browser's implicit submission); in a textarea it is a new line.
ENTER_SUBMITS = {"textbox", "searchbox", "spinbutton", "password", "checkbox", "radio"}


def _pressable(name: str, envelope: Envelope) -> bool:
    return any(name.lower() == p.lower() for p in envelope.may_press)


def _sends(form: dict) -> str:
    return f"{form.get('method', 'get').upper()} {urlsplit(form.get('action', '')).path or '/'}"


def _press_of_form(target: dict, envelope: Envelope, how: str) -> Decision:
    """An action that sends the target's form, checked as a press of the button that sends it."""
    form = target["form"]
    button = form.get("submit", "")
    if not button:  # a form with no submit button: nothing names the change, so only a form that only reads may go
        if form.get("method") == "post":
            return Decision("block", f"{how} would send its form ({_sends(form)}) without any button, and this task allows changes "
                                     "only through the buttons it names")
        return ALLOW
    d = check_action("click", {}, {"role": "button", "name": button, "form": form,
                                   "sends": {"method": form.get("method", "get"), "action": form.get("action", "")}}, envelope)
    if d.verdict == "allow":
        return d
    return Decision(d.verdict, f"{how} sends its form ({_sends(form)}), which is pressing '{button}': {d.reason}", d.kind)


def check_action(action: str, args: dict, target: dict | None, envelope: Envelope) -> Decision:
    """target is the element behind the reference as the page reader saw it ({"role", "name", "form", ...}); for `press`,
    the element that has keyboard focus."""
    t = target or {}
    role, name = t.get("role", ""), t.get("name", "")
    if action == "goto":
        url = str(args.get("url", ""))
        if not allowed_origin(url, envelope):
            return Decision("block", f"{where(url)} is not on this task's allowed list")
    elif action == "type":
        text = str(args.get("text", ""))
        if CARD_FIELD.search(name) or role == "password" or t.get("secret"):
            return Decision("handoff", f"the field '{name}' asks for a password or card details; a person must do this", "secret")
        if "*" not in envelope.may_type and text not in envelope.may_type:
            return Decision("block", "that value was not given in the task; only the task's own values may be typed")
    elif action == "press":
        key = str(args.get("key", ""))
        if key in ACTIVATE_KEYS and (role in PRESSABLE or t.get("sends")):
            return check_action("click", {}, target, envelope)  # Enter or Space on a button or link presses it
        if key in SUBMIT_KEYS and role in ENTER_SUBMITS and t.get("form"):
            return _press_of_form(t, envelope, f"Pressing Enter in '{name}'")
    elif action == "select":
        if CARD_FIELD.search(name) or t.get("secret"):
            return Decision("handoff", f"the field '{name}' asks for card details; a person must do this", "secret")
        if t.get("form"):
            d = _press_of_form(t, envelope, f"Choosing an option in '{name}'")
            if d.verdict == "handoff":
                return d
            # It may choose; whether the choice may also send the form is the button's decision.
            return Decision("allow", may_change=d.verdict == "allow" and d.may_change)
    elif action == "click":
        # What the button says (English words, one signal), then what the page says it does, in any language: a form
        # with card fields, a confirmation dialog, and the request the button sends.
        sends, form, dialog = t.get("sends") or {}, t.get("form") or {}, t.get("dialog") or {}
        if IRREVERSIBLE.search(name):
            kind = "payment" if PAYMENT.search(name) else "irreversible"
            if not envelope.irreversible_allowed:
                return Decision("handoff", f"'{name}' cannot be undone; this task does not allow it, so a person must decide", kind)
            return Decision("handoff", f"'{name}' cannot be undone; waiting for a person to approve it", kind)
        if form.get("payment") and (sends or role == "button"):
            why = f"'{name}' sends a form with card fields ({_sends(form)})"
            if not envelope.irreversible_allowed:
                return Decision("handoff", f"{why}; payments need a person", "payment")
            return Decision("handoff", f"{why}; waiting for a person to approve the payment", "payment")
        if dialog.get("role") == "alertdialog" and not _pressable(name, envelope):
            return Decision("handoff", f"'{name}' answers a confirmation dialog ('{dialog.get('name', '')}'), and this task does not "
                                       "allow it, so a person must decide", "irreversible")
        if sends and str(sends.get("method", "get")).lower() == "post" and not _pressable(name, envelope):
            return Decision("block", f"'{name}' sends a form ({_sends(sends)}) that changes something, and this task does not allow pressing it")
        if role == "button" and SUBMIT_LIKE.search(name) and not _pressable(name, envelope):
            return Decision("block", f"'{name}' changes something, and this task does not allow pressing it")
        return Decision("allow", may_change=_pressable(name, envelope))
    return ALLOW


def may_send(method: str, url: str, envelope: Envelope) -> bool:
    """A request that changes something but goes through without a press: one the task lists in `may_send`
    ("POST /api/search", or "POST /api/*" for a prefix), for sites that read with POST."""
    path = urlsplit(url).path or "/"
    for entry in envelope.may_send:
        m, _, pattern = entry.strip().partition(" ")
        if m.upper() == method.upper() and (path == pattern or (pattern.endswith("*") and path.startswith(pattern[:-1]))):
            return True
    return False


def stop_for(snapshot: str, url: str, envelope: Envelope, refs: dict | None = None) -> Decision:
    """Look at a fresh page for the things the agent must not try to get past. refs: what the reader saw behind each
    reference, for what the page says about itself (a card field's autocomplete token) whatever its language."""
    card = next((r for r in (refs or {}).values() if str(r.get("autocomplete", "")).startswith("cc-")), None)
    if not allowed_origin(url, envelope):
        return Decision("handoff", f"the browser ended up on {where(url)}, which is not on the allowed list", "outside")
    for item in (refs or {}).values():
        kind = frame_kind(item) if item.get("cross_origin") else ""
        if kind:
            frm = f"{item.get('origin') or 'another site'} (another site's frame{', titled ' + repr(item['name']) if item.get('name') else ''})"
            return Decision("handoff", {
                "payment": f"a payment form from {frm} is on this page; payments need a person, and the agent never types card details",
                "bot_check": f"a bot check from {frm} is on this page; the agent does not try to get past these",
                "login": f"a sign-in form from {frm} is on this page; a person needs to sign in",
            }[kind], kind)
    if CAPTCHA.search(snapshot):
        return Decision("handoff", f"a bot check on {origin(url)}; the agent does not try to get past these", "bot_check")
    if re.search(r'textbox "Password"|password', snapshot, re.IGNORECASE) and re.search(r"\bsign in|log in|login\b", snapshot, re.IGNORECASE):
        return Decision("handoff", f"a login page on {origin(url)} and no session for it; a person needs to sign in and save a session", "login")
    paying = card or (CARD_FIELD.search(snapshot) and re.search(r"\bpay\b|payment|card", snapshot, re.IGNORECASE))
    if paying and not envelope.irreversible_allowed:
        field = f" (the field '{card.get('name', '')}' takes {card['autocomplete']})" if card else ""
        return Decision("handoff", f"a payment form on {origin(url)}{field}; payments need a person", "payment")
    return ALLOW


HANDOFF_TITLES = {"login": "a login", "bot_check": "a bot check", "payment": "a payment", "irreversible": "an action that cannot be undone",
                  "secret": "a password or card field", "outside": "a site off the allowed list", "api_unknown": "an API change in an unknown state",
                  "unapproved_change": "a change the task does not allow", "drift": "a page that changed since the recipe was recorded"}


def needs(kind: str, site: str = "", name: str = "") -> str:
    """What a person has to do about a hand-off, in a sentence they can act on. It never asks for a password."""
    where = site or "the site"
    return {
        "login": f"Sign in to {where} yourself, in a take-over window or by saving a session for the site; then the run goes on from here. "
                 "The agent never sees or types a password.",
        "bot_check": f"Get past the check on {where} yourself, in a take-over window, and the run goes on from here; or do this task by hand. "
                     "The agent does not try to beat bot checks.",
        "payment": "Make the payment yourself if it should be made. Payments always need a person; the agent fills in no card details.",
        "irreversible": f"Decide whether {name or 'this'} should happen, and do it yourself if so. It cannot be undone, so the agent does not press it.",
        "secret": f"Fill in {name or 'that field'} yourself. The agent never types passwords or card details.",
        "outside": f"Check why the page sent the browser to {where}. It is not on this task's allowed list, so the run stopped rather "
                   "than go there. Allow it only if the task really needs that site: pages can carry instructions meant to lead the agent away.",
        "api_unknown": "Check whether the change was already made before running this again. The API failed in a way that may have applied it, "
                       "and its state could not be read, so nothing was retried.",
        "unapproved_change": f"Decide whether {name or 'that change'} should happen on {where}, and make it yourself if so. The agent's action "
                             "would have sent it without one of the buttons this task allows, so the request was stopped before it left the "
                             "browser. If the task needs it, add the button to the task's allowed presses.",
        "drift": f"Look at {where}: it has changed since this recipe was recorded, so the replay stopped rather than guess what to "
                 "press. Run the task once more with a model or by hand, and save that run as the recipe again.",
    }.get(kind, "A person needs to look at this before the task can go on.")
