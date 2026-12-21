"""OpenEdition adapter — OAI-PMH backend.

Source
------
OpenEdition is France's main SSH (social sciences and humanities) publishing
platform. It aggregates:
- **OpenEdition Journals** — ~600 peer-reviewed journals in humanities, social
  sciences, theology, Orientalism, archaeology, ancient history (incl.
  Revue des études anciennes, Syria, Yod, …).
- **OpenEdition Books** — monographs from French university presses.
- **Hypotheses** — research blogs (``blogs`` set).
- **Calenda** — events calendar (``events`` set — not useful for literature
  search).

OAI-PMH endpoint
----------------
``https://metadata.openedition.org/oai``  (v2, live since late 2024; CC0
metadata licence)

Records use Dublin Core (``oai_dc``). Key observations from live probing
(2026-05-18):

- ``dc:identifier`` carries the DOI as a full ``https://doi.org/10.4000/…``
  URL, plus the Handle URL (``https://hdl.handle.net/20.500.13089/…``), plus
  the OpenEdition landing URL (``https://journals.openedition.org/…``).
- Header ``<identifier>`` is the Handle path (``20.500.13089/lr42``) without
  scheme prefix.
- ``dc:date`` may contain multiple values: a bare year (``"2019"``) and an
  ``info:eu-repo/date/publication/…`` URI — only bare-date values are parsed.
- ``dc:language`` uses ISO 639-1 two-letter codes (``fr``, ``en``) directly.
- ``dc:description`` and ``dc:subject`` carry ``xml:lang`` attributes; all
  text values are merged for keyword matching.
- ``dc:relation`` holds ISSN refs and related-record handles — not used for
  citation building.
- Full-text access is HTML (no PDF in dc:identifier); the landing URL is the
  primary access point.

Sets
----
- ``journals`` (default) — journal articles, most useful for academic search.
- ``books``               — book chapters and monographs.
- ``all``                 — both journals and books (no set filter).
- ``blogs``               — Hypotheses blog posts (avoid for literature search).
- ``journals:<name>``     — a single journal.

OAI-PMH cannot search. Single journals (about 1000 records, 10 s to read) are
kept in a local index, see ``utils/oai_index.py``, and searched completely. The
``journals`` set has about 436,000 records in no useful order (December 2026);
reading them would take over an hour, so searches in it see only a small part:
three pages of 100, or what fits into 40 seconds when a year is given. Crossref
(prefix 10.4000) has the same articles and a keyword search, but no substitute:
it found 16 of the 41 *Syria* articles matching "palmyre".

Every word of the query must occur in title, abstract, subjects or authors.
"""

from __future__ import annotations

import logging
import re
import time
import xml.etree.ElementTree as ET

import httpx
from mcp.server.mcpserver import MCPServer

from ..errors import PaperSearchError
from ..inline_citation import build_inline_citation
from ..models import Audit, DAOPaper, Identifiers, PublicationStatus
from ..utils.contact import CONTACT_EMAIL
from ..utils.doi import normalize_doi
from ..utils.oai import harvest
from ..utils.oai_index import ListTooLongError, OaiList, search_index

log = logging.getLogger(__name__)

OPENEDITION_OAI = "https://metadata.openedition.org/oai"
_SERVICE = "OpenEdition OAI-PMH"
HTTP_TIMEOUT = 30.0

_USER_AGENT = f"dao-paper-search-mcp/0.1 (+https://github.com/leiverkus/dao-paper-search-mcp; mailto:{CONTACT_EMAIL})"
_HEADERS = {"User-Agent": _USER_AGENT, "Accept": "application/xml"}

_MAX_PAGES = 3
_BUDGET_SECONDS = 40.0

# Larger sets (some publishers' books) are read in part, like ``journals``.
_MAX_INDEXED = 20_000

_NS = {
    "oai": "http://www.openarchives.org/OAI/2.0/",
    "oai_dc": "http://www.openarchives.org/OAI/2.0/oai_dc/",
    "dc": "http://purl.org/dc/elements/1.1/",
}

# Friendly set names → OAI setSpec. ``None`` means no set filter.
_SETS: dict[str, str | None] = {
    "journals": "journals",
    "books": "books",
    "all": None,
    "blogs": "blogs",
    "events": "events",
}
_DEFAULT_SET = "journals"

# DOI URL patterns: OpenEdition always emits the full https://doi.org/ form.
_DOI_URL_RE = re.compile(r"https?://(?:dx\.)?doi\.org/(.+)", re.IGNORECASE)

# OpenEdition landing URL domains.
_OPENEDITION_DOMAINS = (
    "journals.openedition.org",
    "books.openedition.org",
    "hypotheses.org",
    "calenda.org",
    "openedition.org",
)


def _resolve_set_specs(collection: str | None) -> list[str | None]:
    """Map a user-facing collection name, or several with commas, to OAI setSpecs.

    ``None`` or empty → default (journals). ``"all"`` → no set filter.
    Unknown names are passed through unchanged.
    """
    names = [name.strip().lower() for name in (collection or "").split(",") if name.strip()]
    return [_SETS.get(name, name) for name in names or [_DEFAULT_SET]]


