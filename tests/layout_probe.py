"""What a visitor can actually see of the contact sheet, measured in a real browser: whether a control is cut off by a scrolling
box around it, and whether the step log's Gate column is on screen. Shared by the hosted-page and replay-page tests."""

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

# the Gate heading and every Gate cell, each wholly inside the box the log scrolls in, with the page itself not scrolling sideways
GATE_SHOWN = """() => {
  const box = document.querySelector('.log-wrap').getBoundingClientRect(), out = [];
  const cells = [...document.querySelectorAll('#log th:nth-child(4), #log td.gate')];
  if (cells.length < 2) return ['no Gate column'];
  for (const c of cells) {
    const r = c.getBoundingClientRect();
    if (r.left < box.left - 0.5 || r.right > box.right + 0.5) out.push(c.textContent + ' ' + Math.round(r.left) + '-' + Math.round(r.right) + ' of ' + Math.round(box.left) + '-' + Math.round(box.right));
  }
  return out;
}"""

SIDEWAYS = "() => document.documentElement.scrollWidth > window.innerWidth"


def cut_off(page, selector: str) -> list[str]:
    return page.evaluate(CUT_OFF, selector)


def gate_hidden(page) -> list[str]:
    return page.evaluate(GATE_SHOWN)


def sideways(page) -> bool:
    return page.evaluate(SIDEWAYS)
