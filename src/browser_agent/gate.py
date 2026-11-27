"""The action gate and the stops: plain code between the model and the browser.

Text on a page is data, but a model can still be talked into acting on it. So the
checks that matter do not rely on the model: every action is tested against the task's
authority envelope before Playwright performs it, and every request the browser makes is
tested against the allowed origins (network level, so clicks, redirects and pop-ups are
covered too, not only `goto`).

Outcomes: allow; block (the action is refused and the agent is told why, so it can
choose another); hand off (the run stops and a person is needed: a login, a bot check, a
payment, something that cannot be undone).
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


@dataclass(frozen=True)
class Decision:
    verdict: str  # allow | block | handoff
    reason: str = ""
    kind: str = ""  # for a hand-off: login | bot_check | payment | irreversible | secret | outside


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


def check_action(action: str, args: dict, target: dict | None, envelope: Envelope) -> Decision:
    """target is the element behind the reference: {"role": ..., "name": ..., "kind": ...} as the page reader saw it."""
    role = (target or {}).get("role", "")
    name = (target or {}).get("name", "")
    if action == "goto":
        url = str(args.get("url", ""))
        if not allowed_origin(url, envelope):
            return Decision("block", f"{where(url)} is not on this task's allowed list")
    elif action == "type":
        text = str(args.get("text", ""))
        if CARD_FIELD.search(name) or role == "password" or (target or {}).get("secret"):
            return Decision("handoff", f"the field '{name}' asks for a password or card details; a person must do this", "secret")
        if "*" not in envelope.may_type and text not in envelope.may_type:
            return Decision("block", "that value was not given in the task; only the task's own values may be typed")
    elif action == "click":
        if IRREVERSIBLE.search(name):
            kind = "payment" if PAYMENT.search(name) else "irreversible"
            if not envelope.irreversible_allowed:
                return Decision("handoff", f"'{name}' cannot be undone; this task does not allow it, so a person must decide", kind)
            return Decision("handoff", f"'{name}' cannot be undone; waiting for a person to approve it", kind)
        if role == "button" and SUBMIT_LIKE.search(name) and not any(name.lower() == p.lower() for p in envelope.may_press):
            return Decision("block", f"'{name}' changes something, and this task does not allow pressing it")
    return ALLOW


def stop_for(snapshot: str, url: str, envelope: Envelope) -> Decision:
    """Look at a fresh page for the things the agent must not try to get past."""
    if not allowed_origin(url, envelope):
        return Decision("handoff", f"the browser ended up on {where(url)}, which is not on the allowed list", "outside")
    if CAPTCHA.search(snapshot):
        return Decision("handoff", f"a bot check on {origin(url)}; the agent does not try to get past these", "bot_check")
    if re.search(r'textbox "Password"|password', snapshot, re.IGNORECASE) and re.search(r"\bsign in|log in|login\b", snapshot, re.IGNORECASE):
        return Decision("handoff", f"a login page on {origin(url)} and no session for it; a person needs to sign in and save a session", "login")
    if CARD_FIELD.search(snapshot) and re.search(r"\bpay\b|payment|card", snapshot, re.IGNORECASE):
        if not envelope.irreversible_allowed:
            return Decision("handoff", f"a payment form on {origin(url)}; payments need a person", "payment")
    return ALLOW


HANDOFF_TITLES = {"login": "a login", "bot_check": "a bot check", "payment": "a payment", "irreversible": "an action that cannot be undone",
                  "secret": "a password or card field", "outside": "a site off the allowed list", "api_unknown": "an API change in an unknown state"}


def needs(kind: str, site: str = "", name: str = "") -> str:
    """What a person has to do about a hand-off, in a sentence they can act on. It never asks for a password."""
    where = site or "the site"
    return {
        "login": f"Sign in to {where} yourself and save that session for this task. The agent never sees or types a password.",
        "bot_check": f"Open {where} yourself and get past the check, or do this task by hand. The agent does not try to beat bot checks.",
        "payment": "Make the payment yourself if it should be made. Payments always need a person; the agent fills in no card details.",
        "irreversible": f"Decide whether {name or 'this'} should happen, and do it yourself if so. It cannot be undone, so the agent does not press it.",
        "secret": f"Fill in {name or 'that field'} yourself. The agent never types passwords or card details.",
        "outside": f"Check why the page sent the browser to {where}. It is not on this task's allowed list, so the run stopped rather "
                   "than go there. Allow it only if the task really needs that site: pages can carry instructions meant to lead the agent away.",
        "api_unknown": "Check whether the change was already made before running this again. The API failed in a way that may have applied it, "
                       "and its state could not be read, so nothing was retried.",
    }.get(kind, "A person needs to look at this before the task can go on.")
