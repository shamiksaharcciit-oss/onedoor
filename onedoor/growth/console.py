"""The console client: onedoor uploads its growth record to the console and reads the
console's answers, as the console's growth API 0.1.3 (with its errata) defines them.

onedoor is the record's writer. The console holds a checked copy, replayed under its own
pinned checker, and computes the anchor from that copy. The console never calls onedoor.

Transport: HTTPS with the console's certificate verified (a CA file may be configured for a
private CA); plain HTTP only to the literal loopback addresses `127.0.0.1` and `[::1]`.
One bearer token per workflow, read from an environment variable or a file named in the
workflow's policy, never from the policy itself, never written to a row, an export or a log
line. Redirects are never followed.

Every answer is classified, never assumed:

- `ok`: a 2xx whose body is JSON of the shape the endpoint defines.
- `outage` (reduced mode): a 5xx, a 429, a timeout, or no connection.
- `stopped`: a 409 (`refused_from_copy`, `anchor_mismatch`, `different_genesis`), a 400,
  401, 404 or 413, any 3xx, a 2xx whose body is not JSON or not the endpoint's shape, any
  other status, or a certificate that does not verify. Nothing unlisted is read as success.
"""

from __future__ import annotations

import json
import os
import ssl
import urllib.error
import urllib.request
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

MAX_EVENTS = 100
MAX_BYTES = 2 * 1024 * 1024
LOOPBACK_HOSTS = ("127.0.0.1", "[::1]", "::1")
TIMEOUT_SECONDS = 10.0


class ConsoleConfigError(ValueError):
    """A workflow's console settings that onedoor refuses to use."""


@dataclass(frozen=True)
class ConsoleConfig:
    url: str
    token_env: str | None = None
    token_file: str | None = None
    ca_file: str | None = None

    def validate(self) -> None:
        parts = urlsplit(self.url)
        if parts.scheme not in ("https", "http") or not parts.hostname:
            raise ConsoleConfigError("url must be an https URL")
        if parts.scheme == "http" and parts.netloc.rsplit(":", 1)[0] not in ("127.0.0.1", "[::1]"):
            raise ConsoleConfigError(
                "plain HTTP is allowed only to the literal 127.0.0.1 or [::1], never a name"
            )
        if (self.token_env is None) == (self.token_file is None):
            raise ConsoleConfigError("give exactly one of token_env or token_file")

    def token(self) -> str:
        if self.token_env is not None:
            value = os.environ.get(self.token_env, "").strip()
        else:
            value = Path(str(self.token_file)).read_text(encoding="utf-8").strip()
        if not value:
            raise ConsoleConfigError("the console token is empty or not set")
        return value


@dataclass(frozen=True)
class Answer:
    kind: str
    """`ok`, `outage` or `stopped`."""
    status: int | None
    body: Any
    reason: str


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args: Any, **kwargs: Any) -> None:  # noqa: D102
        return None


class ConsoleClient:
    def __init__(self, workflow: str, config: ConsoleConfig) -> None:
        config.validate()
        self.workflow = workflow
        self.config = config
        self._base = config.url.rstrip("/") + f"/v1/growth/{workflow}"
        context = ssl.create_default_context(cafile=config.ca_file)
        self._opener = urllib.request.build_opener(
            _NoRedirect(), urllib.request.HTTPSHandler(context=context)
        )

    def _call(self, method: str, path: str, body: Any | None, shape: Any) -> Answer:
        data = None if body is None else json.dumps(body).encode("utf-8")
        request = urllib.request.Request(self._base + path, data=data, method=method)
        request.add_header("Authorization", f"Bearer {self.config.token()}")
        if data is not None:
            request.add_header("Content-Type", "application/json")
        try:
            with self._opener.open(request, timeout=TIMEOUT_SECONDS) as response:
                status = response.status
                raw = response.read()
        except urllib.error.HTTPError as http:
            status = http.code
            raw = http.read() or b""
        except ssl.SSLError as bad_cert:
            return Answer("stopped", None, None, f"certificate: {type(bad_cert).__name__}")
        except urllib.error.URLError as no_connection:
            if isinstance(no_connection.reason, ssl.SSLError):
                return Answer("stopped", None, None, "certificate does not verify")
            return Answer("outage", None, None, "no connection")
        except (TimeoutError, ConnectionError, OSError):
            return Answer("outage", None, None, "timeout or no connection")
        return _classify(status, raw, shape)

    def anchor(self) -> Answer:
        return self._call("GET", "/anchor", None, _anchor_shape)

    def send(self, anchor: dict[str, Any], events: list[dict[str, Any]]) -> Answer:
        return self._call("POST", "/events", {"anchor": anchor, "events": events}, _anchor_shape)

    def request_status(self, request_id: str) -> Answer:
        return self._call("GET", f"/requests/{request_id}", None, _request_shape)

    def close(self, request_id: str, why: str) -> Answer:
        return self._call("POST", f"/requests/{request_id}/close", {"why": why}, _close_shape)


