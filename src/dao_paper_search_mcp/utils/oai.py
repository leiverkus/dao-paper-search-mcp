"""Reading OAI-PMH lists (IAA, PropylaeumDOK, OpenEdition).

OAI-PMH has no search and no filter for the publication year. Its
``from``/``until`` compare the record's *datestamp*, the day the record last
changed. A work is not catalogued before the year it appears in, so ``from`` is
a safe way to skip older records. ``until`` is not: a paper from 2010 whose
record was edited in 2023 carries a 2023 datestamp. The publication year itself
is therefore checked here, on the parsed records.

``harvest`` reads part of a list and is for lists too long to read completely.
``utils/oai_index.py`` keeps complete lists on disk.
"""

from __future__ import annotations

import asyncio
import logging
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass

import httpx

from ..errors import PaperSearchError, UpstreamError
from ..models import DAOPaper
from . import HttpxParams

log = logging.getLogger(__name__)

_NS = {"oai": "http://www.openarchives.org/OAI/2.0/"}


SEE_THE_REST = "Raise max_results or narrow the years to see them."


class IncompleteSearchError(PaperSearchError):
    """No answer can be given, because part of the catalogue was not searched."""


class ResumptionTokenError(UpstreamError):
    """The server no longer accepts the token for the next page, or it leads nowhere."""


def raise_for_oai_error(root: ET.Element, service: str) -> None:
    """Raise ``UpstreamError`` if the response carries an OAI-PMH error.

    OAI-PMH reports errors with HTTP 200. ``noRecordsMatch`` is the protocol's
    way of saying "zero hits" and is not an error to us.
    """
    for error in root.findall("oai:error", _NS):
        code = error.get("code", "(no code)")
        if code != "noRecordsMatch":
            text = (error.text or "").strip()
            kind = ResumptionTokenError if code == "badResumptionToken" else UpstreamError
            raise kind(f"{service} refused the request: {code}: {text}".rstrip(": ") + ".")


@dataclass(frozen=True)
class Page:
    """One ``ListRecords`` response."""

    records: list[ET.Element]
    token: str | None  # for the next page; None on the last one
    total: int | None  # length of the whole list, if the server says so
    response_date: str | None


class Tally:
    """Compares the records received with the size the server announced.

    Counted are different records: if the list shifts while it is being read,
    one record can come twice and another one not at all. The size can come
    late or change on the way, and the largest one counts.

    A token promises more records. If none follow, the list was broken off,
    unless all announced records are there already.
    """

    def __init__(self, total: int = 0, seen: set[str] | None = None) -> None:
        self.total = total  # 0 if unknown
        self._seen = seen or set()  # identifiers, those of deleted records included
        self._broken_off = False

    def add(self, page: Page, token: str | None) -> list[ET.Element]:
        """Count a page, requested with ``token``. Returns the records not seen before."""
        new = []
        for record in page.records:
            if record_id(record) not in self._seen:
                self._seen.add(record_id(record))
                new.append(record)
        self.total = max(self.total, page.total or 0)
        self._broken_off = token is not None and not page.records and not self.total
        return new

    @property
    def read(self) -> int:
        return len(self._seen)

    @property
    def missing(self) -> int:
        return max(self.total - self.read, 0)

    @property
    def complete(self) -> bool:
        """Whether nothing is missing, once a page without a token has come."""
        return not self.missing and not self._broken_off

    @property
    def extent(self) -> str:
        return f"{self.read} of {self.total or 'an unknown number of'} records"


def is_deleted(record: ET.Element) -> bool:
    header = record.find("oai:header", _NS)
    return header is not None and header.get("status") == "deleted"


def record_id(record: ET.Element) -> str:
    return (record.findtext("oai:header/oai:identifier", "", _NS) or "").strip()


def read_page(xml_text: str, service: str) -> Page:
    """Split a ``ListRecords`` response into its records, deleted ones included.

    Only ``noRecordsMatch`` stands for an empty list. Any other answer without
    ``ListRecords``, such as a maintenance page sent with HTTP 200, is an error.
    """
    root = ET.fromstring(xml_text)
    raise_for_oai_error(root, service)
    if root.find("oai:ListRecords", _NS) is None and root.find("oai:error", _NS) is None:
        raise UpstreamError(f"{service} sent an answer that is not an OAI-PMH record list.")
    token_el = root.find("oai:ListRecords/oai:resumptionToken", _NS)
    size = token_el.get("completeListSize", "") if token_el is not None else ""
    return Page(
        records=root.findall("oai:ListRecords/oai:record", _NS),
        token=((token_el.text or "").strip() or None) if token_el is not None else None,
        total=int(size) if size.isdigit() else None,
        response_date=root.findtext("oai:responseDate", None, _NS),
    )


