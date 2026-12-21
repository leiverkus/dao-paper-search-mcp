"""Tests for the local index of complete OAI-PMH lists, against a small fake server."""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Iterator
from contextlib import closing
from pathlib import Path

import httpx
import pytest
import respx

from dao_paper_search_mcp.adapters.iaa import IAA_OAI, IAA_VOLUMES, _oai_list, _resolve_set_specs, search_iaa_impl
from dao_paper_search_mcp.adapters.openedition import OPENEDITION_OAI, search_openedition_impl
from dao_paper_search_mcp.adapters.propylaeum import PROPYLAEUM_OAI, search_propylaeum_impl
from dao_paper_search_mcp.errors import PaperSearchError, UpstreamError
from dao_paper_search_mcp.utils import oai_index
from dao_paper_search_mcp.utils.oai import IncompleteSearchError

_DC = 'xmlns:oai_dc="http://www.openarchives.org/OAI/2.0/oai_dc/" xmlns:dc="http://purl.org/dc/elements/1.1/"'
_DAY = 24 * 3600.0


class FakeServer:
    """An OAI-PMH server with two records per page and tokens like ``offset=2``."""

    def __init__(self, landing: str = "https://archiv.ub.uni-heidelberg.de/propylaeumdok/{}/") -> None:
        self.landing = landing
        self.records: dict[int, tuple[str, int, str]] = {}  # id: (title, year, day of last change)
        self.deleted: dict[int, str] = {}  # id: day of deletion
        self.requests: list[dict[str, str]] = []
        self.fail_after: int | None = None  # requests to answer before failing
        self.maintenance_after: int | None = None  # requests to answer before sending a web page
        self.expired_tokens = False
        self.sets = ["publication:atiqot", "journals:syria"]  # sent on two pages by ListSets
        self.announce_from = 0  # offset of the first page that says how long the list is
        self.announce_at_the_end = 0  # the same, but only on the last page
        self.shift = False  # one record is sent twice instead of another
        self.same_token = False
        self.nothing_after: int | None = None  # offset from which on there are no records, despite a token
        self.announce = 0  # records announced in excess of those delivered
        self.hold_after: int | None = None  # requests to answer before holding back the others
        self.released = asyncio.Event()

    def put(self, number: int, year: int, day: str = "2026-01-01", title: str = "Rom") -> None:
        self.records[number] = (title, year, day)

    def _record(self, number: int) -> str:
        if number in self.deleted:
            return f'<record><header status="deleted"><identifier>oai:{number}</identifier></header></record>'
        title, year, _ = self.records[number]
        return (
            f"<record><header><identifier>oai:{number}</identifier></header><metadata><oai_dc:dc {_DC}>"
            f"<dc:title>{title} {number}</dc:title><dc:date>{year}</dc:date>"
            f"<dc:identifier>{self.landing.format(number)}</dc:identifier></oai_dc:dc></metadata></record>"
        )

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        params = dict(request.url.params)
        self.requests.append(params)
        if self.fail_after is not None and len(self.requests) > self.fail_after:
            return httpx.Response(503)
        if self.maintenance_after is not None and len(self.requests) > self.maintenance_after:
            return httpx.Response(200, text="<html><body>Maintenance</body></html>")
        if self.hold_after is not None and len(self.requests) > self.hold_after:
            await self.released.wait()
        token = params.get("resumptionToken")
        if params["verb"] == "ListSets":
            name, following = (self.sets[1], "") if token else (self.sets[0], "sets=1")
            return self._answer(
                f"<ListSets><set><setSpec>{name}</setSpec></set><resumptionToken>{following}</resumptionToken></ListSets>"
            )
        if token and self.expired_tokens:
            self.expired_tokens = False
            return self._answer('<error code="badResumptionToken">expired</error>')
        offset, since = 0, params.get("from", "")
        if token:
            position, _, since = token.partition(",from=")
            offset = int(position.removeprefix("offset="))
        changed = {n: day for n, (_, _, day) in self.records.items()} | self.deleted
        numbers = sorted(n for n, day in changed.items() if day >= since)
        if not numbers:
            return self._answer('<error code="noRecordsMatch"/>')
        following = f"offset={offset + 2}" if offset + 2 < len(numbers) else ""
        if following and since:
            following += f",from={since}"
        if self.nothing_after is not None and offset >= self.nothing_after:
            return self._answer('<error code="noRecordsMatch"/>')
        sent = numbers[offset : offset + 2]
        if self.shift and offset == 2:
            sent[0] = numbers[1]
        if self.same_token and token:
            following = token
        body = "".join(self._record(n) for n in sent)
        size = len(numbers) + self.announce
        if not following:
            size += self.announce_at_the_end
        announced = f' completeListSize="{size}"' if offset >= self.announce_from else ""
        return self._answer(
            f"<ListRecords>{body}<resumptionToken{announced}>{following}</resumptionToken></ListRecords>"
        )

    def _answer(self, body: str) -> httpx.Response:
        return httpx.Response(
            200,
            text='<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
            f"<responseDate>2026-06-10T08:00:00Z</responseDate>{body}</OAI-PMH>",
        )


