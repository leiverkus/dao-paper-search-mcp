"""Live checks for faults that mocked tests did not show.

Run with ``uv run pytest -m live tests/test_adapters_live.py``. Deselected in CI.
"""

from __future__ import annotations

import pytest

from dao_paper_search_mcp.adapters.arxiv import search_arxiv_impl
from dao_paper_search_mcp.adapters.biorxiv import search_biorxiv_impl
from dao_paper_search_mcp.adapters.iaa import search_iaa_impl
from dao_paper_search_mcp.adapters.openedition import search_openedition_impl
from dao_paper_search_mcp.adapters.propylaeum import search_propylaeum_impl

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


@pytest.mark.parametrize(
    ("search", "query", "years"),
    [
        (search_propylaeum_impl, "und", (2024, None)),
        (search_openedition_impl, "de", (2024, None)),
        (search_iaa_impl, "pottery", (2004, 2006)),
    ],
    ids=["propylaeum", "openedition", "iaa"],
)
async def test_year_is_the_publication_year(search, query, years) -> None:
    low, high = years
    papers = await search(query, max_results=5, year_from=low, year_to=high)
    assert papers
    assert all(low <= p.year <= (high or 9999) for p in papers)


async def test_iaa_volume_list_gives_the_year() -> None:
    papers = await search_iaa_impl("", max_results=100)
    assert papers
    assert all(p.year for p in papers)
