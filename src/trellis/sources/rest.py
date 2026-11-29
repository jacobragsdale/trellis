"""JSON APIs over HTTP, the `http` kind: a client factory for every API we call, and `RestSource`, a source for APIs that
answer a GET with a list of records. A failed connection, a timeout, and a reply of 502, 503 or 504 raise `Transient`.
HTTP has no transactions: in a read-only scope, each call is still its own read."""

import logging
import time
from collections.abc import Mapping, Sequence
from contextlib import nullcontext
from dataclasses import dataclass, replace
from datetime import date

import httpx
from pydantic import ConfigDict, Field, HttpUrl, TypeAdapter

from trellis.logs import ms_since
from trellis.sources import Bind, Columns, SourceConfig, TooManyRowsError, Transient

log = logging.getLogger(__name__)


class HttpConfig(SourceConfig):
    model_config = ConfigDict(extra="forbid")

    url: HttpUrl
    """The API's base URL; a dataset's query is a path under it."""
    headers: dict[str, str] = Field(default_factory=dict)
    """Sent with every call, such as an API key: `{ "X-Api-Key" = "${SIGNALS_API_KEY}" }`."""


def client(settings: HttpConfig) -> httpx.Client:
    """A client with a deadline on every call, which logs each call and raises on any 4xx or 5xx reply, so callers need
    not check. Its retries cover only failed connections, so they are safe for POSTs."""
    transport = httpx.HTTPTransport(retries=3)
    return httpx.Client(base_url=str(settings.url), headers=settings.headers, timeout=settings.timeout_s, transport=transport, event_hooks={"request": [_start], "response": [_check]})


def _start(request: httpx.Request) -> None:
    request.extensions["trellis_start"] = time.perf_counter()


def _check(response: httpx.Response) -> None:
    response.read()  # so `ms` runs to the last byte; the caller gets the same body
    request = response.request
    log.info("http", extra={"method": request.method, "url": str(request.url), "status": response.status_code, "ms": ms_since(request.extensions["trellis_start"])})
    try:
        response.raise_for_status()
    except httpx.HTTPStatusError as error:
        error.add_note(f"the server replied: {response.text[:2000]}")  # its reply usually says what was wrong
        raise


_RECORDS = TypeAdapter(list[dict[str, object]])


_TRANSIENT_STATUS = {502, 503, 504}


@dataclass(frozen=True)
class RestSource:
    client: httpx.Client
    max_rows: int
    timeout_s: float

    def fetch(self, query: str, binds: Mapping[str, Bind]) -> Columns:
        try:
            response = self.client.get(query, params={k: _query_value(v) for k, v in binds.items()}, timeout=self.timeout_s)
        except httpx.TransportError as error:
            msg = f"{query}: {type(error).__name__}: {error}"
            raise Transient(msg) from error
        except httpx.HTTPStatusError as error:
            if error.response.status_code in _TRANSIENT_STATUS:
                msg = f"{query}: the server replied {error.response.status_code}"
                raise Transient(msg) from error
            raise
        records = _RECORDS.validate_json(response.content)
        if len(records) > self.max_rows:
            raise TooManyRowsError(query, self.max_rows)
        return _columns(records, source=query)

    def limited(self, *, timeout_s: float | None, max_rows: int | None) -> RestSource:
        """This source with a dataset's own limits in place of its defaults."""
        return replace(self, timeout_s=timeout_s or self.timeout_s, max_rows=max_rows or self.max_rows)

    def read_only(self) -> nullcontext[RestSource]:
        return nullcontext(self)


def _query_value(value: Bind) -> str | int | float | list[str | int | float]:
    match value:
        case date():
            return value.isoformat()
        case tuple():
            return [item.isoformat() if isinstance(item, date) else item for item in value]
        case _:
            return value


def _columns(records: Sequence[Mapping[str, object]], *, source: str) -> Columns:
    """Transpose records, as a JSON API returns them, into columns. Every record must have the same fields."""
    names = list(records[0]) if records else []
    if any(record.keys() != records[0].keys() for record in records):
        msg = f"{source}: records do not all have the same fields"
        raise ValueError(msg)
    return {name: [record[name] for record in records] for name in names}
