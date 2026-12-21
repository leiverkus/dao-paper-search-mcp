"""Shared OAI-PMH error handling (IAA, PropylaeumDOK, OpenEdition)."""

from __future__ import annotations

import xml.etree.ElementTree as ET

from ..errors import UpstreamError

_NS = {"oai": "http://www.openarchives.org/OAI/2.0/"}


def raise_for_oai_error(root: ET.Element, service: str) -> None:
    """Raise ``UpstreamError`` if the response carries an OAI-PMH error.

    OAI-PMH reports errors with HTTP 200. ``noRecordsMatch`` is the protocol's
    way of saying "zero hits" and is not an error to us.
    """
    for error in root.findall("oai:error", _NS):
        code = error.get("code", "(no code)")
        if code != "noRecordsMatch":
            text = (error.text or "").strip()
            raise UpstreamError(f"{service} refused the request: {code}: {text}".rstrip(": ") + ".")