async def set_exists(
    client: httpx.AsyncClient, url: str, set_spec: str, *, service: str, headers: dict[str, str], timeout: float
) -> bool:
    """Look a set up in ``ListSets``.

    IAA and OpenEdition answer ``noRecordsMatch`` for unknown sets as well as for empty ones.
    """
    params: HttpxParams = [("verb", "ListSets")]
    requested: str | None = None
    while True:
        r = await client.get(url, params=params, headers=headers, timeout=timeout)
        r.raise_for_status()
        root = ET.fromstring(r.text)
        raise_for_oai_error(root, service)
        if root.find("oai:ListSets", _NS) is None:
            raise UpstreamError(f"{service} sent an answer that is not an OAI-PMH set list.")
        if any((el.text or "").strip() == set_spec for el in root.iterfind("oai:ListSets/oai:set/oai:setSpec", _NS)):
            return True
        token = (root.findtext("oai:ListSets/oai:resumptionToken", "", _NS) or "").strip()
        if not token:
            return False
        check_next_token(token, requested, service)
        requested = token
        params = [("verb", "ListSets"), ("resumptionToken", token)]


def list_records_params(set_spec: str | None, changed_since: str | None = None) -> HttpxParams:
    """First-page ``ListRecords`` parameters; ``changed_since`` is a ``YYYY-MM-DD`` day."""
    params: HttpxParams = [("verb", "ListRecords"), ("metadataPrefix", "oai_dc")]
    if set_spec:
        params.append(("set", set_spec))
    if changed_since is not None:
        params.append(("from", changed_since))
    return params


def check_next_token(page_token: str | None, requested: str | None, service: str) -> None:
    """Guard against reading the same page forever."""
    if page_token and page_token == requested:
        raise ResumptionTokenError(f"{service} sent the same page token twice.")


def next_page_params(token: str) -> HttpxParams:
    return [("verb", "ListRecords"), ("resumptionToken", token)]


def in_years(year: int | None, year_from: int | None, year_to: int | None) -> bool:
    if year_from is None and year_to is None:
        return True
    if year is None:
        return False
    return (year_from is None or year >= year_from) and (year_to is None or year <= year_to)


async def harvest(
    client: httpx.AsyncClient,
    url: str,
    to_paper: Callable[[ET.Element], DAOPaper | None],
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
    A request still running when the budget ends is given up.

    An empty list is returned only if the whole list was read. Otherwise
    ``IncompleteSearchError`` is raised, and papers found in part of a list say
    so in their ``verification_note``, as do papers in a list cut at ``max_results``.
    """
    by_year = year_from is not None or year_to is not None
    params = list_records_params(set_spec, None if year_from is None else f"{year_from:04d}-01-01")
    clock = asyncio.get_running_loop()
    deadline = clock.time() + budget_seconds
    matches: list[DAOPaper] = []
    tally = Tally()
    token: str | None = None
    pages = 0
    while True:
        try:
            async with asyncio.timeout_at(deadline):
                r = await client.get(url, params=params, headers=headers, timeout=timeout)
        except TimeoutError:
            break
        r.raise_for_status()
        page = read_page(r.text, service)
        pages += 1
        for record in tally.add(page, token):
            paper = None if is_deleted(record) else to_paper(record)
            if paper is not None and in_years(paper.year, year_from, year_to):
                matches.append(paper)
        log.info("%s page=%d matches=%d token=%s", service, pages, len(matches), bool(page.token))
        if not page.token and tally.complete:
            found = matches[:max_results]
            if len(found) < len(matches):
                for paper in found:
                    paper.verification_note = (
                        f"{len(found)} of {len(matches)} matches, in no particular order; the others are missing here. "
                        f"{SEE_THE_REST}"
                    )
            return found
        if (
            not page.token
            or page.token == token
            or len(matches) >= max_results
            or clock.time() > deadline
            or (not by_year and pages >= max_pages)
        ):
            break
        token = page.token
        params = next_page_params(token)

    extent = f"{service}: only {tally.extent} were searched"
    if not matches:
        raise IncompleteSearchError(f"{extent}, without a match. The rest was not read; this is not an empty result.")
    for paper in matches:
        paper.verification_note = f"{extent}; there may be more matches."
    return matches[:max_results]
