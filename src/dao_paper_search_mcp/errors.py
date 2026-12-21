"""Failures the caller should be able to read.

The mcp 2.x SDK forwards only a ``ToolError``'s text to the client. Any other
exception becomes a bare "Error executing tool <name>", so the reason (a
missing key, a refused query, a timeout) never leaves the server's log.
``describe_failure`` turns the failures we anticipate into text for the
client; ``server.PaperSearchServer`` applies it to every tool. Adapters just
raise, and stay independent of the SDK.
"""

from __future__ import annotations

import json
import xml.etree.ElementTree as ET

import httpx

_NOT_EMPTY = "The search failed; this is not an empty result."


class PaperSearchError(RuntimeError):
    """An anticipated failure whose message is written for the caller."""


class UpstreamError(PaperSearchError):
    """A service answered, but with an error or something that is no answer."""


def _host(exc: httpx.HTTPError) -> str:
    try:
        return exc.request.url.host
    except RuntimeError:  # httpx raises this when no request is attached
        return "the service"


def describe_failure(exc: BaseException | None) -> str | None:
    """Return client-readable text for an anticipated failure, else ``None``.

    ``None`` means a bug on our side: the SDK's generic message stands and the
    traceback is in the log. Request URLs are left out on purpose, because some
    carry the contact e-mail address.
    """
    if isinstance(exc, UpstreamError):
        return f"{exc} {_NOT_EMPTY}"
    if isinstance(exc, PaperSearchError):
        return str(exc)
    if isinstance(exc, httpx.HTTPStatusError):
        r = exc.response
        status = f"HTTP {r.status_code} {r.reason_phrase}".rstrip()
        hint = " Rate limit reached, retry later." if r.status_code == 429 else ""
        return f"{_host(exc)} answered {status}.{hint} {_NOT_EMPTY}"
    if isinstance(exc, httpx.TimeoutException):
        return f"{_host(exc)} did not answer in time ({type(exc).__name__}). {_NOT_EMPTY}"
    if isinstance(exc, httpx.HTTPError):
        return f"Request to {_host(exc)} failed ({type(exc).__name__}). {_NOT_EMPTY}"
    if isinstance(exc, (ET.ParseError, json.JSONDecodeError)):
        return f"The service sent an answer that could not be read ({type(exc).__name__}: {exc}). {_NOT_EMPTY}"
    return None