def _classify_identifiers(
    identifier_texts: list[str],
) -> tuple[str | None, str | None]:
    """Sort ``dc:identifier`` values into (doi, landing_url).

    OpenEdition records carry:
    - ``https://doi.org/10.4000/…``           — DOI URL (priority)
    - ``https://hdl.handle.net/20.500.13089/…``— Handle URL
    - ``https://journals.openedition.org/…``   — landing URL

    Info URIs (``info:eu-repo/…``) are skipped.
    DOI takes priority over landing; Handle is used as landing fallback.
    """
    doi: str | None = None
    openedition_landing: str | None = None
    handle_landing: str | None = None

    for text in identifier_texts:
        s = text.strip()
        if not s or s.startswith("info:") or s.startswith("urn:"):
            continue

        if _DOI_URL_RE.match(s):
            d = normalize_doi(s)
            if d and doi is None:
                doi = d
            continue

        if s.startswith("https://hdl.handle.net/"):
            if handle_landing is None:
                handle_landing = s
            continue

        if s.startswith(("http://", "https://")):
            if any(d in s for d in _OPENEDITION_DOMAINS):
                if openedition_landing is None:
                    openedition_landing = s
                continue

    landing = openedition_landing or handle_landing
    return doi, landing


def _extract_year(date_texts: list[str]) -> int | None:
    """Extract the publication year from a list of ``dc:date`` values.

    OpenEdition emits both a bare year (``"2019"``) and an info URI
    (``"info:eu-repo/date/publication/2019-12-08"``). We prefer the bare
    form; info URIs are a fallback.
    """
    bare: int | None = None
    info_year: int | None = None
    for text in date_texts:
        s = text.strip()
        if not s:
            continue
        if s.startswith("info:eu-repo/date/"):
            # info:eu-repo/date/publication/YYYY-MM-DD
            m = re.search(r"/(\d{4})", s)
            if m and info_year is None:
                try:
                    info_year = int(m.group(1))
                except ValueError:
                    pass
        elif re.fullmatch(r"\d{4}", s):
            bare = int(s)
        elif len(s) >= 4 and s[:4].isdigit():
            try:
                y = int(s[:4])
                if bare is None:
                    bare = y
            except ValueError:
                pass
    return bare if bare is not None else info_year


def _extract_texts(elements: list[ET.Element]) -> list[str]:
    """Return non-empty text content from a list of elements."""
    return [(e.text or "").strip() for e in elements if e is not None and e.text and e.text.strip()]


def _query_tokens(query: str) -> list[str]:
    return [t for t in re.split(r"\s+", query.strip().lower()) if t]


def _record_matches(
    tokens: list[str],
    title: str,
    description: str,
    subjects: list[str],
    authors: list[str],
) -> bool:
    if not tokens:
        return True
    haystack = " ".join([title, description, " ".join(subjects), " ".join(authors)]).lower()
    return all(tok in haystack for tok in tokens)


def _record_to_paper(record: ET.Element, tokens: list[str]) -> DAOPaper | None:
    """Convert one OAI record to a ``DAOPaper`` if keyword-matched."""
    metadata = record.find("oai:metadata", _NS)
    if metadata is None:
        return None
    dc = metadata.find("oai_dc:dc", _NS)
    if dc is None:
        return None

    title_el = dc.find("dc:title", _NS)
    title = (title_el.text or "").strip() if title_el is not None and title_el.text else ""
    if not title:
        title = "(untitled)"

    creators = _extract_texts(dc.findall("dc:creator", _NS))

    # Abstract: all dc:description values (multilingual); merge for matching,
    # keep only the first for the DAOPaper abstract field.
    description_texts = _extract_texts(dc.findall("dc:description", _NS))
    description_merged = " ".join(description_texts)
    abstract = description_texts[0] if description_texts else None

    subjects = _extract_texts(dc.findall("dc:subject", _NS))

    if not _record_matches(tokens, title, description_merged, subjects, creators):
        return None

    date_texts = _extract_texts(dc.findall("dc:date", _NS))
    year = _extract_year(date_texts)

    identifier_texts = _extract_texts(dc.findall("dc:identifier", _NS))
    doi, landing_url = _classify_identifiers(identifier_texts)

    # Build doi_or_id: DOI > header handle > fallback
    if doi:
        doi_or_id = doi
    else:
        header = record.find("oai:header/oai:identifier", _NS)
        handle = (header.text or "").strip() if header is not None and header.text else ""
        doi_or_id = f"openedition:{handle}" if handle else "openedition:(unknown)"

    if landing_url is None and doi is None:
        return None

    lang_el = dc.find("dc:language", _NS)
    language = (lang_el.text or "und").strip() if lang_el is not None and lang_el.text else "und"

    # Determine publication status from dc:type
    type_texts = _extract_texts(dc.findall("dc:type", _NS))
    status = PublicationStatus.PUBLISHED
    if any("preprint" in t.lower() for t in type_texts):
        status = PublicationStatus.PREPRINT

    identifiers = Identifiers(doi=doi)
    audit = Audit(primary_source=True, aggregator=False, warn_marker=False)
    inline_citation = build_inline_citation(
        authors=creators,
        year=year,
        pages=None,
        title=title,
        identifiers=identifiers,
        landing_page_url=landing_url,
        open_access_url=None,
        audit=audit,
        venue=None,
    )

    return DAOPaper(
        title=title,
        authors=creators,
        year=year,
        doi_or_id=doi_or_id,
        source="openedition",
        open_access_url=None,
        landing_page_url=landing_url,  # type: ignore[arg-type]
        language=language,
        abstract=abstract,
        publication_status=status,
        identifiers=identifiers,
        audit=audit,
        inline_citation=inline_citation,
    )


