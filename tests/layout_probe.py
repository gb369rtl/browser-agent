"""What a visitor can actually see of the contact sheet, measured in a real browser: whether a control is cut off by a scrolling
box around it. Shared by the hosted-page and replay-page tests."""

from __future__ import annotations

CUT_OFF = """(selector) => {
  const el = document.querySelector(selector), r = el.getBoundingClientRect(), out = [];
  if (r.width === 0 || r.height === 0) return ['not rendered'];
  if (r.left < -0.5 || r.right > innerWidth + 0.5) out.push('wider than the window');
  for (let n = el.parentElement; n && n !== document.documentElement; n = n.parentElement) {
    const s = getComputedStyle(n);
    if (s.overflowX === 'visible' && s.overflowY === 'visible') continue;
    const c = n.getBoundingClientRect(), name = n.tagName.toLowerCase() + (n.className ? '.' + String(n.className).split(' ')[0] : '');
    if (s.overflowY !== 'visible' && (r.top < c.top - 0.5 || r.bottom > c.bottom + 0.5)) out.push('cut off above or below by ' + name);
    if (s.overflowX !== 'visible' && (r.left < c.left - 0.5 || r.right > c.right + 0.5)) out.push('cut off at the side by ' + name);
  }
  return out;
}"""

SIDEWAYS = "() => document.documentElement.scrollWidth > window.innerWidth"


def cut_off(page, selector: str) -> list[str]:
    return page.evaluate(CUT_OFF, selector)


def sideways(page) -> bool:
    return page.evaluate(SIDEWAYS)
