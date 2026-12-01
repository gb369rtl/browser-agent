"""The egress proxy: the browser's only way out, and it connects only to the task's allowed sites.

Playwright's request routing (`context.route`) sees the page's own requests, and `route_web_socket` sees the page's
WebSockets, but in Playwright 1.65 neither sees a WebSocket opened inside a Worker. So every browser the agent drives
is launched with this proxy as its proxy server, loopback included (`<-loopback>` removes Chromium's implicit bypass
for 127.0.0.1 and localhost), and the proxy refuses every host:port that is not one of the allowed origins'.

It is a plain forwarder and decrypts nothing:
- CONNECT host:port (https://, wss://, and ws:// through a proxy): a tunnel, if host:port is allowed;
- an absolute-form request (GET http://host:port/path): forwarded with `Connection: close`, one request per client
  connection, so a kept-alive connection can never carry a second request to a different site.
Anything else is refused with 403 and recorded, so the agent and the run's log can say what was stopped.

When the sites come from outside (the MCP server, recipes), `allow_private` is set (True or False) and every connection
is vetted by address too (netguard.py): the host name is resolved, every address it resolves to must pass, and the
proxy connects to an address it checked. So an allowed name that resolves to the cloud metadata service, or to a
private address when those are not allowed, reaches nothing, whatever it resolved to when the task was opened.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Iterable
from urllib.parse import urlsplit

from .netguard import vet_addresses

DEFAULT_PORTS = {"http": 80, "ws": 80, "https": 443, "wss": 443}
HOP_BY_HOP = ("proxy-connection:", "connection:", "keep-alive:", "proxy-authorization:", "te:", "trailer:", "upgrade:")


def host_port(origin: str) -> str | None:
    """"http://127.0.0.1:8051" -> "127.0.0.1:8051"; "https://example.com" -> "example.com:443"."""
    p = urlsplit(origin)
    if not p.hostname or p.scheme not in DEFAULT_PORTS:
        return None
    host = f"[{p.hostname}]" if ":" in p.hostname else p.hostname
    return f"{host}:{p.port or DEFAULT_PORTS[p.scheme]}".lower()


class Egress:
    """A filtering proxy on 127.0.0.1, in a thread of its own. start(), then give the browser `server`; stop() after."""

    def __init__(self, origins: Iterable[str], allow_private: bool | None = None):
        """allow_private: None trusts the names (the console's own tasks, the demo sites); True or False vets the
        addresses each name resolves to on every connection, with private and loopback ones allowed or not."""
        self.allowed = {hp for o in origins if (hp := host_port(o.rstrip("/")))}
        self.allow_private = allow_private
        self.port = 0
        self._refused: list[str] = []
        self.connected: list[str] = []  # every host:port it opened a connection to, in order (what actually left the proxy)
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None

    @property
    def server(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def start(self) -> Egress:
        ready, failed = threading.Event(), []

        def run() -> None:
            loop = asyncio.new_event_loop()
            self._loop = loop
            try:
                self._server = loop.run_until_complete(asyncio.start_server(self._handle, "127.0.0.1", 0))
                self.port = self._server.sockets[0].getsockname()[1]
            except OSError as exc:
                failed.append(exc)
                ready.set()
                return
            ready.set()
            loop.run_forever()
            loop.run_until_complete(loop.shutdown_asyncgens())
            loop.close()

        self._thread = threading.Thread(target=run, name="browser-agent-egress", daemon=True)
        self._thread.start()
        ready.wait(10)
        if failed or not self.port:
            raise RuntimeError(f"the egress proxy did not start: {failed[0] if failed else 'timed out'}")
        return self

    def stop(self) -> None:
        loop = self._loop
        if loop is None or loop.is_closed():
            return

        async def shutdown() -> None:
            self._server.close()
            for task in [t for t in asyncio.all_tasks() if t is not asyncio.current_task()]:
                task.cancel()
            loop.stop()

        asyncio.run_coroutine_threadsafe(shutdown(), loop)
        if self._thread:
            self._thread.join(5)

    def take_refused(self) -> list[str]:
        """What was refused since the last call: "host:port" for a tunnel, the origin for a plain request."""
        with self._lock:
            out, self._refused = self._refused, []
        return out

    def _refuse(self, what: str) -> None:
        with self._lock:
            self._refused.append(what)

    # ---- one client connection -------------------------------------------------------------------------------
    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 30)
        except (asyncio.IncompleteReadError, asyncio.LimitOverrunError, TimeoutError, ConnectionError):
            writer.close()
            return
        line, *headers = head.decode("latin-1").split("\r\n")
        try:
            method, target, version = line.split(" ", 2)
        except ValueError:
            await self._answer(writer, 400, "a malformed request line")
            return
        if method == "CONNECT":
            p = urlsplit("//" + target)
            label, forward = target.lower(), b""
        else:
            p = urlsplit(target)
            if p.scheme not in ("http", "ws") or not p.hostname:
                await self._answer(writer, 400, "only absolute http:// requests and CONNECT are proxied")
                return
            path = (p.path or "/") + (f"?{p.query}" if p.query else "")
            kept = [h for h in headers if h and not h.lower().startswith(HOP_BY_HOP)]
            forward = (f"{method} {path} {version}\r\n" + "\r\n".join([*kept, "Connection: close"]) + "\r\n\r\n").encode("latin-1")
            label = f"{p.scheme}://{p.netloc}".lower()
        try:
            port = p.port or (443 if method == "CONNECT" else DEFAULT_PORTS.get(p.scheme, 80))
        except ValueError:
            await self._answer(writer, 400, "a malformed port")
            return
        host = p.hostname or ""
        key = f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
        if key.lower() not in self.allowed:
            self._refuse(label)
            await self._answer(writer, 403, f"{label} is not on this task's allowed list")
            return
        connect_to = host
        if self.allow_private is not None:
            addresses, why = await asyncio.to_thread(vet_addresses, host, port, self.allow_private)
            if why:
                self._refuse(label)
                await self._answer(writer, 403, f"{label} is refused: {why}")
                return
            connect_to = addresses[0]
        with self._lock:
            self.connected.append(key.lower())
        try:
            up_reader, up_writer = await asyncio.wait_for(asyncio.open_connection(connect_to, port), 10)
        except (OSError, TimeoutError):
            await self._answer(writer, 502, f"{label} could not be reached")
            return
        if method == "CONNECT":
            writer.write(b"HTTP/1.1 200 Connection Established\r\n\r\n")
            await writer.drain()
        else:
            up_writer.write(forward)
            await up_writer.drain()
        await asyncio.gather(self._pipe(reader, up_writer), self._pipe(up_reader, writer))

    @staticmethod
    async def _pipe(source: asyncio.StreamReader, sink: asyncio.StreamWriter) -> None:
        try:
            while data := await source.read(65536):
                sink.write(data)
                await sink.drain()
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            try:
                sink.close()
            except RuntimeError:  # the loop is shutting down
                pass

    @staticmethod
    async def _answer(writer: asyncio.StreamWriter, status: int, why: str) -> None:
        body = f"browser-agent egress proxy: {why}\n".encode()
        reason = {400: "Bad Request", 403: "Forbidden", 502: "Bad Gateway"}[status]
        writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
                     .encode() + body)
        try:
            await writer.drain()
        except ConnectionError:
            pass
        writer.close()
