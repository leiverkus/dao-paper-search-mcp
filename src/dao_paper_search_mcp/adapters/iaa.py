"""IAA Publications adapter — OAI-PMH backend.

The portal's own full-text search is not open to clients (see
``docs/2026-05-15-iaa-solr-probe.md``), but its OAI-PMH server at ``/do/oai/``
delivers all records as Dublin Core, with DOIs as ``info:doi/...``.

OAI-PMH cannot search, so the records are kept in a local index, see
``utils/oai_index.py``, and filtered there: every word of the query must occur
in title, description, subjects or authors. Each series is one OAI set and one
list in the index. Requests without a set take over 30 s per page, so the whole
portal is read set by set (about 2400 records in 10 seconds to 3 minutes,
December 2026). The book series contains the records of four other series; the
index returns them once. The server does not report deleted records.

Publication years
-----------------
For ʿAtiqot and Cornerstone ``dc:date`` is the day an article was uploaded to
the portal, or a broken value (1905). Of 1437 ʿAtiqot records only 217 carried
the right year (December 2026), and no other metadata format has it. Qadum has
the day of online publication, for volume 1 (2025) partly in 2024. The portal's
volume lists ("Volume 45 (2004)") have the year, so it is looked up there by
the volume in the article URL. The other series have correct dates.
"""

from __future__ import annotations

import logging
import re
import xml.etree.ElementTree as ET
from functools import partial

import httpx
from mcp.server.mcpserver import MCPServer

from ..errors import UpstreamError
from ..inline_citation import build_inline_citation
from ..models import Audit, DAOPaper, Identifiers, PublicationStatus, Venue
from ..utils.contact import CONTACT_EMAIL
from ..utils.doi import normalize_doi
from ..utils.oai_index import OaiList, search_index

log = logging.getLogger(__name__)

IAA_OAI = "https://publications.iaa.org.il/do/oai/"
IAA_VOLUMES = "https://publications.iaa.org.il/{series}/all_issues.html"

# A page takes 1 to 8 s, occasionally up to 25 s.
HTTP_TIMEOUT = 30.0

_USER_AGENT = f"dao-paper-search-mcp/0.6 (+https://github.com/leiverkus/dao-paper-search-mcp; mailto:{CONTACT_EMAIL})"
_HEADERS = {"User-Agent": _USER_AGENT, "Accept": "application/xml"}

# Friendly collection names → OAI setSpec. Pass-through is also
# accepted for sets we haven't catalogued here yet.
_COLLECTIONS: dict[str, str] = {
    "atiqot": "publication:atiqot",
    "ha-esi": "publication:ha-esi",
    "ha-esi-bilingual": "publication:ha_esi_bilingual_series",
    "ha-hebrew": "publication:ha_hebrew_series",
    "esi-english": "publication:esi_english_series",
    "iaa-books": "publication:iaabookseries",
    "iaa-reports": "publication:iaareports",
    "favissa": "publication:favissa",
    "cornerstone": "publication:cornerstone",
    "qadum": "publication:qadum",
}

# Series whose ``dc:date`` is not the publication year (see module docstring).
_SERIES_WITHOUT_YEAR = ("atiqot", "cornerstone", "qadum")

# ``<a href=".../atiqot/vol45/iss1/">Volume 45 (2004)</a>`` on all_issues.html
_VOLUME_YEAR_RE = re.compile(r"/(\w+)/vol(\w+)/[^\"]*\"[^>]*>\s*Volume [^<]*\((\d{4})\)")

# Volume → publication year, for one series
VolumeYears = dict[str, int]

# Atom / Dublin Core namespaces. We pass these to findall().
_NS = {
    "oai": "http://www.openarchives.org/OAI/2.0/",
    "oai_dc": "http://www.openarchives.org/OAI/2.0/oai_dc/",
    "dc": "http://purl.org/dc/elements/1.1/",
}


