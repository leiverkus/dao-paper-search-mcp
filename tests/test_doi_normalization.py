"""Tests for the centralised DOI normaliser."""

from __future__ import annotations

import pytest
import respx

from dao_paper_search_mcp.adapters import crossref, openalex, openedition, propylaeum, zenon
from dao_paper_search_mcp.inline_citation import build_inline_citation
from dao_paper_search_mcp.models import Audit, Identifiers
from dao_paper_search_mcp.utils.doi import doi_url, normalize_doi


@pytest.mark.parametrize(
    "raw,expected",
    [
        # bare DOI passes through, lowered
        ("10.1179/0334435515Z.00000000054", "10.1179/0334435515z.00000000054"),
        # OpenAlex-style resolver URL
        ("https://doi.org/10.1179/0334435515z.00000000054", "10.1179/0334435515z.00000000054"),
        # http variant
        ("http://doi.org/10.1000/abc", "10.1000/abc"),
        # dx.doi.org legacy
        ("https://dx.doi.org/10.1000/abc", "10.1000/abc"),
        ("http://dx.doi.org/10.1000/abc", "10.1000/abc"),
        # IAA's OAI-DC form
        ("info:doi/10.70967/x.y", "10.70967/x.y"),
        # doi: scheme prefix
        ("doi:10.1000/abc", "10.1000/abc"),
        # mixed case in scheme + host
        ("HTTPS://DOI.ORG/10.1000/ABC", "10.1000/abc"),
        # surrounding whitespace
        ("  10.1000/abc  ", "10.1000/abc"),
        # percent-encoding is part of a URL, not of the DOI
        ("https://doi.org/10.1000/ab%23c", "10.1000/ab#c"),
        ("https://doi.org/10.1002/%28SICI%291097%3C1%3A%3AAID%3E3.0", "10.1002/(sici)1097<1::aid>3.0"),
        ("info:doi/10.1000/ab%23c", "10.1000/ab#c"),
        ("10.1000/ab%23c", "10.1000/ab%23c"),
        ("doi:10.1000/ab%23c", "10.1000/ab%23c"),
        # query and fragment of a resolver URL are not part of the DOI
        ("https://doi.org/10.1000/abc?utm_source=example#section", "10.1000/abc"),
        ("https://doi.org/10.1000/abc#section", "10.1000/abc"),
        ("https://doi.org/10.1000/ab%23c%3Fd?utm_source=example#section", "10.1000/ab#c?d"),
        # but a final "#" is: the check character of Wiley's SICI DOIs, often not encoded
        ("https://doi.org/10.1002/(sici)1521-3773(19990903)3.0.co;2-#", "10.1002/(sici)1521-3773(19990903)3.0.co;2-#"),
        ("https://doi.org/10.1002/(sici)3.0.co;2-#?utm_source=example", "10.1002/(sici)3.0.co;2-#"),
        ("10.1000/ab#c?d", "10.1000/ab#c?d"),
        # scheme-less doi.org/
        ("doi.org/10.1000/abc", "10.1000/abc"),
    ],
)
def test_normalize_doi_valid(raw: str, expected: str) -> None:
    assert normalize_doi(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        None,
        "",
        "   ",
        "not-a-doi",
        "https://openalex.org/W2592690738",  # adapter Work-URL slipping in
        "doi:nonsense",  # prefix present but body invalid
    ],
)
def test_normalize_doi_invalid_returns_none(raw) -> None:
    assert normalize_doi(raw) is None


def test_normalize_doi_idempotent() -> None:
    """Normalising an already-normalised DOI is a no-op."""
    once = normalize_doi("https://doi.org/10.1179/0334435515Z.X")
    twice = normalize_doi(once)
    assert once == twice == "10.1179/0334435515z.x"


@pytest.mark.parametrize(
    ("doi", "url"),
    [
        ("10.1163/9789004-01", "https://doi.org/10.1163/9789004-01"),
        ("10.1016/s0305-4403(03)00075-2", "https://doi.org/10.1016/s0305-4403(03)00075-2"),
        ("10.1000/ab#c?d", "https://doi.org/10.1000/ab%23c%3Fd"),
        ("10.1000/a%b", "https://doi.org/10.1000/a%25b"),
        ("10.1002/(sici)1097<1::aid>3.0;2-a", "https://doi.org/10.1002/(sici)1097%3C1::aid%3E3.0;2-a"),
    ],
)
def test_doi_url_keeps_the_whole_doi(doi: str, url: str) -> None:
    assert doi_url(doi) == url
    assert normalize_doi(url) == doi


def test_citation_links_keep_the_whole_doi() -> None:
    citation = build_inline_citation(
        authors=["Cohen, Rudolph"],
        year=2007,
        pages=None,
        title="Kadesh",
        identifiers=Identifiers(doi="10.1000/ab#c"),
        landing_page_url=None,
        open_access_url=None,
        audit=Audit(primary_source=True, aggregator=False, warn_marker=False),
        venue=None,
    )
    assert str(citation.url) == "https://doi.org/10.1000/ab%23c"
    assert "](https://doi.org/10.1000/ab%23c)" in citation.markdown
    assert "[10.1000/ab#c](https://doi.org/10.1000/ab%23c)" in (citation.authoritative_bibliography_line or "")


@pytest.mark.parametrize("url", ["https://doi.org/10.1000/ab%23c", "http://dx.doi.org/10.1000/ab%23c"])
def test_adapters_decode_doi_urls(url: str) -> None:
    assert openedition._classify_identifiers([url])[0] == "10.1000/ab#c"
    assert propylaeum._classify_identifiers([url])[0] == "10.1000/ab#c"
    assert zenon._extract_doi({"DOI": url}) == "10.1000/ab#c"
    assert zenon._extract_doi({"urls": [{"url": url}]}) == "10.1000/ab#c"


def test_openalex_dois_are_taken_literally() -> None:
    """OpenAlex does not encode the DOI in its ``https://doi.org/…`` values."""
    paper = openalex._work_to_paper({"doi": "https://doi.org/10.1000/ab#c%d", "display_name": "x"})
    assert paper is not None
    assert paper.identifiers.doi == "10.1000/ab#c%d"
    assert str(paper.inline_citation.url) == "https://doi.org/10.1000/ab%23c%25d"


@pytest.mark.parametrize("query", ["10.1000/ab#c", "https://doi.org/10.1000/ab%23c"])
@respx.mock
async def test_crossref_lookup_encodes_the_doi_once(query: str) -> None:
    route = respx.route(host="api.crossref.org").respond(404)
    assert await crossref.search_crossref_impl(query) == []
    assert route.calls.last.request.url.raw_path == b"/works/10.1000/ab%23c"


@pytest.mark.parametrize(
    ("text", "doi"),
    [
        ("https://doi.org/10.1234/record(test)", "10.1234/record(test)"),
        ("https://doi.org/10.1234/record%28test%29", "10.1234/record(test)"),
        ("10.1234/record(test)", "10.1234/record(test)"),
        ("https://doi.org/10.1002/(sici)1097<1::aid>3.0;2-#", "10.1002/(sici)1097<1::aid>3.0;2-#"),
        ("https://example.org/doi/10.1234/record(test)?tab=1", "10.1234/record(test)"),
        ("Online (doi 10.1234/record(test)).", "10.1234/record(test)"),
        ("see 10.1234/record, and others", "10.1234/record"),
        ("https://example.org/record", None),
    ],
)
def test_zenon_keeps_the_whole_doi(text: str, doi: str | None) -> None:
    assert zenon._extract_doi({"DOI": text}) == doi
    assert zenon._extract_doi({"urls": [{"url": text}]}) == doi
