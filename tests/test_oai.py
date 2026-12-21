"""Tests for the shared OAI-PMH harvesting: publication years and paging."""

from __future__ import annotations

import httpx
import pytest
import respx

from dao_paper_search_mcp.adapters import propylaeum
from dao_paper_search_mcp.adapters.propylaeum import PROPYLAEUM_OAI, search_propylaeum_impl
from dao_paper_search_mcp.errors import describe_failure
from dao_paper_search_mcp.utils.oai import IncompleteSearchError

_DC = 'xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/" xmlns:dc="http://purl.org/dc/elements/1.1/"'


def _page(*years: int | None, token: str = "") -> str:
    """One page of records last changed in 2024, published in ``years``."""
    records = "".join(
        f"<record><header><identifier>oai:x:{i}</identifier><datestamp>2024-05-01T00:00:00Z</datestamp></header>"
        f"<metadata><oai_dc:dc {_DC}><dc:title>Rom und die Levante</dc:title>"
        + (f"<dc:date>{year}</dc:date>" if year else "")
        + f"<dc:identifier>https://archiv.ub.uni-heidelberg.de/propylaeumdok/{i}/</dc:identifier>"
        "</oai_dc:dc></metadata></record>"
        for i, year in enumerate(years)
    )
    return (
        f'<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords>{records}'
        f'<resumptionToken completeListSize="7000">{token}</resumptionToken></ListRecords></OAI-PMH>'
    )


@pytest.mark.parametrize(
    ("low", "high", "expected"),
    [
        (None, None, [1980, 2009, 2024, None]),
        (2024, None, [2024]),
        (None, 2009, [1980, 2009]),
        (2009, 2009, [2009]),
    ],
)
@respx.mock
async def test_only_publication_years_in_range(low, high, expected) -> None:
    route = respx.get(PROPYLAEUM_OAI).respond(200, text=_page(1980, 2009, 2024, None))
    papers = await search_propylaeum_impl("und", year_from=low, year_to=high)
    assert [p.year for p in papers] == expected
    sent = route.calls.last.request.url.params
    assert sent.get("from") == (f"{low}-01-01" if low else None)
    assert "until" not in sent


@respx.mock
async def test_page_cap_applies_only_without_a_year() -> None:
    pages = [httpx.Response(200, text=_page(1980, token=f"t{i}")) for i in range(5)]
    route = respx.get(PROPYLAEUM_OAI).mock(side_effect=[*pages, httpx.Response(200, text=_page(2024))])
    assert [p.year for p in await search_propylaeum_impl("und", year_from=2024)] == [2024]
    assert route.call_count == 6

    route = respx.get(PROPYLAEUM_OAI).respond(200, text=_page(1980, token="t"))
    before = route.call_count
    assert len(await search_propylaeum_impl("und")) == 3
    assert route.call_count - before == 3


@respx.mock
async def test_complete_list_without_a_match_is_empty() -> None:
    respx.get(PROPYLAEUM_OAI).respond(200, text=_page(1980))
    assert await search_propylaeum_impl("und", year_from=2024) == []


@respx.mock
async def test_running_out_of_time_without_a_match_is_an_error(monkeypatch) -> None:
    monkeypatch.setattr(propylaeum, "_BUDGET_SECONDS", -1.0)
    respx.get(PROPYLAEUM_OAI).respond(200, text=_page(1980, token="t"))
    with pytest.raises(IncompleteSearchError) as info:
        await search_propylaeum_impl("und", year_from=2024)
    text = describe_failure(info.value) or ""
    assert "after 1 pages of a list of 7000 records" in text
    assert "not an empty result" in text


@respx.mock
async def test_running_out_of_time_keeps_the_matches_found(monkeypatch) -> None:
    monkeypatch.setattr(propylaeum, "_BUDGET_SECONDS", -1.0)
    respx.get(PROPYLAEUM_OAI).respond(200, text=_page(1980, 2024, token="t"))
    assert [p.year for p in await search_propylaeum_impl("und", year_from=2024)] == [2024]