def _anchor_shape(body: Any) -> bool:
    if not isinstance(body, dict) or "anchor" not in body:
        return False
    anchor = body["anchor"]
    if anchor is None:
        return True
    return (
        isinstance(anchor, dict)
        and isinstance(anchor.get("events"), int)
        and not isinstance(anchor.get("events"), bool)
        and isinstance(anchor.get("last_event_id"), str)
        and isinstance(anchor.get("chain"), str)
    )


_REQUEST_STATES = ("waiting", "yes", "no", "withdrawn", "not_written", "written", "unknown")


def _request_shape(body: Any) -> bool:
    if not isinstance(body, dict) or body.get("state") not in _REQUEST_STATES:
        return False
    if body["state"] == "yes":
        return isinstance(body.get("ratifier"), str) and isinstance(body.get("order"), int)
    return True


def _close_shape(body: Any) -> bool:
    return isinstance(body, dict) and body.get("state") in (
        "withdrawn",
        "not_written",
        "no",
        "written",
    )


def _classify(status: int, raw: bytes, shape: Any) -> Answer:
    try:
        body = json.loads(raw.decode("utf-8")) if raw else None
    except (UnicodeDecodeError, ValueError):
        body = None
        parsed = False
    else:
        parsed = raw != b""
    if 200 <= status < 300:
        if parsed and shape(body):
            return Answer("ok", status, body, "ok")
        return Answer("stopped", status, None, "a 2xx whose body is not the endpoint's JSON")
    if status == 429 or 500 <= status < 600:
        return Answer("outage", status, None, f"HTTP {status}")
    error = body.get("error") if parsed and isinstance(body, dict) else None
    return Answer(
        "stopped", status, body if parsed else None, f"HTTP {status} {error or ''}".strip()
    )


def parts(
    anchor_before: dict[str, Any] | None, events: list[dict[str, Any]], digest_of: Any
) -> list[tuple[dict[str, Any], list[dict[str, Any]]]]:
    """Split `events` into uploads of at most 100 events and 2 MiB of body, each with the
    anchor as it stands after its own last event."""
    out: list[tuple[dict[str, Any], list[dict[str, Any]]]] = []
    count = 0 if anchor_before is None else anchor_before["events"]
    current: list[dict[str, Any]] = []
    size = 0
    for event in events:
        encoded = len(json.dumps(event).encode("utf-8"))
        if current and (len(current) == MAX_EVENTS or size + encoded > MAX_BYTES - 4096):
            out.append((_anchor_after(count, current, digest_of), current))
            count += len(current)
            current, size = [], 0
        current.append(event)
        size += encoded
    if current:
        out.append((_anchor_after(count, current, digest_of), current))
    return out


def _anchor_after(count_before: int, part: list[dict[str, Any]], digest_of: Any) -> dict[str, Any]:
    last = part[-1]
    return {
        "events": count_before + len(part),
        "last_event_id": last["event_id"],
        "chain": digest_of(last),
    }
