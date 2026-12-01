"""Which addresses a browser driven from outside may reach: never the cloud metadata service, and no private network
unless the person running it allows that.

The MCP server (mcp_server.py) and recipes take their sites from whoever calls them, which may be a model that a web
page has talked into something. So a site is vetted twice:

- when a task names it (`site_problem`): only http and https, no user name or password in the address, never a
  link-local or metadata address (169.254.169.254, fd00:ec2::254, metadata.google.internal), and no loopback, private
  or reserved address unless `allow_private` is set (an intranet, or the local test sites);
- every time the browser connects (`vet_addresses`, used by the egress proxy): the host name is resolved and every
  address it resolves to goes through the same test, and the proxy connects to an address it checked. A public name
  that resolves to 169.254.169.254, or that changes its answer between two lookups (DNS rebinding), reaches nothing.
"""

from __future__ import annotations

import ipaddress
import socket
from urllib.parse import urlsplit

# Names that mean "this cloud's metadata service" whatever they resolve to here.
METADATA_NAMES = {"metadata", "metadata.google.internal", "metadata.goog", "instance-data", "instance-data.ec2.internal"}
# Addresses of metadata services that are not link-local: AWS's IPv6 one, and Alibaba's.
METADATA_ADDRESSES = {ipaddress.ip_address("fd00:ec2::254"), ipaddress.ip_address("100.100.100.200")}


def address_problem(ip: ipaddress.IPv4Address | ipaddress.IPv6Address, allow_private: bool) -> str | None:
    """Why the browser may not connect to this address, or None when it may."""
    if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
        ip = ip.ipv4_mapped
    if ip in METADATA_ADDRESSES or ip.is_link_local:
        return f"{ip} is a link-local address, where cloud servers answer with their credentials (the metadata service)"
    if ip.is_unspecified or ip.is_multicast:
        return f"{ip} is not an address a site can be at"
    if not allow_private and not ip.is_global:  # loopback, private, shared (100.64/10), reserved, documentation ranges
        return (f"{ip} is on this machine or a private network; start the server with --allow-private (or "
                "BROWSER_AGENT_ALLOW_PRIVATE=1) to let tasks reach an intranet or a local site")
    return None


def literal(host: str) -> ipaddress.IPv4Address | ipaddress.IPv6Address | None:
    """The address a host name spells, also in the forms browsers accept (2130706433 and 0x7f000001 are 127.0.0.1)."""
    h = host.strip("[]").lower()
    try:
        return ipaddress.ip_address(h)
    except ValueError:
        pass
    try:
        return ipaddress.ip_address(int(h, 0))
    except ValueError:
        return None


def host_problem(host: str, allow_private: bool) -> str | None:
    """Why a host name may not be reached, judged from the name alone (the proxy checks what it resolves to)."""
    h = host.strip("[]").lower().rstrip(".")
    if not h:
        return "the address has no host"
    if h in METADATA_NAMES or (h.endswith(".internal") and "metadata" in h):
        return f"{h} is a cloud metadata service"
    if (h == "localhost" or h.endswith(".localhost")) and not allow_private:
        return (f"{h} is this machine; start the server with --allow-private (or BROWSER_AGENT_ALLOW_PRIVATE=1) to let tasks "
                "reach a local site")
    ip = literal(h)
    return address_problem(ip, allow_private) if ip is not None else None


def site_problem(url: str, allow_private: bool) -> str | None:
    """Why a task may not name this site (an origin or any URL on it), or None when it may."""
    try:
        p = urlsplit(url.strip())
        port = p.port
    except ValueError:
        return f"{url!r} is not a web address"
    if p.scheme not in ("http", "https"):
        return f"{url!r} is not an http or https address"
    if p.username or p.password:
        return "a site's address may not carry a user name or password"
    if not p.hostname:
        return f"{url!r} has no host"
    if port == 0:
        return f"{url!r} names port 0"
    return host_problem(p.hostname, allow_private)


def origin_of(url: str) -> str:
    """scheme://host[:port], lower case, with the default port left out, as the gate compares origins."""
    p = urlsplit(url.strip())
    host = p.hostname or ""
    if ":" in host:
        host = f"[{host}]"
    default = {"http": 80, "https": 443}.get(p.scheme)
    port = f":{p.port}" if p.port and p.port != default else ""
    return f"{p.scheme}://{host}{port}".lower()


def vet_addresses(host: str, port: int, allow_private: bool) -> tuple[list[str], str | None]:
    """Resolve host and test every address it resolves to. Returns (addresses to connect to, why not) — the
    addresses are empty when any of them is refused, so a name that mixes a public and a private answer reaches nothing."""
    problem = host_problem(host, allow_private)
    if problem:
        return [], problem
    try:
        infos = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_STREAM)
    except (OSError, UnicodeError):
        return [], f"{host} could not be resolved"
    found: list[str] = []
    for *_, sockaddr in infos:
        addr = sockaddr[0]
        ip = ipaddress.ip_address(addr.split("%")[0])
        why = address_problem(ip, allow_private)
        if why:
            return [], f"{host} resolves to {why}"
        if addr not in found:
            found.append(addr)
    return found, None if found else f"{host} could not be resolved"