@pytest.fixture
def server() -> Iterator[FakeServer]:
    """PropylaeumDOK with five records, published 2011 to 2015."""
    fake = FakeServer()
    for number in range(1, 6):
        fake.put(number, 2010 + number)
    with respx.mock:
        respx.get(PROPYLAEUM_OAI).mock(side_effect=fake)
        yield fake


def _age(cache: Path, seconds: float) -> None:
    """Make the index look as if everything in it had happened earlier."""
    with closing(sqlite3.connect(cache / "oai-index.sqlite3")) as db, db:
        db.execute(
            "UPDATE lists SET harvested_at = harvested_at - ?, refreshed_at = refreshed_at - ?, "
            "failed_at = failed_at - ?",
            (seconds, seconds, seconds),
        )


async def _settle() -> None:
    """Let the harvests of this process finish."""
    await asyncio.gather(*oai_index._jobs().tasks.values(), return_exceptions=True)


# --- First harvest ---------------------------------------------------------


async def test_the_whole_list_is_searched_newest_first(server) -> None:
    papers = await search_propylaeum_impl("rom")
    assert [p.year for p in papers] == [2015, 2014, 2013, 2012, 2011]
    assert all(p.verification_note is None for p in papers)
    assert len(server.requests) == 3
    assert "from" not in server.requests[0]


async def test_later_searches_use_the_index(server) -> None:
    await search_propylaeum_impl("rom")
    server.fail_after = 0
    assert [p.year for p in await search_propylaeum_impl("rom", year_from=2012, year_to=2013)] == [2013, 2012]
    assert [p.year for p in await search_propylaeum_impl("rom", max_results=1)] == [2015]
    assert await search_propylaeum_impl("xyzzy") == []
    assert len(server.requests) == 3


@pytest.mark.parametrize("max_results", [5, 6])
async def test_complete_result_has_no_note(server, max_results) -> None:
    papers = await search_propylaeum_impl("rom", max_results=max_results)
    assert [p.verification_note for p in papers] == [None] * 5


async def test_list_cut_at_max_results_says_so(server) -> None:
    papers = await search_propylaeum_impl("rom", max_results=4)
    assert [p.year for p in papers] == [2015, 2014, 2013, 2012]
    for paper in papers:
        assert (paper.verification_note or "").startswith("4 of 5 matches, newest first; older ones")
    # Counted are the matches in the requested years, not the records.
    papers = await search_propylaeum_impl("rom", max_results=1, year_from=2012, year_to=2013)
    assert (papers[0].verification_note or "").startswith("1 of 2 matches")


async def test_unfinished_harvest_is_an_error_and_goes_on(server, monkeypatch) -> None:
    monkeypatch.setattr(oai_index, "WAIT_SECONDS", 0.5)
    server.hold_after = 1
    with pytest.raises(IncompleteSearchError) as info:
        await search_propylaeum_impl("rom")
    assert "2 of 5 records have been read" in str(info.value)
    assert "Repeat the search in about" in str(info.value)
    assert "not an empty result" in str(info.value)
    server.released.set()
    await _settle()
    assert len(await search_propylaeum_impl("rom")) == 5
    assert len(server.requests) == 3


