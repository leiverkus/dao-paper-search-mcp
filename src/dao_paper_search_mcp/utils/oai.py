"""Shared OAI-PMH harvesting (IAA, PropylaeumDOK, OpenEdition).

OAI-PMH has no search and no filter for the publication year. Its
``from``/``until`` compare the record's *datestamp*, the day the record last
changed. A work is not catalogued before the year it appears in, so ``from`` is
a safe way to skip older records. ``until`` is not: a paper from 2010 whose
record was edited in 2023 carries a 2023 datestamp. The publication year itself
is therefore checked here, on the parsed records.
"""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable

import httpx

from ..errors import PaperSearchError, UpstreamError
from ..models import DAOPaper
from . import HttpxParams

log = logging.getLogger(__name__)

_NS = {"oai": "http://www.openarchives.org/OAI/2.0/"}
_LIST_SIZE_RE = re.compile(r'completeListSize="(\d+)"')


class IncompleteSearchError(PaperSearchError):
    """Nothing matched, but only part of the catalogue could be read."""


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


def list_records_params(set_spec: str | None, year_from: int | None) -> HttpxParams:
    """First-page ``ListRecords`` parameters; see the module docstring for ``from``."""
    params: HttpxParams = [("verb", "ListRecords"), ("metadataPrefix", "oai_dc")]
    if set_spec:
        params.append(("set", set_spec))
    if year_from is not None:
        params.append(("from", f"{year_from:04d}-01-01"))
    return params


def _in_years(year: int | None, year_from: int | None, year_to: int | None) -> bool:
    if year_from is None and year_to is None:
        return True
    if year is None:
        return False
    return (year_from is None or year >= year_from) and (year_to is None or year <= year_to)


async def harvest(
    client: httpx.AsyncClient,
    url: str,
    parse_page: Callable[[str], tuple[list[DAOPaper], str | None]],
    *,
    service: str,
    headers: dict[str, str],
    timeout: float,
    set_spec: str | None,
    max_results: int,
    year_from: int | None,
    year_to: int | None,
    max_pages: int,
    budget_seconds: float,
) -> list[DAOPaper]:
    """Read ``ListRecords`` pages until ``max_results`` papers match.

    Without a year filter at most ``max_pages`` pages are read. With one, most
    records on a page are discarded, so only the time budget limits the search.
    If that runs out before a single paper matched, ``IncompleteSearchError`` is
    raised: an empty list would claim that nothing was published in those years.
    """
    by_year = year_from is not None or year_to is not None
    params = list_records_params(set_spec, year_from)
    deadline = time.monotonic() + budget_seconds
    matches: list[DAOPaper] = []
    total = "an unknown number of"
    page = 0
    while True:
        r = await client.get(url, params=params, headers=headers, timeout=timeout)
        r.raise_for_status()
        papers, token = parse_page(r.text)
        page += 1
        matches.extend(p for p in papers if _in_years(p.year, year_from, year_to))
        if page == 1 and (size := _LIST_SIZE_RE.search(r.text)):
            total = size.group(1)
        log.info("%s page=%d total=%d token=%s", service, page, len(matches), bool(token))
        if len(matches) >= max_results or not token:
            return matches[:max_results]
        if time.monotonic() > deadline or (not by_year and page >= max_pages):
            break
        params = [("verb", "ListRecords"), ("resumptionToken", token)]

    log.warning("%s stopped after %d pages of %s records; %d matches", service, page, total, len(matches))
    if by_year and not matches:
        raise IncompleteSearchError(
            f"{service} cannot search by publication year. The time limit was reached after {page} pages of a "
            f"list of {total} records, without a match in the requested years. The rest was not searched; "
            "this is not an empty result."
        )
    return matches