def _resolve_set_specs(collection: str | None) -> list[str]:
    """Translate a user-facing collection name to OAI setSpecs.

    ``None``, empty and ``"all"`` stand for all series. Other strings than the
    names in ``_COLLECTIONS`` are passed through, with ``publication:``
    prepended if missing.
    """
    name = (collection or "").strip()
    if name in ("", "all"):
        return list(_COLLECTIONS.values())
    return [_COLLECTIONS.get(name) or f"publication:{name.removeprefix('publication:')}"]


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
    "iaareports": "IAA Reports",
    "qadum": "Qadum",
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


async def _fetch_volume_years(client: httpx.AsyncClient, series: str) -> VolumeYears:
    """Read the publication years of the volumes of ``series``."""
    r = await client.get(
        IAA_VOLUMES.format(series=series), headers={**_HEADERS, "Accept": "text/html"}, timeout=HTTP_TIMEOUT
    )
    r.raise_for_status()
    years = {vol: int(year) for slug, vol, year in _VOLUME_YEAR_RE.findall(r.text) if slug == series}
    if not years:
        raise UpstreamError(f"The IAA volume list for {series} could not be read; publication years are unknown.")
    return years


def _oai_list(set_spec: str) -> OaiList:
    series = set_spec.removeprefix("publication:")
    return OaiList(
        service="IAA OAI-PMH",
        url=IAA_OAI,
        headers=_HEADERS,
        set_spec=set_spec,
        timeout=HTTP_TIMEOUT,
        reports_deletions=False,
        fetch_extra=partial(_fetch_volume_years, series=series) if series in _SERIES_WITHOUT_YEAR else None,
    )


def _publication_year(date_text: str | None, landing_url: str | None, volume_years: VolumeYears | None) -> int | None:
    """Year from the volume list where ``dc:date`` is unusable, else from ``dc:date``.

    A volume missing from the list yields ``None``, never the upload year.
    """
    series = (_pub_id_from_landing(landing_url) or "").split("/", 1)[0]
    if series not in _SERIES_WITHOUT_YEAR:
        return _extract_year(date_text)
    venue = _build_venue(landing_url)
    return (volume_years or {}).get(venue.volume) if venue and venue.volume else None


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


def _record_to_paper(record: ET.Element, tokens: list[str], volume_years: VolumeYears | None) -> DAOPaper | None:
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


async def search_iaa_impl(
    query: str,
    max_results: int = 10,
    collection: str | None = None,
    year_from: int | None = None,
    year_to: int | None = None,
) -> list[DAOPaper]:
    """Search the local index of IAA Publications."""
    set_specs = _resolve_set_specs(collection)
    tokens = _query_tokens(query)
    log.info("iaa.search query=%r tokens=%s sets=%s years=%s-%s", query, tokens, set_specs, year_from, year_to)
    return await search_index(
        [_oai_list(spec) for spec in set_specs],
        lambda record, volume_years: _record_to_paper(record, tokens, volume_years),
        max_results=max_results,
        year_from=year_from,
        year_to=year_to,
    )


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
        Reports, Cornerstone, ESI English Series, Favissa, Qadum, IAA Book
        Series. Primary source for Israeli excavation grey literature
        in Hebrew + English, with DOIs (DataCite prefix 10.70967/) from
        2000 onwards.

        Searches the metadata of the whole portal (title, description,
        subjects, authors; no full texts) in a local index, newest
        publications first. An empty list means that no record matches. If
        there are more matches than ``max_results``, the older ones are left
        out, and ``verification_note`` gives the number of all matches.

        **The first search takes longer.** The index is built once, in up to
        3 minutes for all series. Until then the tool reports an error that
        says how far it is and when to repeat the search. The index is
        updated once a day. If that fails, ``verification_note`` gives the
        date of the index used.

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
            collection: one series instead of all: ``"atiqot"`` |
                ``"ha-esi"`` | ``"ha-esi-bilingual"`` | ``"ha-hebrew"`` |
                ``"esi-english"`` | ``"iaa-books"`` | ``"iaa-reports"`` | ``"favissa"`` |
                ``"cornerstone"`` | ``"qadum"``. Raw OAI setSpecs
                (``"publication:xxx"``) are also accepted.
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