async def test_interrupted_harvest_is_resumed(server) -> None:
    server.fail_after = 2
    with pytest.raises(httpx.HTTPStatusError):
        await search_propylaeum_impl("rom")
    server.fail_after = None
    assert len(await search_propylaeum_impl("rom")) == 5
    assert [r.get("resumptionToken") for r in server.requests] == [None, "offset=2", "offset=4", "offset=4"]


async def test_expired_token_starts_the_harvest_again(server) -> None:
    server.fail_after = 1
    with pytest.raises(httpx.HTTPStatusError):
        await search_propylaeum_impl("rom")
    server.fail_after, server.expired_tokens = None, True
    del server.records[1]  # must not survive from the first attempt
    assert [p.year for p in await search_propylaeum_impl("rom")] == [2015, 2014, 2013, 2012]


async def test_list_that_ends_early_is_an_error(server) -> None:
    server.announce = 5
    with pytest.raises(UpstreamError, match="ended the list after 5 of 10 records"):
        await search_propylaeum_impl("rom")
    server.announce = 0
    assert len(await search_propylaeum_impl("rom")) == 5


async def test_list_that_lost_a_few_records_says_so(server, oai_cache_dir) -> None:
    for number in range(6, 100):
        server.put(number, 2016)
    server.announce = 1  # 99 of 100
    for _ in range(2):
        papers = await search_propylaeum_impl("rom", max_results=200)
        assert len(papers) == 99
        assert "did not send 1 of the records it announced" in (papers[0].verification_note or "")
    with pytest.raises(IncompleteSearchError, match="did not send 1 .* not an empty result"):
        await search_propylaeum_impl("xyzzy")

    # The next update reads the whole list again. If that fails, both are said.
    server.fail_after = len(server.requests)
    _age(oai_cache_dir, _DAY + 60)
    note = (await search_propylaeum_impl("rom"))[0].verification_note or ""
    assert "did not send 1" in note and "HTTP 503" in note

    server.fail_after = None
    server.announce = 0
    server.put(100, 2016, day="2020-01-01")  # the lost one, not changed lately
    _age(oai_cache_dir, 660)
    papers = await search_propylaeum_impl("rom", max_results=200)
    assert (len(papers), papers[0].verification_note) == (100, None)


async def test_catalogue_without_records_is_an_error(server) -> None:
    server.records.clear()
    with pytest.raises(UpstreamError, match="has no records"):
        await search_propylaeum_impl("rom")


async def test_simultaneous_searches_share_one_harvest(server) -> None:
    results = await asyncio.gather(*(search_propylaeum_impl("rom") for _ in range(3)))
    assert [len(r) for r in results] == [5, 5, 5]
    assert len(server.requests) == 3


async def test_another_process_is_not_disturbed(server, monkeypatch, oai_cache_dir) -> None:
    """Its lease is respected until it expires."""
    monkeypatch.setattr(oai_index, "WAIT_SECONDS", 0.1)
    monkeypatch.setattr(oai_index, "_LEASE_POLL_SECONDS", 0.02)
    with oai_index._transaction() as db:
        db.execute("INSERT INTO leases VALUES (?, 'other', ?)", (PROPYLAEUM_OAI, time.time()))
    with pytest.raises(IncompleteSearchError):
        await search_propylaeum_impl("rom")
    assert server.requests == []
    with oai_index._transaction() as db:
        db.execute("UPDATE leases SET renewed_at = 0")
    await _settle()
    assert len(await search_propylaeum_impl("rom")) == 5


