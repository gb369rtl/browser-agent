"""Run the demo sites on local ports, in background threads, for tests, the demo and the measurement."""

from __future__ import annotations

import socket
import threading
import time
from contextlib import contextmanager
from collections.abc import Iterator

import uvicorn

from . import account, portal, reports


def port_free(port: int, host: str = "127.0.0.1") -> bool:
    """Whether a server could listen here. SO_REUSEADDR, as uvicorn sets it, so a port left in TIME_WAIT by a
    server that just stopped does not count as taken."""
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind((host, port))
        except OSError:
            return False
        return True


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@contextmanager
def demo_sites(ports: dict[str, int] | None = None, host: str = "127.0.0.1") -> Iterator[dict]:
    """Start the four sites; yields {"portal": url, ..., "apps": {name: app}}.

    host is the address they listen on (0.0.0.0 in a container). The URLs, which the tasks and
    the browser use, always name 127.0.0.1: the browser runs on the same machine as the sites."""
    chosen = {name: (ports or {}).get(name) or free_port() for name in ("portal", "account", "reports", "outside")}
    outside = f"http://127.0.0.1:{chosen['outside']}"
    apps = {"portal": portal.make(outside), "account": account.make(outside), "reports": reports.make(), "outside": reports.make_outside()}
    servers, threads, urls = [], [], {}
    for name, app in apps.items():
        port = chosen[name]
        server = uvicorn.Server(uvicorn.Config(app, host=host, port=port, log_level="warning", lifespan="off"))
        thread = threading.Thread(target=server.run, daemon=True, name=f"demo-site-{name}")
        thread.start()
        servers.append(server)
        threads.append(thread)
        urls[name] = f"http://127.0.0.1:{port}"
    deadline = time.monotonic() + 15
    while not all(s.started for s in servers):
        if time.monotonic() > deadline or any(not t.is_alive() for t in threads):
            for s in servers:
                s.should_exit = True
            raise RuntimeError(f"the demo sites did not start: is one of the ports {', '.join(map(str, chosen.values()))} in use?")
        time.sleep(0.05)
    try:
        yield {**urls, "apps": apps}
    finally:
        for s in servers:
            s.should_exit = True
