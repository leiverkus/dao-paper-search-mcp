"""Live checks for faults that mocked tests did not show.

Run with ``uv run pytest -m live tests/test_adapters_live.py``. Deselected in CI.
"""

from __future__ import annotations

import re

import httpx
import pytest

from dao_paper_search_mcp.adapters.arxiv import search_arxiv_impl
from dao_paper_search_mcp.adapters.biorxiv import search_biorxiv_impl
from dao_paper_search_mcp.adapters.iaa import _COLLECTIONS, IAA_OAI, search_iaa_impl
from dao_paper_search_mcp.adapters.openedition import search_openedition_impl
from dao_paper_search_mcp.adapters.propylaeum import search_propylaeum_impl

from .live_index import when_indexed

pytestmark = pytest.mark.live


async def test_biorxiv_finds_preprints() -> None:
    papers = await search_biorxiv_impl("Levant ancient DNA", max_results=50)
    assert len(papers) >= 20
    assert {p.journal_or_volume for p in papers} <= {"bioRxiv", "medRxiv"}


async def test_biorxiv_without_medrxiv() -> None:
    papers = await search_biorxiv_impl("tuberculosis", max_results=20, include_medrxiv=False)
    assert {p.journal_or_volume for p in papers} == {"bioRxiv"}


async def test_arxiv_answers() -> None:
    """A single request: arXiv soon answers 429."""
    assert await search_arxiv_impl("archaeology", max_results=2)


async def test_year_is_the_publication_year() -> None:
    papers = await search_openedition_impl("de", max_results=5, year_from=2024)
    assert papers
    assert all(p.year >= 2024 for p in papers)


async def test_propylaeum_is_searched_completely() -> None:
    """Titles from 2013 to 2023 used to be out of reach."""
    papers = await when_indexed(search_propylaeum_impl, "und", max_results=1000, year_from=2018, year_to=2019)
    assert len(papers) >= 100
    assert {p.year for p in papers} == {2018, 2019}
    everything = await search_propylaeum_impl("", max_results=100_000)
    assert len(everything) >= 6900


async def test_iaa_is_searched_completely() -> None:
    papers = await when_indexed(search_iaa_impl, "", max_results=100_000)
    assert len(papers) >= 2400
    series = {p.identifiers.iaa_pub_id.split("/")[0] for p in papers if p.identifiers and p.identifiers.iaa_pub_id}
    assert {"atiqot", "cornerstone", "favissa", "ha-esi", "iaareports", "qadum"} <= series
    # The year comes from the volume lists.
    atiqot = [p for p in papers if p.identifiers and (p.identifiers.iaa_pub_id or "").startswith("atiqot/")]
    assert len(atiqot) >= 1400
    assert all(p.year for p in atiqot)
    assert await search_iaa_impl("pottery", year_from=2004, year_to=2006)


async def test_iaa_has_no_series_we_do_not_know() -> None:
    """A new series would be missing from ``collection="all"``. Image galleries are left out on purpose."""
    async with httpx.AsyncClient() as client:
        r = await client.get(IAA_OAI, params={"verb": "ListSets"}, timeout=60)
    sets = set(re.findall(r"<setSpec>(publication:[^<]+)", r.text))
    assert {s for s in sets if not s.endswith("gallery") and not s.endswith("slideshow")} == set(_COLLECTIONS.values())


async def test_openedition_journal_is_searched_completely() -> None:
    papers = await when_indexed(search_openedition_impl, "", max_results=100_000, collection="journals:syria")
    assert len(papers) >= 950
    assert all(p.verification_note is None for p in papers)


async def test_openedition_says_that_it_was_searched_in_part() -> None:
    papers = await search_openedition_impl("de", max_results=5)
    assert papers
    assert "records were searched" in (papers[0].verification_note or "")