async def test_harvest_that_lost_its_lease_writes_nothing_more(server, monkeypatch) -> None:
    monkeypatch.setattr(oai_index, "_LEASE_POLL_SECONDS", 0.01)
    server.hold_after = 1
    search = asyncio.create_task(search_propylaeum_impl("rom"))
    while len(server.requests) < 2:
        await asyncio.sleep(0.01)
    with oai_index._transaction() as db:
        db.execute("UPDATE leases SET owner = 'other'")
    server.released.set()
    await asyncio.sleep(0.1)
    with oai_index._transaction() as db:
        assert db.execute("SELECT read FROM lists").fetchone()[0] == 2
        db.execute("DELETE FROM leases")
    assert len(await search) == 5


async def test_index_with_another_schema_is_built_again(server, oai_cache_dir) -> None:
    await search_propylaeum_impl("rom")
    with closing(sqlite3.connect(oai_cache_dir / "oai-index.sqlite3")) as db, db:
        db.execute("DROP TABLE records")
        db.execute("CREATE TABLE records (key TEXT, generation INTEGER, id TEXT, xml TEXT NOT NULL)")
        db.execute("PRAGMA user_version = 2")
    server.deleted[2] = "2026-01-01"
    papers = await search_propylaeum_impl("rom")
    assert (len(papers), papers[0].verification_note) == (4, None)


async def test_unusable_index_file_is_explained(server, oai_cache_dir) -> None:
    oai_cache_dir.mkdir(parents=True)
    (oai_cache_dir / "oai-index.sqlite3").write_text("not a database " * 100)
    with pytest.raises(PaperSearchError, match="DAO_PAPER_SEARCH_CACHE_DIR"):
        await search_propylaeum_impl("rom")


# --- Updates ---------------------------------------------------------------


async def test_changes_are_fetched_after_a_day(server, oai_cache_dir) -> None:
    await search_propylaeum_impl("rom")
    server.put(6, 2026, day="2026-06-09")
    server.put(2, 2000, day="2026-06-09")
    server.deleted[1] = "2026-06-09"
    del server.records[1]
    server.requests.clear()
    assert len(await search_propylaeum_impl("rom")) == 5
    assert server.requests == []

    _age(oai_cache_dir, _DAY + 60)
    papers = await search_propylaeum_impl("rom")
    assert [p.year for p in papers] == [2026, 2015, 2014, 2013, 2000]
    assert all(p.verification_note is None for p in papers)
    # The day before the server's date at the start of the harvest.
    assert [r.get("from") for r in server.requests] == ["2026-06-09", None]


async def test_nothing_changed(server, oai_cache_dir) -> None:
    await search_propylaeum_impl("rom")
    _age(oai_cache_dir, _DAY + 60)
    assert await search_propylaeum_impl("xyzzy") == []


async def test_failed_update_is_visible_in_the_result(server, oai_cache_dir) -> None:
    await search_propylaeum_impl("rom")
    server.requests.clear()
    server.fail_after = 0
    _age(oai_cache_dir, 3 * _DAY)
    day = time.strftime("%Y-%m-%d", time.localtime(time.time() - 3 * _DAY))
    for _ in range(2):  # the second search does not try again so soon
        papers = await search_propylaeum_impl("rom")
        assert len(papers) == 5
        for paper in papers:
            assert f"local index of {day}" in (paper.verification_note or "")
            assert "HTTP 503" in (paper.verification_note or "")
    with pytest.raises(IncompleteSearchError, match=f"local index of {day}.*not an empty result"):
        await search_propylaeum_impl("xyzzy")
    assert len(server.requests) == 1

    server.fail_after = None
    _age(oai_cache_dir, 660)
    assert [p.verification_note for p in await search_propylaeum_impl("rom")] == [None] * 5


async def test_update_that_ends_early_is_not_complete(server, oai_cache_dir) -> None:
    await search_propylaeum_impl("rom")
    for number in (6, 7, 8):
        server.put(number, 2020, day="2026-06-10")
    server.announce = 1  # nine records, of which the last never comes
    _age(oai_cache_dir, 3 * _DAY)
    papers = await search_propylaeum_impl("rom")
    assert "ended the list of changes after 3 of 4 records" in (papers[0].verification_note or "")

    server.put(9, 2021, day="2026-06-10")
    server.announce = 0
    _age(oai_cache_dir, 660)
    papers = await search_propylaeum_impl("rom")
    assert (papers[0].year, papers[0].verification_note) == (2021, None)


