"""IAA Publications adapter — OAI-PMH backend.

Why OAI-PMH (rewrite of 2026-05-15)
-----------------------------------
The original MVP scraped ``/do/search/`` and detected JS-only rendering
via the empty-``#results-list`` tripwire. The reverse-engineered Solr
endpoint (``/do/search/results/json``) was found to be a stale 2019
artefact — BePress migrated the route without updating the JS bundle.

Sondierung 2026-05-15 (see ``docs/2026-05-15-iaa-solr-probe.md``)
discovered that **OAI-PMH at ``/do/oai/`` works perfectly**:
``Identify`` / ``ListSets`` / ``ListMetadataFormats`` / ``ListRecords``
all respond cleanly, 100 records per page with resumption tokens,
earliest datestamp 2000-01-19, full Dublin Core metadata. And IAA
**does register DOIs** (DataCite prefix ``10.70967/``) — they're
embedded in ``dc:identifier`` as ``info:doi/...``.

So this adapter:

1. Calls ``verb=ListRecords&metadataPrefix=oai_dc`` with required
   ``set=`` (collection filter) and optional ``from=`` (see
   ``utils/oai.py`` on years). The set filter is required in practice because the
   no-set path on the IAA OAI server takes 30+ s per page, exceeding
   typical MCP tool-call timeouts. We default to ``publication:atiqot``
   when no collection is provided; ``collection="all"`` opts in to the
   slow whole-archive scan.
2. Paginates via ``resumptionToken``, up to 3 pages (~300 records), or
   for 40 s when a year is given. Matches found until then are returned;
   none at all in the requested years is an error, not an empty list.
3. Parses Dublin Core XML into ``DAOPaper``.
4. Filters client-side: every query token must appear in title +
   description + subject + authors. AND-of-tokens, case-insensitive.
5. Returns up to ``max_results`` matches.

Publication years
-----------------
For ʿAtiqot and Cornerstone ``dc:date`` is the day an article was uploaded to
the portal, or a broken value (1905). Of 1437 ʿAtiqot records only 217 carried
the right year (December 2026), and no other metadata format has it. The
portal's volume list ("Volume 45 (2004)") does, so the year is looked up there
by the volume in the article URL. The other series have correct dates.

No more ``IAAUnavailableError``; the MVP-incomplete asterisk is gone.

Stable, documented protocol (OAI-PMH 2.0, 2002); no HTML brittleness;
DOIs surface directly. The dedicated full-text Solr search would still
be nicer, but it's not on offer and OAI-PMH is a structurally cleaner
substitute.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET

import httpx
from mcp.server.mcpserver import MCPServer

from ..errors import UpstreamError
from ..inline_citation import build_inline_citation
from ..models import Audit, DAOPaper, Identifiers, PublicationStatus, Venue
from ..utils.contact import CONTACT_EMAIL
from ..utils.doi import normalize_doi
from ..utils.oai import harvest, raise_for_oai_error

log = logging.getLogger(__name__)

IAA_OAI = "https://publications.iaa.org.il/do/oai/"
IAA_VOLUMES = "https://publications.iaa.org.il/{series}/all_issues.html"

# Per-request timeout. Atiqot+year-filter queries empirically take
# 17-25 s on the live OAI server (probed 2026-05-15), so the per-call
# ceiling has to sit above that. 30 s is the same as before v0.6.1 —
# the v0.6.1 fix is the wall-clock budget below, not a tighter timeout.
HTTP_TIMEOUT = 30.0

_USER_AGENT = f"dao-paper-search-mcp/0.6 (+https://github.com/leiverkus/dao-paper-search-mcp; mailto:{CONTACT_EMAIL})"

# Page cap for searches without a year. With a year only the wall-clock
# budget below applies, see ``utils/oai.py``.
_MAX_PAGES = 3

# Overall budget per call. When elapsed time crosses this line we stop
# paginating and return whatever matches we have, with a warning
# logged. Sized to stay inside typical 60 s MCP-tool-call timeouts
# while still allowing one full slow page round-trip (~25 s) plus
# headroom for a second page or parsing.
_BUDGET_SECONDS = 40.0

# Default set when callers don't specify a collection. Atiqot is IAA's
# primary peer-reviewed journal and the OAI server returns its first
# page in ~5-8 s — the no-set ListRecords path is ~30+ s per page and
# unusable inside MCP timeouts. To search the entire archive, pass
# ``collection="all"``.
_DEFAULT_COLLECTION = "atiqot"

# Friendly collection names → OAI setSpec. Pass-through is also
# accepted for sets we haven't catalogued here yet.
_COLLECTIONS: dict[str, str] = {
    "atiqot": "publication:atiqot",
    "ha-esi": "publication:ha-esi",
    "ha-esi-bilingual": "publication:ha_esi_bilingual_series",
    "ha-hebrew": "publication:ha_hebrew_series",
    "esi-english": "publication:esi_english_series",
    "iaa-books": "publication:iaabookseries",
    "favissa": "publication:favissa",
    "cornerstone": "publication:cornerstone",
}

# Series whose ``dc:date`` is not the publication year (see module docstring).
_SERIES_WITHOUT_YEAR = ("atiqot", "cornerstone")

# ``<a href=".../atiqot/vol45/iss1/">Volume 45 (2004)</a>`` on all_issues.html
_VOLUME_YEAR_RE = re.compile(r"/(\w+)/vol(\w+)/[^\"]*\"[^>]*>\s*Volume [^<]*\((\d{4})\)")

# (series slug, volume) → publication year
VolumeYears = dict[tuple[str, str], int]

# Atom / Dublin Core namespaces. We pass these to findall().
_NS = {
    "oai": "http://www.openarchives.org/OAI/2.0/",
    "oai_dc": "http://www.openarchives.org/OAI/2.0/oai_dc/",
    "dc": "http://purl.org/dc/elements/1.1/",
}


def _resolve_set_spec(collection: str | None) -> str | None:
    """Translate a user-facing collection name to an OAI setSpec.

    Default behaviour (``collection=None``) maps to Atiqot — the IAA's
    primary peer-reviewed journal — because the no-set ListRecords
    path takes 30+ s per page on the live OAI server, which doesn't
    fit inside MCP tool-call timeouts. To explicitly query the entire
    archive (slow but possible), pass ``collection="all"``.

    Friendly names from ``_COLLECTIONS`` are mapped; any other string
    is passed through, with ``publication:`` prepended if missing — so
    callers can use either ``"atiqot"`` or ``"publication:atiqot"``.
    """
    if collection is None:
        # Default safety net — avoid the slow no-filter path.
        return _COLLECTIONS[_DEFAULT_COLLECTION]
    s = collection.strip()
    if not s:
        return _COLLECTIONS[_DEFAULT_COLLECTION]
    if s == "all":
        # Explicit opt-in to the slow whole-archive scan.
        return None
    if s in _COLLECTIONS:
        return _COLLECTIONS[s]
    return s if s.startswith("publication:") else f"publication:{s}"


def _detect_language(text: str) -> str:
    """Hebrew if Hebrew code points present, English if Latin letters,
    'und' otherwise. Mirrors the old adapter's heuristic — IAA never
    surfaces a structured language field via OAI-DC."""
    if any("֐" <= ch <= "׿" for ch in text):
        return "he"
    if re.search(r"[A-Za-z]{4,}", text):
        return "en"
    return "und"


def _classify_identifiers(identifier_texts: list[str]) -> tuple[str | None, str | None, str | None]:
    """Sort a record's ``dc:identifier`` values into (doi, landing, pdf).

    BePress emits up to three identifier strings per record: a DC
    landing URL, a ``info:doi/...`` URI, and a viewable-content PDF
    URL. None are guaranteed.
    """
    doi: str | None = None
    landing: str | None = None
    pdf: str | None = None
    for text in identifier_texts:
        s = text.strip()
        if not s:
            continue
        if s.startswith("info:doi/") or s.lower().startswith("doi:"):
            d = normalize_doi(s)
            if d:
                doi = d
        elif s.lower().endswith(".pdf") or "/viewcontent" in s.lower():
            pdf = s
        elif s.startswith(("http://", "https://")):
            # First non-PDF http URL wins as the landing page.
            if landing is None:
                landing = s
    return doi, landing, pdf


def _pub_id_from_landing(landing_url: str | None) -> str | None:
    """``https://publications.iaa.org.il/atiqot/vol112/iss1/1`` →
    ``atiqot/vol112/iss1/1``. Anything off-domain returns None."""
    if not landing_url:
        return None
    prefix = "https://publications.iaa.org.il/"
    if landing_url.startswith(prefix):
        return landing_url[len(prefix) :].rstrip("/") or None
    return None


# Series-slug → human-readable journal/series title used by the
# bibliography line renderer. IAA's OAI feed exposes the series only
# through the publication path; everything else (volume, issue) is in
# the same path segments.
_IAA_SERIES_TITLES = {
    "atiqot": "‘Atiqot",
    "ha_esi_bilingual_series": "Hadashot Arkheologiyot – ESI",
    "ha_hebrew_series": "חדשות ארכיאולוגיות",
    "esi_english_series": "Excavations and Surveys in Israel",
    "iaabookseries": "IAA Reports",
}

_IAA_VOL_ISS_RE = re.compile(r"vol(?P<vol>[A-Za-z0-9]+)(?:/iss(?P<iss>[A-Za-z0-9]+))?")


def _build_venue(landing_url: str | None) -> Venue | None:
    """Derive Venue from the IAA landing URL.

    Example: ``atiqot/vol112/iss1/1`` → name="‘Atiqot", volume="112",
    issue="1". IAA articles do not expose page numbers structurally —
    the OAI record carries only Dublin Core, where pagination is
    inconsistent at best.
    """
    pub_id = _pub_id_from_landing(landing_url)
    if not pub_id:
        return None
    parts = pub_id.split("/", 1)
    slug = parts[0]
    name = _IAA_SERIES_TITLES.get(slug)
    volume: str | None = None
    issue: str | None = None
    if len(parts) > 1:
        m = _IAA_VOL_ISS_RE.search(parts[1])
        if m:
            volume = m.group("vol")
            issue = m.group("iss")
    if not any((name, volume, issue)):
        return None
    return Venue(name=name, volume=volume, issue=issue)


def _extract_year(date_text: str | None) -> int | None:
    """``2024-11-26T10:12:05Z`` → 2024. Also tolerates bare YYYY."""
    if not date_text:
        return None
    s = date_text.strip()
    if len(s) >= 4 and s[:4].isdigit():
        try:
            return int(s[:4])
        except ValueError:
            return None
    return None


async def _fetch_volume_years(c: httpx.AsyncClient, set_spec: str | None, headers: dict[str, str]) -> VolumeYears:
    """Read the publication years of the volumes a search in ``set_spec`` can return."""
    years: VolumeYears = {}
    for series in _SERIES_WITHOUT_YEAR:
        if set_spec not in (None, f"publication:{series}"):
            continue
        r = await c.get(
            IAA_VOLUMES.format(series=series),
            headers={**headers, "Accept": "text/html"},
            timeout=HTTP_TIMEOUT,
        )
        r.raise_for_status()
        found = {(slug, vol): int(year) for slug, vol, year in _VOLUME_YEAR_RE.findall(r.text) if slug == series}
        if not found:
            raise UpstreamError(f"The IAA volume list for {series} could not be read; publication years are unknown.")
        years.update(found)
    return years


def _publication_year(date_text: str | None, landing_url: str | None, volume_years: VolumeYears) -> int | None:
    """Year from the volume list where ``dc:date`` is unusable, else from ``dc:date``.

    A volume missing from the list yields ``None``, never the upload year.
    """
    series = (_pub_id_from_landing(landing_url) or "").split("/", 1)[0]
    if series not in _SERIES_WITHOUT_YEAR:
        return _extract_year(date_text)
    venue = _build_venue(landing_url)
    return volume_years.get((series, venue.volume)) if venue and venue.volume else None


def _query_tokens(query: str) -> list[str]:
    """Split a search query into lowercase tokens for AND filtering."""
    return [t for t in re.split(r"\s+", query.strip().lower()) if t]


def _record_matches(
    tokens: list[str],
    title: str,
    description: str,
    subjects: list[str],
    authors: list[str],
) -> bool:
    """True when every token appears in title / description / subjects / authors.

    Authors are included to support author-name queries (``"Cohen
    Negev"`` should match a record where Cohen is an author and Negev
    is in the subject). Empty token list = match everything.
    """
    if not tokens:
        return True
    haystack = " ".join([title, description, " ".join(subjects), " ".join(authors)]).lower()
    return all(tok in haystack for tok in tokens)


def _record_to_paper(record: ET.Element, tokens: list[str], volume_years: VolumeYears) -> DAOPaper | None:
    """Convert one ``<record>`` to a ``DAOPaper`` if it passes the keyword filter."""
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

    creators = [
        (e.text or "").strip() for e in dc.findall("dc:creator", _NS) if e is not None and e.text and e.text.strip()
    ]

    description_el = dc.find("dc:description", _NS)
    description = (description_el.text or "").strip() if description_el is not None and description_el.text else ""

    subjects = [
        (e.text or "").strip() for e in dc.findall("dc:subject", _NS) if e is not None and e.text and e.text.strip()
    ]

    # Keyword filter early — drop non-matching records before allocating.
    if not _record_matches(tokens, title, description, subjects, creators):
        return None

    identifier_texts = [(e.text or "") for e in dc.findall("dc:identifier", _NS) if e is not None and e.text]
    doi, landing_url, pdf_url = _classify_identifiers(identifier_texts)
    iaa_pub_id = _pub_id_from_landing(landing_url)
    year = _publication_year(dc.findtext("dc:date", None, _NS), landing_url, volume_years)

    # Pick the canonical legacy ``doi_or_id`` and landing for the
    # DAOPaper. DOI > IAA-path > OAI header identifier (last resort).
    if doi:
        doi_or_id = doi
        if not landing_url:
            landing_url = f"https://doi.org/{doi}"
    elif iaa_pub_id:
        doi_or_id = f"iaa:{iaa_pub_id}"
    else:
        # Fall back to the OAI record identifier (e.g. atiqot-1041)
        header = record.find("oai:header/oai:identifier", _NS)
        oai_id = (header.text or "").strip() if header is not None and header.text else ""
        doi_or_id = f"iaa:{oai_id}" if oai_id else "iaa:(unknown)"

    if landing_url is None:
        # No anchor at all — drop, same drop-not-fake policy as other
        # cross-platform adapters.
        return None

    language = _detect_language(f"{title} {description}")

    identifiers = Identifiers(doi=doi, iaa_pub_id=iaa_pub_id)
    audit = Audit(primary_source=True, aggregator=False, warn_marker=False)
    inline_citation = build_inline_citation(
        authors=creators,
        year=year,
        pages=None,
        title=title,
        identifiers=identifiers,
        landing_page_url=landing_url,
        open_access_url=pdf_url,
        audit=audit,
        venue=_build_venue(landing_url),
    )

    return DAOPaper(
        title=title,
        authors=creators,
        year=year,
        doi_or_id=doi_or_id,
        source="iaa",
        open_access_url=pdf_url,  # type: ignore[arg-type]
        landing_page_url=landing_url,  # type: ignore[arg-type]
        language=language,
        abstract=description or None,
        publication_status=PublicationStatus.PUBLISHED,
        identifiers=identifiers,
        audit=audit,
        inline_citation=inline_citation,
    )


def _parse_page(
    xml_text: str,
    tokens: list[str],
    volume_years: VolumeYears,
) -> tuple[list[DAOPaper], str | None]:
    """Parse one OAI-PMH response page.

    Returns ``(matches_on_this_page, resumption_token)``. ``token`` is
    ``None`` when the list is exhausted (or absent in the response).
    """
    root = ET.fromstring(xml_text)
    raise_for_oai_error(root, "IAA OAI-PMH")
    matches: list[DAOPaper] = []
    list_records = root.find("oai:ListRecords", _NS)
    if list_records is None:
        return matches, None
    for record in list_records.findall("oai:record", _NS):
        # Skip deleted records — header has status="deleted" attribute.
        header = record.find("oai:header", _NS)
        if header is not None and header.get("status") == "deleted":
            continue
        paper = _record_to_paper(record, tokens, volume_years)
        if paper is not None:
            matches.append(paper)
    token_el = list_records.find("oai:resumptionToken", _NS)
    token = None
    if token_el is not None and token_el.text and token_el.text.strip():
        token = token_el.text.strip()
    return matches, token


async def search_iaa_impl(
    query: str,
    max_results: int = 10,
    collection: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
    *,
    client: httpx.AsyncClient | None = None,
) -> list[DAOPaper]:
    """Search IAA Publications via OAI-PMH.

    ``client`` is injectable for tests. Paginates via resumption tokens
    until ``max_results`` matches accumulated or the safety page cap
    is hit.
    """
    set_spec = _resolve_set_spec(collection)
    tokens = _query_tokens(query)
    log.info(
        "iaa.search query=%r tokens=%s set=%s years=%s-%s",
        query,
        tokens,
        set_spec,
        year_from,
        year_to,
    )

    headers = {"User-Agent": _USER_AGENT, "Accept": "application/xml"}

    async def _run(c: httpx.AsyncClient) -> list[DAOPaper]:
        volume_years = await _fetch_volume_years(c, set_spec, headers)
        return await harvest(
            c,
            IAA_OAI,
            lambda xml: _parse_page(xml, tokens, volume_years),
            service="IAA OAI-PMH",
            headers=headers,
            timeout=HTTP_TIMEOUT,
            set_spec=set_spec,
            max_results=max_results,
            year_from=year_from,
            year_to=year_to,
            max_pages=_MAX_PAGES,
            budget_seconds=_BUDGET_SECONDS,
        )

    if client is not None:
        return await _run(client)
    async with httpx.AsyncClient() as c:
        return await _run(c)


def register(mcp: MCPServer) -> None:
    """Register the ``search_iaa`` tool."""

    @mcp.tool()
    async def search_iaa(
        query: str,
        max_results: int = 10,
        collection: str | None = None,
        year_from: int | None = None,
        year_to: int | None = None,
    ) -> list[DAOPaper]:
        """Search IAA Publications — Israel Antiquities Authority's open
        access portal: ʿAtiqot, Hadashot Arkheologiyot (HA-ESI), IAA
        Reports, Cornerstone, ESI English Series, Favissa, IAA Book
        Series. Primary source for Israeli excavation grey literature
        in Hebrew + English, with DOIs (DataCite prefix 10.70967/) from
        2000 onwards.

        Backend: OAI-PMH (``/do/oai/``). Server-side filtering by
        collection; client-side year filtering and AND-of-tokens keyword
        matching against title + description + subject + authors. The
        underlying Solr full-text search is not exposed publicly.

        **Results can be incomplete.** Records are read in sequence, by
        date of upload. Without a year only the first 300 are read. With a
        year, reading goes on for up to 40 s; ʿAtiqot (about 1400 records,
        75 s) cannot be read completely in that time, so matches may be
        missing. If nothing in the requested years matched by then, the
        tool reports an error instead of an empty list.

        Performance note: the OAI server is slow when no set filter is
        applied (~30 s per page of 100 records). The adapter therefore
        defaults to ``collection="atiqot"`` (the IAA's primary journal,
        ~5 s per page) when no collection is specified. To search the
        entire archive, pass ``collection="all"`` explicitly. That reads
        only a few pages in 40 s, so searching the collections one by
        one finds more.

        Citation rendering (Schema v2): each returned ``DAOPaper``
        carries an ``inline_citation`` block. Copy
        ``inline_citation.markdown`` verbatim for in-text citations —
        do not reformat. For the bibliography / reference-list section
        copy ``inline_citation.authoritative_bibliography_line``
        verbatim; if it is ``None`` (venue metadata incomplete) fall
        back to Author-Year + URL/DOI rather than reconstructing the
        reference line from training knowledge.

        Args:
            query: free-text query. Tokens are AND-matched against
                title + description + subject + author fields. Use a
                handful of keywords; complex Lucene operators are not
                supported here.
            max_results: 1-50.
            collection: collection filter. Defaults to ``"atiqot"``
                for performance reasons (see Performance note above).
                Other friendly names: ``"ha-esi"`` | ``"ha-hebrew"`` |
                ``"esi-english"`` | ``"iaa-books"`` | ``"favissa"`` |
                ``"cornerstone"`` | ``"ha-esi-bilingual"``. Pass
                ``"all"`` for whole-archive scans (slow, see above). Raw OAI setSpec (``"publication:xxx"``)
                also accepted.
            year_from: lower bound publication year, inclusive. Records
                without a year are left out when a year is given.
            year_to: upper bound publication year, inclusive.
        """
        return await search_iaa_impl(
            query=query,
            max_results=max_results,
            collection=collection,
            year_from=year_from,
            year_to=year_to,
        )
