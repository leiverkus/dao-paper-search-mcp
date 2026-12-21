"""Live checks that the BSZ and K10plus servers still accept our CQL.

Run with ``uv run pytest -m live tests/test_sru_live.py``. Deselected in CI.
Until 1.2.0 both adapters sent queries the servers refused, and every mocked
test passed.
"""

from __future__ import annotations

import httpx
import pytest

from dao_paper_search_mcp.adapters.gnomon import K10PLUS_SRU, search_gnomon_impl
from dao_paper_search_mcp.adapters.ixtheo import BSZ_SRU, search_ixtheo_impl
from dao_paper_search_mcp.utils.sru import SruDiagnosticError, parse_response

pytestmark = pytest.mark.live

YEARS = [(None, None), (2015, None), (None, 2015), (2015, 2018)]


@pytest.mark.parametrize(("low", "high"), YEARS)
@pytest.mark.parametrize(
    ("search", "query"),
    [(search_ixtheo_impl, "Josua"), (search_gnomon_impl, "Josephus")],
    ids=["ixtheo", "gnomon"],
)
async def test_year_filter(search, query, low, high) -> None:
    papers = await search(query, max_results=30, year_from=low, year_to=high)
    # More than one page (20 records), so paging works against the real server.
    assert len(papers) > 20
    if low or high:
        assert all((low or 0) <= p.year <= (high or 9999) for p in papers)


@pytest.mark.parametrize(
    ("query", "years"),
    [("Joshua land", {}), ("Landverheißung", {}), ("Deuteronomy", {"year_from": 2015}), ('"Dead Sea" scrolls', {})],
)
async def test_ixtheo_queries_that_used_to_return_nothing(query, years) -> None:
    assert await search_ixtheo_impl(query, **years)


@pytest.mark.parametrize("search", [search_ixtheo_impl, search_gnomon_impl], ids=["ixtheo", "gnomon"])
async def test_zero_hits_is_an_empty_list(search) -> None:
    assert await search("xyzzyqqq") == []


@pytest.mark.parametrize("url", [BSZ_SRU, K10PLUS_SRU], ids=["ixtheo", "gnomon"])
async def test_refused_query_is_recognised(url) -> None:
    params = {"operation": "searchRetrieve", "version": "1.1", "recordSchema": "picaxml", "query": 'pica.tit>="a"'}
    async with httpx.AsyncClient() as client:
        response = await client.get(url, params=params, timeout=30)
    with pytest.raises(SruDiagnosticError) as info:
        parse_response(response.text, service="test")
    assert info.value.code == "1/19"