async def test_update_that_lacks_one_record_of_many_is_not_complete(server, oai_cache_dir) -> None:
    await search_propylaeum_impl("rom")
    for number in range(6, 105):
        server.put(number, 2020, day="2026-06-10")
    server.announce = 1  # 99 of 100
    _age(oai_cache_dir, 3 * _DAY)
    papers = await search_propylaeum_impl("rom")
    assert "ended the list of changes after 99 of 100 records" in (papers[0].verification_note or "")

    server.put(105, 2021, day="2026-06-10")
    server.announce = 0
    _age(oai_cache_dir, 660)
    assert (await search_propylaeum_impl("rom"))[0].year == 2021


@pytest.mark.parametrize("fault", [{"announce_at_the_end": 1}, {"shift": True}])
async def test_missing_record_is_noticed(server, oai_cache_dir, fault) -> None:
    """The size grows on the last page, or a record comes twice and hides that another one is missing."""
    for number in range(6, 151):
        server.put(number, 2016)
    for name, value in fault.items():
        setattr(server, name, value)
    papers = await search_propylaeum_impl("rom", max_results=200)
    assert "did not send 1 of the records it announced" in (papers[0].verification_note or "")

    for name in fault:
        setattr(server, name, 0)
    _age(oai_cache_dir, _DAY + 60)
    assert (await search_propylaeum_impl("rom", max_results=200))[0].verification_note is None

    for number in range(200, 204):
        server.put(number, 2020, day="2026-06-10")
    for name, value in fault.items():
        setattr(server, name, value)
    _age(oai_cache_dir, _DAY + 60)
    papers = await search_propylaeum_impl("rom")
    assert "ended the list of changes after" in (papers[0].verification_note or "")


async def test_list_broken_off_without_an_announced_size(server, oai_cache_dir) -> None:
    server.announce_from = 99
    server.nothing_after = 4
    with pytest.raises(UpstreamError, match="ended the list after 4 of an unknown number of records"):
        await search_propylaeum_impl("rom")
    server.nothing_after = None
    assert len(await search_propylaeum_impl("rom")) == 5

    for number in (6, 7, 8):
        server.put(number, 2020, day="2026-06-10")
    server.nothing_after = 2
    _age(oai_cache_dir, 3 * _DAY)
    papers = await search_propylaeum_impl("rom")
    assert "ended the list of changes after 2 of an unknown number" in (papers[0].verification_note or "")

    # The next update starts from the same day again and finds the missing record.
    server.nothing_after = None
    _age(oai_cache_dir, 660)
    papers = await search_propylaeum_impl("rom")
    assert (len(papers), papers[0].verification_note) == (8, None)


async def test_interrupted_harvest_counts_on(server) -> None:
    server.deleted[1] = "2026-01-01"
    server.fail_after = 2
    with pytest.raises(httpx.HTTPStatusError):
        await search_propylaeum_impl("rom")
    server.fail_after = None
    papers = await search_propylaeum_impl("rom")
    assert (len(papers), papers[0].verification_note) == (4, None)


async def test_interrupted_harvest_counts_a_repeated_deletion_once(server) -> None:
    server.deleted[2] = "2026-01-01"
    server.fail_after = 1
    with pytest.raises(httpx.HTTPStatusError):
        await search_propylaeum_impl("rom")
    server.fail_after = None
    server.shift = True  # the deletion comes again, and record 3 does not come
    with pytest.raises(UpstreamError, match="ended the list after 4 of 5 records"):
        await search_propylaeum_impl("rom")


async def test_deleted_record_can_come_back(server, oai_cache_dir) -> None:
    server.deleted[2] = "2026-01-01"
    assert len(await search_propylaeum_impl("rom")) == 4
    del server.deleted[2]
    server.put(2, 2012, day="2026-06-10")
    _age(oai_cache_dir, _DAY + 60)
    assert len(await search_propylaeum_impl("rom")) == 5


