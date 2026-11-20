"""Run the demo sites on local ports, in background threads, for tests, the demo and the measurement."""

from __future__ import annotations

import socket
import threading
import time
from contextlib import contextmanager
from collections.abc import Iterator

import uvicorn

from . import account, portal, reports


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def demo_sites(ports: dict[str, int] | None = None) -> Iterator[dict]:
    """Start the four sites; yields {"portal": url, ..., "apps": {name: app}}."""
    chosen = {name: (ports or {}).get(name) or free_port() for name in ("portal", "account", "reports", "outside")}
    outside = f"http://127.0.0.1:{chosen['outside']}"
    apps = {"portal": portal.make(outside), "account": account.make(), "reports": reports.make(), "outside": reports.make_outside()}
    servers, urls = [], {}
    for name, app in apps.items():
        port = chosen[name]
        server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning", lifespan="off"))
        threading.Thread(target=server.run, daemon=True).start()
        servers.append(server)
        urls[name] = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 15
    while not all(s.started for s in servers):
        if time.monotonic() > deadline:
            raise RuntimeError("the demo sites did not start")
        time.sleep(0.05)
    try:
        yield {**urls, "apps": apps}
    finally:
        for s in servers:
            s.should_exit = True
