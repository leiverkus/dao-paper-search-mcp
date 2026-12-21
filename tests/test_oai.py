"""Tests for reading part of an OAI-PMH list: publication years and paging.

OpenEdition's ``journals`` set is the only list that is still read in part.
"""

from __future__ import annotations

import asyncio
import time

import httpx
import pytest
import respx

from dao_paper_search_mcp.adapters import openedition
from dao_paper_search_mcp.adapters.openedition import OPENEDITION_OAI, search_openedition_impl
from dao_paper_search_mcp.errors import UpstreamError, describe_failure
from dao_paper_search_mcp.utils.oai import IncompleteSearchError

_DC = 'xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/" xmlns:dc="http://purl.org/dc/elements/1.1/"'


def _page(*years: int | None, token: str = "", total: int | None = None) -> str:
    """One page of records last changed in 2024, published in ``years``."""
    total = total or (7000 if token else len(years))
    records = "".join(
        f"<record><header><identifier>oai:x:{token or 'last'}:{i}</identifier><datestamp>2024-05-01T00:00:00Z</datestamp></header>"
        f"<metadata><oai_dc:dc {_DC}><dc:title>Rome et le Levant</dc:title>"
        + (f"<dc:date>{year}</dc:date>" if year else "")
        + f"<dc:identifier>https://journals.openedition.org/x/{i}</dc:identifier>"
        "</oai_dc:dc></metadata></record>"
        for i, year in enumerate(years)
    )
    return (
        f'<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><ListRecords>{records}'
        f'<resumptionToken completeListSize="{total}">{token}</resumptionToken></ListRecords></OAI-PMH>'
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
    route = respx.get(OPENEDITION_OAI).respond(200, text=_page(1980, 2009, 2024, None))
    papers = await search_openedition_impl("levant", year_from=low, year_to=high)
    assert [p.year for p in papers] == expected
    assert all(p.verification_note is None for p in papers)
    sent = route.calls.last.request.url.params
    assert sent.get("from") == (f"{low}-01-01" if low else None)
    # ``until`` would drop old papers whose record was changed later.
    assert "until" not in sent


@respx.mock
async def test_page_cap_applies_only_without_a_year() -> None:
    pages = [httpx.Response(200, text=_page(1980, token=f"t{i}")) for i in range(5)]
    route = respx.get(OPENEDITION_OAI).mock(side_effect=[*pages, httpx.Response(200, text=_page(2024))])
    assert [p.year for p in await search_openedition_impl("levant", year_from=2024)] == [2024]
    assert route.call_count == 6

    route = respx.get(OPENEDITION_OAI).mock(side_effect=pages)
    before = route.call_count
    assert len(await search_openedition_impl("levant")) == 3
    assert route.call_count - before == 3


@pytest.mark.parametrize(("max_results", "cut"), [(2, True), (3, False), (4, False)])
@respx.mock
async def test_list_cut_at_max_results_says_so(max_results, cut) -> None:
    respx.get(OPENEDITION_OAI).respond(200, text=_page(1980, 2024, 2009))
    papers = await search_openedition_impl("levant", max_results=max_results)
    assert len(papers) == min(max_results, 3)
    for paper in papers:
        if cut:
            assert "2 of 3 matches, in no particular order" in (paper.verification_note or "")
            assert "older" not in (paper.verification_note or "")
        else:
            assert paper.verification_note is None


@respx.mock
async def test_complete_list_without_a_match_is_empty() -> None:
    respx.get(OPENEDITION_OAI).respond(200, text=_page(1980))
    assert await search_openedition_impl("levant", year_from=2024) == []
    assert await search_openedition_impl("xyzzy") == []


def _slow_after_first_page(*years: int) -> None:
    """The first page comes at once, the next one much later than the budget allows."""

    async def answer(request: httpx.Request) -> httpx.Response:
        if "resumptionToken" in request.url.params:
            await asyncio.sleep(30)
        return httpx.Response(200, text=_page(*years, token="t"))

    respx.get(OPENEDITION_OAI).mock(side_effect=answer)


@pytest.mark.parametrize("query", [{"query": "levant", "year_from": 2024}, {"query": "xyzzy"}])
@respx.mock
async def test_no_match_in_part_of_the_list_is_an_error(query, monkeypatch) -> None:
    monkeypatch.setattr(openedition, "_BUDGET_SECONDS", 0.2)
    _slow_after_first_page(1980)
    with pytest.raises(IncompleteSearchError) as info:
        await search_openedition_impl(**query)
    text = describe_failure(info.value) or ""
    assert "only 1 of 7000 records were searched" in text
    assert "not an empty result" in text


@respx.mock
async def test_matches_in_part_of_the_list_say_so(monkeypatch) -> None:
    monkeypatch.setattr(openedition, "_BUDGET_SECONDS", 0.2)
    _slow_after_first_page(1980, 2024)
    papers = await search_openedition_impl("levant", year_from=2024)
    assert [p.year for p in papers] == [2024]
    assert "only 2 of 7000 records were searched" in (papers[0].verification_note or "")


@respx.mock
async def test_budget_ends_a_running_request(monkeypatch) -> None:
    monkeypatch.setattr(openedition, "_BUDGET_SECONDS", 0.2)

    async def never(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(30)
        return httpx.Response(200, text=_page(2024))

    respx.get(OPENEDITION_OAI).mock(side_effect=never)
    began = time.monotonic()
    with pytest.raises(IncompleteSearchError, match="only 0 of an unknown number"):
        await search_openedition_impl("levant", year_from=2024)
    assert time.monotonic() - began < 5


_NOT_OAI = [
    "<html><body><h1>Maintenance</h1></body></html>",
    '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><responseDate>2026-12-21</responseDate></OAI-PMH>',
]


@pytest.mark.parametrize("answer", _NOT_OAI)
@respx.mock
async def test_answer_without_a_record_list_is_an_error(answer) -> None:
    respx.get(OPENEDITION_OAI).respond(200, text=answer)
    with pytest.raises(UpstreamError, match="not an OAI-PMH record list"):
        await search_openedition_impl("levant")

    # The first page was fine: its papers must not pass for the whole list.
    pages = [httpx.Response(200, text=_page(1980, token="t")), httpx.Response(200, text=answer)]
    respx.get(OPENEDITION_OAI).mock(side_effect=pages)
    with pytest.raises(UpstreamError, match="not an OAI-PMH record list"):
        await search_openedition_impl("levant")


@respx.mock
async def test_no_records_match_is_an_empty_result() -> None:
    answer = '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><error code="noRecordsMatch"/></OAI-PMH>'
    respx.get(OPENEDITION_OAI).respond(200, text=answer)
    assert await search_openedition_impl("levant", year_from=2024) == []


@respx.mock
async def test_list_that_ends_early_is_not_complete() -> None:
    years = [1980] * 98 + [2024]
    respx.get(OPENEDITION_OAI).respond(200, text=_page(*years, total=100))
    papers = await search_openedition_impl("levant", year_from=2024)
    assert "only 99 of 100 records were searched" in (papers[0].verification_note or "")
    with pytest.raises(IncompleteSearchError, match="only 99 of 100 records"):
        await search_openedition_impl("xyzzy")


@respx.mock
async def test_record_sent_twice_is_one_result() -> None:
    first, second = _page(2020, 2021, token="a"), _page(2022, token="b")
    repeated = second.replace(
        "<ListRecords>", "<ListRecords>" + first[first.index("<record>") : first.index("<resump")]
    )
    pages = [httpx.Response(200, text=text) for text in (first, repeated, _page(2023, token="c"))]
    route = respx.get(OPENEDITION_OAI).mock(side_effect=pages)
    papers = await search_openedition_impl("levant", max_results=4)
    assert [p.year for p in papers] == [2020, 2021, 2022, 2023]
    assert route.call_count == 3


@respx.mock
async def test_repeated_token_ends_the_search() -> None:
    route = respx.get(OPENEDITION_OAI).respond(200, text=_page(2020, token="t"))
    papers = await search_openedition_impl("levant", year_from=2019)
    assert "only 1 of 7000 records" in (papers[0].verification_note or "")
    assert route.call_count == 2


_NO_MATCH = '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/"><error code="noRecordsMatch"/></OAI-PMH>'


@pytest.mark.parametrize(("announced", "complete"), [(None, False), (3, False), (2, True)])
@respx.mock
async def test_empty_page_after_a_token(announced, complete) -> None:
    """The list was broken off, unless all announced records are there."""
    first = _page(2020, 2021, token="a")
    size = f'completeListSize="{announced}"' if announced else ""
    pages = [first.replace('completeListSize="7000"', size), _NO_MATCH]
    respx.get(OPENEDITION_OAI).mock(side_effect=[httpx.Response(200, text=text) for text in pages])
    note = (await search_openedition_impl("levant"))[0].verification_note
    assert note is None if complete else "records were searched" in (note or "")