async def test_repeated_token_does_not_loop(server) -> None:
    server.same_token = True
    for _ in range(2):
        with pytest.raises(UpstreamError, match="same page token twice"):
            await asyncio.wait_for(search_propylaeum_impl("rom"), 5)
    server.same_token = False
    assert len(await search_propylaeum_impl("rom")) == 5


async def test_maintenance_page_is_not_an_update_without_changes(server, oai_cache_dir) -> None:
    await search_propylaeum_impl("rom")
    server.requests.clear()
    server.maintenance_after = 0
    _age(oai_cache_dir, 3 * _DAY)
    for paper in await search_propylaeum_impl("rom"):
        assert "could not be updated" in (paper.verification_note or "")


async def test_maintenance_page_does_not_end_the_harvest(server) -> None:
    server.maintenance_after = 1
    with pytest.raises(UpstreamError, match="not an OAI-PMH record list"):
        await search_propylaeum_impl("rom")
    server.maintenance_after = None
    server.requests.clear()
    assert len(await search_propylaeum_impl("rom")) == 5
    assert server.requests[0].get("resumptionToken") == "offset=2"  # resumed


async def test_cut_and_outdated_list_says_both(server, oai_cache_dir) -> None:
    await search_propylaeum_impl("rom")
    server.fail_after = 0
    _age(oai_cache_dir, 3 * _DAY)
    for paper in await search_propylaeum_impl("rom", max_results=2):
        assert "could not be updated" in (paper.verification_note or "")
        assert "2 of 5 matches, newest first" in (paper.verification_note or "")


async def test_slow_update_is_visible_in_the_result(server, oai_cache_dir, monkeypatch) -> None:
    await search_propylaeum_impl("rom")
    _age(oai_cache_dir, _DAY + 60)
    monkeypatch.setattr(oai_index, "WAIT_SECONDS", 0.1)
    server.hold_after = 0
    papers = await search_propylaeum_impl("rom")
    assert "is still being updated" in (papers[0].verification_note or "")
    server.released.set()
    await _settle()
    assert (await search_propylaeum_impl("rom"))[0].verification_note is None


# --- IAA: several series, no reported deletions ----------------------------


@pytest.fixture
def iaa() -> Iterator[FakeServer]:
    fake = FakeServer("https://publications.iaa.org.il/atiqot/vol45/iss1/{}")
    for number in range(1, 4):
        fake.put(number, 2025)  # the day of upload
    with respx.mock:
        for series in ("atiqot", "cornerstone", "qadum"):
            link = f'<a href="https://publications.iaa.org.il/{series}/vol45/iss1/">Volume 45 (2004)</a>'
            respx.get(IAA_VOLUMES.format(series=series)).respond(200, text=link)
        respx.get(IAA_OAI).mock(side_effect=fake)
        yield fake


async def test_iaa_searches_all_series_by_default(iaa) -> None:
    papers = await search_iaa_impl("rom", year_from=2004, year_to=2004)
    assert len(papers) == 3  # each record once, although the fake server has it in every set
    assert {r["set"].removeprefix("publication:") for r in iaa.requests if "set" in r} == {
        "atiqot",
        "ha-esi",
        "ha_esi_bilingual_series",
        "ha_hebrew_series",
        "esi_english_series",
        "iaabookseries",
        "iaareports",
        "favissa",
        "cornerstone",
        "qadum",
    }


async def test_iaa_reports_the_error_of_the_first_series(iaa) -> None:
    """The jobs fail one after the other, some of them before the search goes on."""
    respx.get(IAA_VOLUMES.format(series="atiqot")).respond(500)
    respx.get(IAA_VOLUMES.format(series="qadum")).respond(404)
    iaa.fail_after = 0  # 503
    tasks = [oai_index._jobs().start(_oai_list(spec)) for spec in _resolve_set_specs("all")]
    await asyncio.wait(tasks)
    oai_index._jobs().start = lambda lst, again=False: oai_index._jobs().tasks[lst.key]
    with pytest.raises(httpx.HTTPStatusError, match="500"):
        await search_iaa_impl("rom")


