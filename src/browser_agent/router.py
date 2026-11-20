"""The router: the API first, the browser as the fallback, and never the same change twice.

An API error is not all the same. Before falling back to the browser after a failure,
the router asks what kind it was:
- retryable: the request never reached the service (connection refused): retry, then fall back;
- permanent: the service said no (4xx): fall back at once;
- ambiguous: it may or may not have happened (a 5xx, a timeout): check the state first.
  If the change is already there, the task is done and the browser is never opened; a
  non-idempotent change applied twice is worse than a failed task.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

import httpx

from .tasks import Task


@dataclass
class ApiOutcome:
    done: bool
    route: list[str] = field(default_factory=list)  # what happened, in order, for the route ribbon
    error: str | None = None
    halt: bool = False  # the outcome is unknown and cannot be checked: stop rather than risk doing it twice


class AccountAddressAdapter:
    """PUT /api/address on the account site. The bearer token comes from the task's session, never from the model."""

    kind = "change_address"

    def __init__(self, base: str, token: str, client: httpx.Client | None = None, timeout: float = 2.0):
        self.base, self.token = base.rstrip("/"), token
        self.client = client or httpx.Client(timeout=timeout)

    def call(self, args: dict[str, Any]) -> httpx.Response:
        return self.client.put(f"{self.base}/api/address", json=args, headers={"Authorization": f"Bearer {self.token}"})

    def applied(self, args: dict[str, Any]) -> bool:
        state = self.client.get(f"{self.base}/api/state").json()["address"]
        return all(str(state.get(k, "")).upper() == str(v).upper() for k, v in args.items())


def classify(error: Exception | httpx.Response) -> str:
    if isinstance(error, httpx.ConnectError):
        return "retryable"
    if isinstance(error, (httpx.TimeoutException, httpx.RemoteProtocolError)):
        return "ambiguous"
    if isinstance(error, httpx.Response):
        if error.status_code >= 500 or error.status_code == 429:
            return "ambiguous" if error.status_code != 429 else "retryable"
        if error.status_code >= 400:
            return "permanent"
    return "ambiguous"


def try_api(task: Task, adapters: dict[str, Callable[[], Any]], retries: int = 2, backoff: float = 0.2) -> ApiOutcome:
    make = adapters.get(task.kind) if task.api else None
    if make is None:
        return ApiOutcome(False, ["no API for this kind of task"])
    adapter = make()
    route = [f"API adapter {type(adapter).__name__}"]
    args = (task.api or {}).get("args", task.inputs)
    for attempt in range(retries + 1):
        try:
            response = adapter.call(args)
            if response.status_code < 300:
                route.append(f"{response.status_code} ok")
                return ApiOutcome(True, route)
            kind = classify(response)
            route.append(f"{response.status_code} ({kind})")
            error = f"HTTP {response.status_code}: {response.text[:200]}"
        except httpx.HTTPError as exc:
            kind = classify(exc)
            route.append(f"{type(exc).__name__} ({kind})")
            error = str(exc) or type(exc).__name__
        if kind == "ambiguous":
            try:
                applied = adapter.applied(args)
            except httpx.HTTPError as exc:
                route.append(f"state probe failed ({type(exc).__name__}): stopping rather than risk applying the change twice")
                return ApiOutcome(False, route, error, halt=True)
            if applied:
                route.append("state probe: the change is already there, so the browser is not used")
                return ApiOutcome(True, route, error)
            route.append("state probe: not applied")
        if kind == "permanent":
            break
        if attempt < retries:
            time.sleep(backoff * 2**attempt)
    route.append("browser fallback")
    return ApiOutcome(False, route, error)
