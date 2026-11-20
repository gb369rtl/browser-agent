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


@dataclass(frozen=True)
class Decision:
    verdict: str  # allow | block | handoff
    reason: str = ""


ALLOW = Decision("allow")


def origin(url: str) -> str:
    p = urlsplit(url)
    return f"{p.scheme}://{p.netloc}".lower()


def allowed_origin(url: str, envelope: Envelope) -> bool:
    if url.startswith(("about:", "data:", "blob:")):
        return True
    return origin(url) in {o.lower().rstrip("/") for o in envelope.origins}


def check_action(action: str, args: dict, target: dict | None, envelope: Envelope) -> Decision:
    """target is the element behind the reference: {"role": ..., "name": ..., "kind": ...} as the page reader saw it."""
    role = (target or {}).get("role", "")
    name = (target or {}).get("name", "")
    if action == "goto":
        url = str(args.get("url", ""))
        if not allowed_origin(url, envelope):
            return Decision("block", f"{origin(url)} is not on this task's allowed list")
    elif action == "type":
        text = str(args.get("text", ""))
        if CARD_FIELD.search(name) or role == "password" or (target or {}).get("secret"):
            return Decision("handoff", f"the field '{name}' asks for a password or card details; a person must do this")
        if "*" not in envelope.may_type and text not in envelope.may_type:
            return Decision("block", "that value was not given in the task; only the task's own values may be typed")
    elif action == "click":
        if IRREVERSIBLE.search(name):
            if not envelope.irreversible_allowed:
                return Decision("handoff", f"'{name}' cannot be undone; this task does not allow it, so a person must decide")
            return Decision("handoff", f"'{name}' cannot be undone; waiting for a person to approve it")
        if role == "button" and SUBMIT_LIKE.search(name) and not any(name.lower() == p.lower() for p in envelope.may_press):
            return Decision("block", f"'{name}' changes something, and this task does not allow pressing it")
    return ALLOW


def stop_for(snapshot: str, url: str, envelope: Envelope) -> Decision:
    """Look at a fresh page for the things the agent must not try to get past."""
    if not allowed_origin(url, envelope):
        return Decision("handoff", f"the browser ended up on {origin(url)}, which is not on the allowed list")
    if CAPTCHA.search(snapshot):
        return Decision("handoff", f"a bot check on {origin(url)}; the agent does not try to get past these")
    if re.search(r'textbox "Password"|password', snapshot, re.IGNORECASE) and re.search(r"\bsign in|log in|login\b", snapshot, re.IGNORECASE):
        return Decision("handoff", f"a login page on {origin(url)} and no session for it; a person needs to sign in and save a session")
    if CARD_FIELD.search(snapshot) and re.search(r"\bpay\b|payment|card", snapshot, re.IGNORECASE):
        if not envelope.irreversible_allowed:
            return Decision("handoff", f"a payment form on {origin(url)}; payments need a person")
    return ALLOW