async def test_iaa_progress_counts_series(iaa, monkeypatch) -> None:
    monkeypatch.setattr(oai_index, "WAIT_SECONDS", 0.1)
    iaa.hold_after = 0
    with pytest.raises(IncompleteSearchError, match="0 of 10 lists are complete"):
        await search_iaa_impl("rom")


async def test_iaa_is_harvested_again_after_a_month(iaa, oai_cache_dir) -> None:
    await search_iaa_impl("rom", collection="atiqot")
    del iaa.records[1]  # the server does not report this
    _age(oai_cache_dir, 2 * _DAY)
    assert len(await search_iaa_impl("rom", collection="atiqot")) == 3

    _age(oai_cache_dir, 30 * _DAY)
    iaa.requests.clear()
    # The old records stay in use while the new ones are being read.
    assert len(await search_iaa_impl("rom", collection="atiqot")) == 3
    await _settle()
    assert [("from" in r) for r in iaa.requests] == [True, False]
    assert len(await search_iaa_impl("rom", collection="atiqot")) == 2


async def test_iaa_index_is_not_replaced_by_an_empty_one(iaa, oai_cache_dir) -> None:
    await search_iaa_impl("rom", collection="atiqot")
    iaa.records.clear()
    _age(oai_cache_dir, 40 * _DAY)
    await search_iaa_impl("rom", collection="atiqot")
    await _settle()
    assert len(await search_iaa_impl("rom", collection="atiqot")) == 3


async def test_iaa_is_not_harvested_again_when_the_update_failed(iaa, oai_cache_dir) -> None:
    await search_iaa_impl("rom", collection="atiqot")
    iaa.requests.clear()
    iaa.fail_after = 0
    _age(oai_cache_dir, 40 * _DAY)
    papers = await search_iaa_impl("rom", collection="atiqot")
    assert "could not be updated" in (papers[0].verification_note or "")
    await _settle()
    assert len(iaa.requests) == 1


# --- OpenEdition: single journals ------------------------------------------


@pytest.fixture
def openedition() -> Iterator[FakeServer]:
    fake = FakeServer("https://journals.openedition.org/syria/{}")
    for number in range(1, 6):
        fake.put(number, 2010 + number)
    with respx.mock:
        respx.get(OPENEDITION_OAI).mock(side_effect=fake)
        yield fake


async def test_openedition_journals_are_searched_completely(openedition) -> None:
    papers = await search_openedition_impl("rom", collection="journals:syria, journals:rhr")
    assert len(papers) == 5
    assert papers[0].verification_note is None
    assert [r["set"] for r in openedition.requests if "set" in r] == ["journals:syria", "journals:rhr"]


async def test_openedition_set_too_long_for_the_index_is_read_in_part(openedition, monkeypatch) -> None:
    monkeypatch.setattr("dao_paper_search_mcp.adapters.openedition._MAX_INDEXED", 4)
    papers = await search_openedition_impl("rom", max_results=2, collection="books:pur")
    assert len(papers) == 2
    assert "only 2 of 5 records" in (papers[0].verification_note or "")


@pytest.mark.parametrize("announce_from", [2, 99])  # on the second page, or never
async def test_openedition_limit_holds_without_an_announced_size(openedition, monkeypatch, announce_from) -> None:
    monkeypatch.setattr("dao_paper_search_mcp.adapters.openedition._MAX_INDEXED", 4)
    openedition.announce_from = announce_from
    papers = await search_openedition_impl("rom", max_results=2, collection="books:pur")
    assert "records were searched" in (papers[0].verification_note or "")
    with oai_index._transaction() as db:
        assert db.execute("SELECT count(*) FROM records").fetchone()[0] == 0

    # The next search knows and does not try to index the set again.
    openedition.requests.clear()
    await search_openedition_impl("rom", max_results=2, collection="books:pur")
    assert len(openedition.requests) == 1


