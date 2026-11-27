"""Take-over: a browser window for a person, at the page a run stopped on, with the run's cookies.

At a login or a bot check the agent stops (it never types a password and never tries to beat a bot check). The person
takes over: this opens a visible browser on the machine the console runs on, signed in as the run was, at the page it
stopped on. They sign in or pass the check there, then press Resume in the console; the window closes, and its cookies
and storage, and the page they left it on, go back to the same run (Runner.resume).

The window needs a screen, so it is offered only where one can be opened (browser.can_show_window): not in a container
and not on a Linux server without a display. There, the person saves a session on a computer with a screen instead.
The window is the person's own browser: the agent's gate and network guard do not apply to what the person does there,
because a sign-in often passes through another site (an identity provider). The run itself stays inside its envelope
when it goes on.

The window runs in a thread of its own, because Playwright's sync API belongs to the thread that started it.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

LIMIT = 15 * 60  # seconds the window stays open; after that it closes and the run waits for another take-over


class TakeOver:
    def __init__(self, state: dict[str, Any] | None, url: str, *, channel: str | None = None, headless: bool = False,
                 person: Callable[[Any], None] | None = None):
        """person: for tests, what the person does in the window (a function of the page), run in the window's thread."""
        self.state, self.url, self.channel, self.headless, self.person = state, url, channel, headless, person
        self.opened_at = 0.0
        self.result: tuple[dict[str, Any], str] | None = None
        self.error: str | None = None
        self._ready, self._done, self._closed = threading.Event(), threading.Event(), threading.Event()
        self._thread: threading.Thread | None = None

    @property
    def open(self) -> bool:
        return self._ready.is_set() and not self._closed.is_set() and self.error is None

    def start(self, timeout: float = 45) -> TakeOver:
        """Open the window at the page; returns once it is there. Raises RuntimeError with a sentence if it cannot."""
        self._thread = threading.Thread(target=self._run, name="browser-agent-take-over", daemon=True)
        self._thread.start()
        if not self._ready.wait(timeout):
            self._done.set()
            raise RuntimeError("The browser window did not open in time. Try again.")
        if self.error:
            raise RuntimeError(self.error)
        return self

    def finish(self, timeout: float = 30) -> tuple[dict[str, Any], str]:
        """Close the window; its cookies and storage, and the page the person left it on."""
        self._done.set()
        self._closed.wait(timeout)
        if self.result is None:
            raise RuntimeError(self.error or "The take-over window was closed before the run resumed, so its sign-in was lost. "
                                             "Take over again, and press Resume while the window is still open.")
        return self.result

    def discard(self) -> None:
        self._done.set()

    def _run(self) -> None:
        from playwright.sync_api import sync_playwright

        try:
            with sync_playwright() as pw:
                browser = pw.chromium.launch(channel=self.channel, headless=self.headless)
                try:
                    context = browser.new_context(storage_state=self.state, no_viewport=not self.headless)
                    page = context.new_page()
                    page.goto(self.url, wait_until="load", timeout=15_000)
                    self.opened_at = time.time()
                    self._ready.set()
                    if self.person:
                        self.person(page)
                    self._done.wait(LIMIT)
                    pages = [p for p in context.pages if not p.is_closed()]
                    self.result = (context.storage_state(), pages[-1].url if pages else self.url)
                finally:
                    browser.close()
        except Exception as exc:  # a browser that would not start, a window the person closed: say so
            first = (str(exc).strip().splitlines() or [type(exc).__name__])[0][:200]
            if not self._ready.is_set():
                self.error = f"The browser window could not be opened: {first}"
            elif self.result is None:
                self.error = ("The take-over window was closed before the run resumed, so its sign-in was lost. "
                              "Take over again, and press Resume while the window is still open.")
        finally:
            self._ready.set()
            self._closed.set()
