"""SRU handling shared by the IxTheo (BSZ) and Gnomon (K10plus) adapters.

The response shapes below were copied from the live servers on 2026-12-21.
Whether the servers still accept the CQL is checked in ``test_sru_live.py``;
a mock cannot notice a refused query.
"""

from __future__ import annotations

import httpx
import pytest
import respx

from dao_paper_search_mcp.adapters.gnomon import K10PLUS_SRU, search_gnomon_impl
from dao_paper_search_mcp.adapters.ixtheo import BSZ_SRU, search_ixtheo_impl
from dao_paper_search_mcp.errors import UpstreamError
from dao_paper_search_mcp.utils.sru import SruDiagnosticError, build_cql, fold, in_year_range, parse_response

ADAPTERS = [
    pytest.param(search_ixtheo_impl, BSZ_SRU, "pica.tit", id="ixtheo"),
    pytest.param(search_gnomon_impl, K10PLUS_SRU, "pica.all", id="gnomon"),
]

# Zero hits: the live servers leave out <zs:records> altogether.
ZERO_HITS = (
    '<zs:searchRetrieveResponse xmlns:zs="http://www.loc.gov/zing/srw/"><zs:version>1.1</zs:version>'
    "<zs:numberOfRecords>0</zs:numberOfRecords></zs:searchRetrieveResponse>"
)

# Refused query: HTTP 200 and no hit count.
DIAGNOSTIC = (
    '<zs:searchRetrieveResponse xmlns:zs="http://www.loc.gov/zing/srw/"><zs:version>1.1</zs:version>'
    '<zs:diagnostics xmlns:diag="http://www.loc.gov/zing/srw/diagnostic/"><diag:diagnostic>'
    "<diag:uri>info:srw/diagnostic/1/19</diag:uri><diag:message>Unsupported relation</diag:message>"
    "</diag:diagnostic></zs:diagnostics></zs:searchRetrieveResponse>"
)


def _record(ppn: int, year: str | None = "2020", title: str = "Josua", extra: str = "") -> str:
    year_field = f'<datafield tag="011@"><subfield code="a">{year}</subfield></datafield>' if year else ""
    return (
        '<zs:record><zs:recordData><record xmlns="info:srw/schema/5/picaXML-v1.0">'
        f'<datafield tag="003@"><subfield code="0">{ppn}</subfield></datafield>{year_field}'
        f'<datafield tag="021A"><subfield code="a">{title}</subfield>{extra}</datafield>'
        "</record></zs:recordData></zs:record>"
    )


def _page(total: int, *records: str) -> str:
    return (
        '<zs:searchRetrieveResponse xmlns:zs="http://www.loc.gov/zing/srw/">'
        f"<zs:numberOfRecords>{total}</zs:numberOfRecords><zs:records>{''.join(records)}</zs:records>"
        "</zs:searchRetrieveResponse>"
    )


@pytest.mark.parametrize(("search", "url", "index"), ADAPTERS)
@pytest.mark.parametrize(
    ("years", "clause"),
    [
        ({}, ""),
        ({"year_from": 2015}, ' and pica.jhr="2015-"'),
        ({"year_to": 2020}, ' not pica.jhr="2021-"'),
        ({"year_from": 2015, "year_to": 2020}, ' and pica.jhr="2015-" not pica.jhr="2021-"'),
    ],
    ids=["no-year", "from", "to", "both"],
)
@respx.mock
async def test_cql_sent_to_server(search, url, index, years, clause) -> None:
    route = respx.get(url).respond(200, text=ZERO_HITS)
    assert await search("Joshua land", **years) == []
    assert route.calls.last.request.url.params["query"] == f'{index}="Joshua land"{clause}'


def test_quotes_in_the_query_do_not_break_the_cql() -> None:
    assert build_cql("pica.tit", '"Dead Sea" scrolls\\', None, None) == 'pica.tit="Dead Sea scrolls"'


@pytest.mark.parametrize(("search", "url", "index"), ADAPTERS)
@respx.mock
async def test_diagnostic_raises_with_code_and_message(search, url, index) -> None:
    respx.get(url).respond(200, text=DIAGNOSTIC)
    with pytest.raises(SruDiagnosticError) as info:
        await search("Josua")
    assert info.value.code == "1/19"
    assert "info:srw/diagnostic/1/19 Unsupported relation" in str(info.value)
    assert f'{index}="Josua"' in str(info.value)


@pytest.mark.parametrize(("search", "url", "index"), ADAPTERS)
@respx.mock
async def test_paging_without_next_record_position(search, url, index) -> None:
    """The live servers never send nextRecordPosition; page 2 must still load."""
    pages = {
        "1": _page(23, *(_record(i) for i in range(1, 21))),
        "21": _page(23, *(_record(i) for i in range(21, 24))),
    }
    route = respx.get(url).mock(side_effect=lambda r: httpx.Response(200, text=pages[r.url.params["startRecord"]]))
    assert len(await search("Josua", max_results=50)) == 23
    assert route.call_count == 2


@pytest.mark.parametrize(("search", "url", "index"), ADAPTERS)
@respx.mock
async def test_year_filter_drops_undated_and_out_of_range_records(search, url, index) -> None:
    page = _page(4, _record(1, "2016"), _record(2, "20XX"), _record(3, None), _record(4, "1970"))
    respx.get(url).respond(200, text=page)
    assert [p.year for p in await search("Josua", year_from=2015)] == [2016]
    assert len(await search("Josua")) == 4


@pytest.mark.parametrize(("search", "url", "index"), ADAPTERS)
@respx.mock
async def test_word_filter_sees_subtitles_and_folds_spelling(search, url, index) -> None:
    subtitle = '<subfield code="d">zur biblischen Landverheißung</subfield>'
    respx.get(url).respond(200, text=_page(2, _record(1, title="Wem gehört das Land?", extra=subtitle), _record(2)))
    assert [p.title.split("?")[0] for p in await search("Landverheissung")] == ["Wem gehört das Land"]


def test_response_that_is_no_search_result_raises() -> None:
    with pytest.raises(UpstreamError, match="without a hit count"):
        parse_response("<html><body>Maintenance</body></html>", service="BSZ SRU")


def test_hits_without_readable_records_raise() -> None:
    with pytest.raises(UpstreamError, match="reports 5 hits"):
        parse_response(_page(5), service="BSZ SRU")


def test_fold() -> None:
    assert fold("Die @Landverheißung, Götter-Bilder") == "die landverheissung gotter bilder"


@pytest.mark.parametrize(
    ("year", "low", "high", "expected"),
    [(None, None, None, True), (None, 2000, None, False), (2015, 2015, 2015, True), (2016, None, 2015, False)],
)
def test_in_year_range(year, low, high, expected) -> None:
    assert in_year_range(year, low, high) is expected