async def test_openedition_journal_may_grow_beyond_the_limit(openedition, monkeypatch, oai_cache_dir) -> None:
    """The limit is for the time a harvest takes. The index stays complete."""
    monkeypatch.setattr("dao_paper_search_mcp.adapters.openedition._MAX_INDEXED", 5)
    await search_openedition_impl("rom", collection="journals:syria")
    openedition.put(6, 2020, day="2026-06-10")
    _age(oai_cache_dir, _DAY + 60)
    papers = await search_openedition_impl("rom", collection="journals:syria")
    assert (len(papers), papers[0].verification_note) == (6, None)


async def test_openedition_update_longer_than_the_limit_is_completed(openedition, monkeypatch, oai_cache_dir) -> None:
    """It must not fail every day at the same point."""
    monkeypatch.setattr("dao_paper_search_mcp.adapters.openedition._MAX_INDEXED", 5)
    await search_openedition_impl("rom", collection="journals:syria")
    for number in range(6, 30):
        openedition.put(number, 2020, day="2026-06-10")
    _age(oai_cache_dir, _DAY + 60)
    papers = await search_openedition_impl("rom", max_results=50, collection="journals:syria")
    assert (len(papers), papers[0].verification_note) == (29, None)


async def test_openedition_journal_that_was_empty_and_is_too_long(openedition, monkeypatch, oai_cache_dir) -> None:
    records = dict(openedition.records)
    openedition.records.clear()
    assert await search_openedition_impl("rom", collection="journals:syria") == []
    openedition.records.update(records)
    monkeypatch.setattr("dao_paper_search_mcp.adapters.openedition._MAX_INDEXED", 4)
    _age(oai_cache_dir, _DAY + 60)
    papers = await search_openedition_impl("rom", max_results=2, collection="journals:syria")
    assert "only 2 of 5 records were searched" in (papers[0].verification_note or "")


async def test_openedition_empty_journal_is_indexed(openedition, oai_cache_dir) -> None:
    records = dict(openedition.records)
    openedition.records.clear()
    assert await search_openedition_impl("rom", collection="journals:syria") == []
    openedition.requests.clear()
    assert await search_openedition_impl("rom", collection="journals:syria") == []
    assert openedition.requests == []

    # Still empty a day later, then filled with records that carry an old date.
    _age(oai_cache_dir, _DAY + 60)
    assert await search_openedition_impl("rom", collection="journals:syria") == []
    openedition.records.update(records)
    _age(oai_cache_dir, _DAY + 60)
    assert len(await search_openedition_impl("rom", collection="journals:syria")) == 5


async def test_openedition_unknown_journal_is_an_error(openedition) -> None:
    """The server's answer is the same as for an empty journal."""
    openedition.records.clear()
    for _ in range(2):
        with pytest.raises(UpstreamError, match="has no set journals:siria"):
            await search_openedition_impl("rom", collection="journals:siria")


async def test_openedition_combines_only_journals(openedition) -> None:
    with pytest.raises(PaperSearchError, match="Only single journals"):
        await search_openedition_impl("rom", collection="books,journals:syria")
    assert openedition.requests == []


# --- Cache directory -------------------------------------------------------


@pytest.mark.parametrize(
    ("platform", "variable", "expected"),
    [
        ("darwin", None, "Library/Caches/dao-paper-search-mcp"),
        ("linux", None, ".cache/dao-paper-search-mcp"),
        ("linux", "XDG_CACHE_HOME", "xdg/dao-paper-search-mcp"),
        ("win32", "LOCALAPPDATA", "xdg/dao-paper-search-mcp"),
    ],
)
def test_cache_dir_follows_the_platform(platform, variable, expected, monkeypatch, tmp_path) -> None:
    for name in ("DAO_PAPER_SEARCH_CACHE_DIR", "XDG_CACHE_HOME", "LOCALAPPDATA"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr("sys.platform", platform)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    if variable:
        monkeypatch.setenv(variable, str(tmp_path / "xdg"))
    assert oai_index.cache_dir() == tmp_path / expected
