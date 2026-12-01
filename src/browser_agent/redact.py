"""Redaction: personal values on a page are replaced by placeholders before any model sees the page.

A page often shows more than the task needs: the account holder's email and phone number, a card number, an IBAN, a
national ID. Whatever model is in use (a provider's, or the MCP client's) would otherwise receive them with every page.
With redaction on, the page list and `look`'s text are passed through `Redactor` first:

- emails, phone numbers, payment card numbers (with a valid Luhn check digit), IBANs (with a valid mod-97 check) and
  US social security numbers become `[email 1]`, `[card number 1]` ..., numbered per value, so the model can still tell
  two of them apart and refer to one consistently;
- values the task itself names are kept: what it may type, its inputs, and anything written in its goal, because the
  task needs them.

What is redacted is what the model sees, and so what the step log and the signed record keep as "the page the model was
shown". The checker reads the real page, so evidence is still tested against what is there. An answer that is itself one
of these values cannot be given while redaction is on; that is the price of not showing it.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

EMAIL = re.compile(r"(?<![\w.%+-])[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24}(?![\w-])")
CARD = re.compile(r"(?<![\w-])\d(?:[ -]?\d){12,18}(?![\w-])")
IBAN = re.compile(r"(?<![A-Za-z0-9])[A-Z]{2}\d{2}(?: ?[A-Z0-9]){11,30}(?![A-Za-z0-9])")
SSN = re.compile(r"(?<![\w-])\d{3}-\d{2}-\d{4}(?![\w-])")
PHONE = re.compile(r"(?<![\w+])\+?\d[\d ().-]{6,}\d(?![\w])")
KINDS = (("email", EMAIL), ("IBAN", IBAN), ("card number", CARD), ("ID number", SSN), ("phone number", PHONE))


def luhn(digits: str) -> bool:
    total = 0
    for i, ch in enumerate(reversed(digits)):
        d = int(ch)
        if i % 2 == 1:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def iban_ok(value: str) -> bool:
    v = value.replace(" ", "")
    if not 15 <= len(v) <= 34:
        return False
    moved = v[4:] + v[:4]
    return int("".join(str(int(c, 36)) for c in moved)) % 97 == 1


def _valid(kind: str, value: str) -> bool:
    digits = re.sub(r"\D", "", value)
    if kind == "card number":
        return 13 <= len(digits) <= 19 and luhn(digits)
    if kind == "IBAN":
        return iban_ok(value)
    if kind == "phone number":
        # A number shaped like a phone number: international (+44 ...), a trunk prefix (020 ...), brackets, or the North
        # American 555-123-4567. Amounts (780.00), years and dates next to other numbers are not.
        v = value.strip()
        shaped = v[0] in "+(0" or re.fullmatch(r"\d{3}[-. ]\d{3}[-. ]\d{4}", v) is not None
        return shaped and 9 <= len(digits) <= 15 and not re.search(r"[.,]\d{2}$", v)
    return True


class Redactor:
    """Replaces personal values on a page with numbered placeholders, keeping the task's own values."""

    def __init__(self, keep: Iterable[str] = (), goal: str = ""):
        self.keep = {k.strip().lower() for k in keep if k and k.strip() and k.strip() != "*"}
        self.goal = goal.lower()
        self.seen: dict[tuple[str, str], str] = {}  # (kind, value) -> placeholder, for the whole run

    @classmethod
    def for_task(cls, task) -> Redactor:  # noqa: ANN001 - a tasks.Task
        return cls([*task.envelope.may_type, *map(str, (task.inputs or {}).values())], task.goal)

    def _kept(self, value: str) -> bool:
        v = value.strip().lower()
        return v in self.keep or v in self.goal or any(v in k for k in self.keep if len(v) >= 6)

    def __call__(self, text: str) -> str:
        for kind, pattern in KINDS:
            def swap(m: re.Match[str], kind: str = kind) -> str:
                value = m.group(0)
                if self._kept(value) or not _valid(kind, value):
                    return value
                key = (kind, re.sub(r"[\s().-]", "", value.lower()))
                if key not in self.seen:
                    self.seen[key] = f"[{kind} {sum(1 for k in self.seen if k[0] == kind) + 1}]"
                return self.seen[key]
            text = pattern.sub(swap, text)
        return text

    @property
    def count(self) -> int:
        return len(self.seen)