async def search_openedition_impl(
    query: str,
    max_results: int = 10,
    collection: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
) -> list[DAOPaper]:
    """Search single journals in the local index, or a part of a larger set."""
    began = time.monotonic()
    set_specs = _resolve_set_specs(collection)
    tokens = _query_tokens(query)
    log.info("openedition.search query=%r tokens=%s sets=%s years=%s-%s", query, tokens, set_specs, year_from, year_to)

    if all(spec and ":" in spec for spec in set_specs):
        lists = [
            OaiList(_SERVICE, OPENEDITION_OAI, _HEADERS, spec, HTTP_TIMEOUT, max_records=_MAX_INDEXED)
            for spec in set_specs
        ]
        try:
            return await search_index(
                lists,
                lambda record, _: _record_to_paper(record, tokens),
                max_results=max_results,
                year_from=year_from,
                year_to=year_to,
            )
        except ListTooLongError:
            if len(set_specs) > 1:
                raise
    elif len(set_specs) > 1:
        raise PaperSearchError("Only single journals can be combined, e.g. 'journals:syria,journals:rhr'.")

    async with httpx.AsyncClient() as client:
        return await harvest(
            client,
            OPENEDITION_OAI,
            lambda record: _record_to_paper(record, tokens),
            service=_SERVICE,
            headers=_HEADERS,
            timeout=HTTP_TIMEOUT,
            set_spec=set_specs[0],
            max_results=max_results,
            year_from=year_from,
            year_to=year_to,
            max_pages=_MAX_PAGES,
            budget_seconds=_BUDGET_SECONDS - (time.monotonic() - began),
        )


def register(mcp: MCPServer) -> None:
    """Register the ``search_openedition`` tool."""

    @mcp.tool()
    async def search_openedition(
        query: str,
        max_results: int = 10,
        collection: str = "journals",
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[DAOPaper]:
        """Search OpenEdition — France's main SSH (social sciences and
        humanities) open-access platform. Covers ~600 peer-reviewed journals
        and thousands of books, including key titles for ancient Near East,
        Levantine archaeology, biblical studies, Egyptology, and classical
        studies: *Syria*, *Revue des études anciennes*, *Yod*, *Revue de
        l'histoire des religions*, and many more.
        Primarily French- and English-language content.

        Searches the metadata (title, abstract, subjects, authors), not the
        full texts.

        **Name the journals to search them completely**, e.g.
        ``collection="journals:syria"`` or, for several,
        ``"journals:syria,journals:rhr"``. They are searched in a local
        index, newest publications first; an empty list means that no record
        matches. If there are more matches than ``max_results``, the older
        ones are left out, and ``verification_note`` gives the number of all
        matches. The index of a journal is built with its first search, which
        usually takes about 10 seconds. If it takes longer, the tool reports
        an error that says when to repeat the search. The index is updated
        once a day. If that fails, ``verification_note`` gives its date.

        **``"journals"``, ``"books"`` and ``"all"`` are searched only in
        part**, because the server offers neither keyword nor year search:
        300 records without a year, with a year as many as can be read in 40
        seconds (a few thousand), out of about 436,000 in ``"journals"``.
        ``verification_note`` says how many. If nothing matched, the tool
        reports an error instead of an empty list. ``search_crossref`` can
        find further articles by their title.

        Citation rendering (Schema v2): copy ``inline_citation.markdown``
        verbatim for in-text citations; copy
        ``inline_citation.authoritative_bibliography_line`` verbatim for the
        reference list.

        Args:
            query: free-text keywords, AND-matched against title + abstract +
                subjects + authors.
            max_results: 1–50.
            collection: ``"journals:<name>"``, with the name from the
                journal's URL (``journals.openedition.org/<name>``); several
                with commas. Or ``"journals"`` (default) | ``"books"`` |
                ``"all"`` (no set filter). ``"blogs"``/``"events"`` are also
                accepted but rarely useful for academic literature.
            year_from: lower bound publication year, inclusive. Records
                without a year are left out when a year is given.
            year_to: upper bound publication year, inclusive.
        """
        return await search_openedition_impl(
            query=query,
            max_results=max_results,
            collection=collection,
            year_from=year_from,
            year_to=year_to,
        )
