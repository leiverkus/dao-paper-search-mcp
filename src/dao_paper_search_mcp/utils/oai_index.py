"""Complete OAI-PMH lists on disk, so that a search covers all of a catalogue.

OAI-PMH servers cannot search (see ``utils/oai.py``), and reading a whole list
takes longer than a tool call may last. Each list is therefore read once,
stored in SQLite in the user's cache directory, and searched there.

- The first search of a list starts its harvest. The harvest goes on in the
  background when the call ends, and saves each page with the server's token
  for the next one, so that a later process can resume it.
- Until the list is complete, searches raise ``IncompleteSearchError`` with
  the progress. Partial matches are not returned: they would look complete.
- Once a day the next search first fetches what has changed. If that fails,
  the stored records are still searched; the papers then carry the date of the
  index in ``verification_note``, and finding nothing is an error.
- Servers that do not report deletions are read again completely every 30 days.
  The old records stay in use until the new ones are complete.

Several server processes can share the file. A lease per OAI server makes sure
that only one of them harvests it at a time, one request after the other.

Stored are the raw ``<record>`` elements. Adapters parse them at search time,
so a corrected parser does not need a new harvest.
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sqlite3
import sys
import time
import uuid
import weakref
import xml.etree.ElementTree as ET
import zlib
from collections.abc import AsyncIterator, Awaitable, Callable, Iterator, Sequence
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

import httpx

from ..errors import NOT_EMPTY, PaperSearchError, UpstreamError, describe_failure
from ..models import DAOPaper
from .oai import (
    SEE_THE_REST,
    IncompleteSearchError,
    Page,
    ResumptionTokenError,
    Tally,
    check_next_token,
    in_years,
    is_deleted,
    list_records_params,
    next_page_params,
    read_page,
    record_id,
    set_exists,
)

log = logging.getLogger(__name__)

WAIT_SECONDS = 40.0  # how long a search waits for a harvest; tool calls may last about 60 s
REFRESH_SECONDS = 24 * 3600.0
FULL_HARVEST_SECONDS = 30 * 24 * 3600.0
RETRY_SECONDS = 600.0  # after a failed update
_LEASE_SECONDS = 90.0  # renewed with every page
_LEASE_POLL_SECONDS = 1.0

_SCHEMA = """
CREATE TABLE lists (
    key TEXT PRIMARY KEY,
    url TEXT NOT NULL,
    generation INTEGER,             -- of the records in use, NULL until the first harvest is complete
    harvested_at REAL DEFAULT 0,    -- start of the last complete harvest
    refreshed_at REAL DEFAULT 0,    -- start of the last complete harvest or update
    changed_since TEXT,             -- "from" of the next update, NULL if that has to read the whole list
    missing INTEGER DEFAULT 0,      -- records that were announced, but not sent
    extra TEXT,
    failed_at REAL DEFAULT 0,
    failure TEXT,
    -- the harvest in progress, whose records have the next generation
    token TEXT,
    started_at REAL,
    next_changed_since TEXT,
    read INTEGER DEFAULT 0,
    total INTEGER
);
CREATE TABLE records (
    key TEXT, generation INTEGER, id TEXT,
    xml TEXT,                       -- NULL if the record is deleted, kept to count it once
    PRIMARY KEY (key, generation, id)
);
CREATE TABLE leases (url TEXT PRIMARY KEY, owner TEXT, renewed_at REAL);
"""
# Changes with the schema. An index with another version is built again.
_SCHEMA_VERSION = zlib.crc32(_SCHEMA.encode()) & 0x7FFFFFFF


class ListTooLongError(IncompleteSearchError):
    """The list has more records than ``OaiList.max_records``."""


class _LeaseLostError(Exception):
    """Another process took over, because this one was asleep for too long."""


@dataclass(frozen=True)
class OaiList:
    """One OAI-PMH list to keep on disk: a server, or one set of it."""

    service: str
    url: str
    headers: dict[str, str] = field(hash=False)
    set_spec: str | None = None
    timeout: float = 30.0
    reports_deletions: bool = True
    # Longer lists are not indexed, because the first harvest would take too long.
    # An index may grow beyond this: it stays complete, and updates are short.
    max_records: int | None = None
    # Data the parser needs besides the records, fetched with each update.
    # Must be JSON-serialisable.
    fetch_extra: Callable[[httpx.AsyncClient], Awaitable[Any]] | None = None

    @property
    def key(self) -> str:
        return f"{self.url} {self.set_spec or ''}".strip()


# --- Storage ---------------------------------------------------------------


def cache_dir() -> Path:
    """``DAO_PAPER_SEARCH_CACHE_DIR``, or a folder in the platform's cache directory."""
    if configured := os.getenv("DAO_PAPER_SEARCH_CACHE_DIR"):
        return Path(configured).expanduser()
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    elif sys.platform == "win32":
        base = Path(os.getenv("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.getenv("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "dao-paper-search-mcp"


def _index_path() -> Path:
    return cache_dir() / "oai-index.sqlite3"


@contextmanager
def _transaction() -> Iterator[sqlite3.Connection]:
    """A connection whose changes are saved together, or not at all.

    Readers take the write lock as well. That is short, and other processes wait for it.
    """
    path = _index_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=10, isolation_level=None)
    try:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN IMMEDIATE")
        if db.execute("PRAGMA user_version").fetchone()[0] != _SCHEMA_VERSION:
            for table in ("lists", "records", "leases"):
                db.execute(f"DROP TABLE IF EXISTS {table}")
            for statement in _SCHEMA.split(";"):
                db.execute(statement)
            db.execute(f"PRAGMA user_version = {_SCHEMA_VERSION}")
        yield db
        db.execute("COMMIT")
    except BaseException:
        if db.in_transaction:
            db.execute("ROLLBACK")
        raise
    finally:
        db.close()


def _state(lst: OaiList) -> sqlite3.Row:
    with _transaction() as db:
        db.execute("INSERT OR IGNORE INTO lists (key, url) VALUES (?, ?)", (lst.key, lst.url))
        row: sqlite3.Row = db.execute("SELECT * FROM lists WHERE key = ?", (lst.key,)).fetchone()
        return row


def _outdated(state: sqlite3.Row) -> bool:
    return bool(time.time() - state["refreshed_at"] > REFRESH_SECONDS)


def _failed_recently(state: sqlite3.Row) -> bool:
    return bool(time.time() - state["failed_at"] <= RETRY_SECONDS)


def _update_due(state: sqlite3.Row) -> bool:
    return _outdated(state) and not _failed_recently(state)


def _full_harvest_due(lst: OaiList, state: sqlite3.Row) -> bool:
    return not lst.reports_deletions and time.time() - state["harvested_at"] > FULL_HARVEST_SECONDS


def _renew_lease(db: sqlite3.Connection, lst: OaiList, owner: str) -> None:
    changed = db.execute(
        "UPDATE leases SET renewed_at = ? WHERE url = ? AND owner = ?", (time.time(), lst.url, owner)
    ).rowcount
    if not changed:
        raise _LeaseLostError


def _store(db: sqlite3.Connection, lst: OaiList, generation: int, records: list[ET.Element]) -> None:
    for record in records:
        xml = None if is_deleted(record) else ET.tostring(record, "unicode")
        db.execute("INSERT OR REPLACE INTO records VALUES (?, ?, ?, ?)", (lst.key, generation, record_id(record), xml))


def _day_before(response_date: str | None) -> str:
    """The day to pass as ``from`` next time. One day of overlap is harmless."""
    try:
        day = datetime.fromisoformat((response_date or "")[:10])
    except ValueError:
        day = datetime.now(UTC)
    return (day - timedelta(days=1)).strftime("%Y-%m-%d")


# --- Harvesting ------------------------------------------------------------


async def _get_page(client: httpx.AsyncClient, lst: OaiList, token: str | None, changed_since: str | None) -> Page:
    params = next_page_params(token) if token else list_records_params(lst.set_spec, changed_since)
    r = await client.get(lst.url, params=params, headers=lst.headers, timeout=lst.timeout)
    r.raise_for_status()
    page = read_page(r.text, lst.service)
    check_next_token(page.token, token, lst.service)
    return page


async def _fetch_extra(client: httpx.AsyncClient, lst: OaiList) -> str | None:
    return json.dumps(await lst.fetch_extra(client)) if lst.fetch_extra else None


def _discard_harvest(lst: OaiList, owner: str, generation: int, too_long: int | None = None) -> None:
    """Drop the harvest in progress. ``too_long`` records the size of a list that is not to be indexed."""
    with _transaction() as db:
        _renew_lease(db, lst, owner)
        db.execute("DELETE FROM records WHERE key = ? AND generation = ?", (lst.key, generation))
        db.execute(
            "UPDATE lists SET token = NULL, read = 0, total = ?, started_at = ? WHERE key = ?",
            (too_long, time.time(), lst.key),
        )


def _raise_if_too_long(lst: OaiList, size: int) -> None:
    if lst.max_records and size > lst.max_records:
        raise ListTooLongError(f"{lst.service}: {lst.set_spec} has {size} or more records, too many to index.")


def _has_records(lst: OaiList) -> bool:
    with _transaction() as db:
        return (
            db.execute("SELECT 1 FROM records WHERE key = ? AND xml NOT NULL LIMIT 1", (lst.key,)).fetchone()
            is not None
        )


async def _check_empty(client: httpx.AsyncClient, lst: OaiList) -> None:
    """Accept a list without records only if it is a set that exists.

    A mistyped collection must not look like a search without hits. A whole
    catalogue without records, or a set that had some before, is a fault of
    the server.
    """
    if lst.set_spec is None or _has_records(lst):
        raise UpstreamError(f"{lst.service} has no records.")
    if not await set_exists(
        client, lst.url, lst.set_spec, service=lst.service, headers=lst.headers, timeout=lst.timeout
    ):
        raise UpstreamError(f"{lst.service} has no set {lst.set_spec}. Check the name of the collection.")


async def _harvest_all(client: httpx.AsyncClient, lst: OaiList, owner: str) -> None:
    """Read the whole list, or the rest of it if an earlier harvest was cut short."""
    state = _state(lst)
    if time.time() - (state["started_at"] or 0) < FULL_HARVEST_SECONDS:
        _raise_if_too_long(lst, state["total"] or 0)  # found out earlier
    extra = await _fetch_extra(client, lst)
    generation = (state["generation"] or 0) + 1
    token: str | None = state["token"]
    resumed = token is not None
    tally = Tally()
    if resumed:
        with _transaction() as db:
            stored = db.execute("SELECT id FROM records WHERE key = ? AND generation = ?", (lst.key, generation))
            tally = Tally(state["total"] or 0, {row["id"] for row in stored})
    while True:
        try:
            page = await _get_page(client, lst, token, None)
        except ResumptionTokenError:
            if not resumed:
                raise
            log.info("%s: the stored token has expired, starting over", lst.key)
            token, resumed = None, False
            tally = Tally()
            continue
        tally.add(page, token)
        size = max(tally.read, tally.total)
        try:
            _raise_if_too_long(lst, size)
        except ListTooLongError:
            _discard_harvest(lst, owner, generation, too_long=size)
            raise
        with _transaction() as db:
            _renew_lease(db, lst, owner)
            if token is None:
                db.execute("DELETE FROM records WHERE key = ? AND generation = ?", (lst.key, generation))
                db.execute(
                    "UPDATE lists SET started_at = ?, next_changed_since = ? WHERE key = ?",
                    (time.time(), _day_before(page.response_date), lst.key),
                )
            _store(db, lst, generation, page.records)
            db.execute(
                "UPDATE lists SET token = ?, read = ?, total = ? WHERE key = ?",
                (page.token, tally.read, tally.total, lst.key),
            )
        token = page.token
        if token is None:
            break

    try:
        # A few records may vanish while the list is being read. The searches then say
        # so, and the next update reads the list again. More means that it was cut off.
        if not tally.complete and not 0 < tally.missing <= 0.01 * tally.total:
            raise UpstreamError(f"{lst.service} ended the list after {tally.extent}.")
        if not tally.read:
            await _check_empty(client, lst)
    except Exception:
        _discard_harvest(lst, owner, generation)
        raise
    with _transaction() as db:
        _renew_lease(db, lst, owner)
        db.execute(
            "UPDATE lists SET generation = ?, harvested_at = started_at, refreshed_at = started_at, "
            "changed_since = CASE WHEN read > 0 AND ? = 0 THEN next_changed_since END, missing = ?, "
            "extra = ?, read = 0, total = NULL, failed_at = 0 WHERE key = ?",
            (generation, tally.missing, tally.missing, extra, lst.key),
        )
        db.execute("DELETE FROM records WHERE key = ? AND generation <> ?", (lst.key, generation))
    log.info("%s: harvest complete, %d records", lst.key, tally.read)


async def _apply_changes(client: httpx.AsyncClient, lst: OaiList, owner: str) -> None:
    """Fetch what has changed since the last time. Can be repeated if cut short."""
    started_at = time.time()
    state = _state(lst)
    extra = await _fetch_extra(client, lst)
    page = await _get_page(client, lst, None, state["changed_since"])
    changed_since = _day_before(page.response_date)
    tally = Tally()
    token: str | None = None
    while True:
        tally.add(page, token)
        if not page.token and not tally.complete:
            raise UpstreamError(f"{lst.service} ended the list of changes after {tally.extent}.")
        with _transaction() as db:
            _renew_lease(db, lst, owner)
            _store(db, lst, state["generation"], page.records)
            if not page.token:
                db.execute(
                    "UPDATE lists SET refreshed_at = ?, changed_since = ?, extra = ?, failed_at = 0 WHERE key = ?",
                    (started_at, changed_since, extra, lst.key),
                )
                return
        token = page.token
        page = await _get_page(client, lst, token, None)


def _note_failure(lst: OaiList, exc: Exception) -> None:
    """Record why an update failed, for all lists of the server that need one.

    They are then not tried in turn while the server is down.
    """
    reason = describe_failure(exc)
    if reason is None:
        raise exc
    log.warning("%s: update failed: %s", lst.key, reason)
    with _transaction() as db:
        db.execute(
            "UPDATE lists SET failed_at = ?, failure = ? WHERE url = ? AND refreshed_at < ?",
            (time.time(), reason.removesuffix(NOT_EMPTY).strip(), lst.url, time.time() - REFRESH_SECONDS),
        )


class _Jobs:
    """The harvests of this process. asyncio objects belong to one event loop."""

    def __init__(self) -> None:
        self.locks: dict[str, asyncio.Lock] = {}
        self.tasks: dict[str, asyncio.Task[None]] = {}
        self.started: dict[str, tuple[float, int]] = {}  # time and records read at the start, for the ETA

    def start(self, lst: OaiList, *, again: bool = False) -> asyncio.Task[None]:
        """The running job for this list, or a new one."""
        task = self.tasks.get(lst.key)
        if task is None or task.done():
            task = asyncio.create_task(self._run(lst, again))
            task.add_done_callback(_log_failure)
            self.tasks[lst.key] = task
        return task

    async def _run(self, lst: OaiList, again: bool) -> None:
        async with self.locks.setdefault(lst.url, asyncio.Lock()):
            while True:
                try:
                    async with _lease(lst) as owner, httpx.AsyncClient() as client:
                        await self._work(client, lst, owner, again)
                    return
                except _LeaseLostError:
                    log.info("%s: another process took over", lst.key)

    async def _work(self, client: httpx.AsyncClient, lst: OaiList, owner: str, again: bool) -> None:
        # Another process may have done the work while this one waited for the lease.
        state = _state(lst)
        first = state["generation"] is None
        try:
            if (
                first
                or (again and _full_harvest_due(lst, state))
                or (state["changed_since"] is None and _update_due(state))
            ):
                self.started[lst.key] = (time.monotonic(), state["read"])
                await _harvest_all(client, lst, owner)
                state = _state(lst)
            if _update_due(state):
                await _apply_changes(client, lst, owner)
        except (httpx.HTTPError, PaperSearchError, ET.ParseError) as exc:
            # A set that was empty and is now too long is read in part, like any other long set.
            if first or (isinstance(exc, ListTooLongError) and not _has_records(lst)):
                raise
            _note_failure(lst, exc)


_jobs_by_loop: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, _Jobs] = weakref.WeakKeyDictionary()


def _jobs() -> _Jobs:
    return _jobs_by_loop.setdefault(asyncio.get_running_loop(), _Jobs())


def _log_failure(task: asyncio.Task[None]) -> None:
    if not task.cancelled() and (exc := task.exception()):
        log.warning("harvest stopped: %s: %s", type(exc).__name__, exc)


@asynccontextmanager
async def _lease(lst: OaiList) -> AsyncIterator[str]:
    """Wait until no other process is harvesting this server."""
    owner = uuid.uuid4().hex
    while True:
        now = time.time()
        with _transaction() as db:
            taken = db.execute(
                "INSERT INTO leases VALUES (?, ?, ?) ON CONFLICT (url) DO UPDATE "
                "SET owner = excluded.owner, renewed_at = excluded.renewed_at WHERE renewed_at < ?",
                (lst.url, owner, now, now - _LEASE_SECONDS),
            ).rowcount
        if taken:
            break
        await asyncio.sleep(_LEASE_POLL_SECONDS)
    try:
        yield owner
    finally:
        with _transaction() as db:
            db.execute("DELETE FROM leases WHERE url = ? AND owner = ?", (lst.url, owner))


# --- Searching -------------------------------------------------------------


def _progress(lists: Sequence[OaiList], states: list[sqlite3.Row]) -> str:
    """What to tell the caller while a first harvest is running."""
    service = lists[0].service
    done = f"{sum(s['generation'] is not None for s in states)} of {len(states)} lists are complete"
    eta = "in a minute or two"
    if len(states) == 1:
        read, total = states[0]["read"], states[0]["total"]
        done = f"{read} of {total or 'an unknown number of'} records have been read"
        began, read_before = _jobs().started.get(lists[0].key, (0.0, read))
        if total and read > read_before:
            remaining = (total - read) * (time.monotonic() - began) / (read - read_before)
            eta = f"in about {max(5, round(remaining, -1)):.0f} seconds"
    return (
        f"{service}: the local index is still being built, {done}. This is needed only once and goes on in the "
        f"background. Repeat the search {eta}. Nothing was searched yet; this is not an empty result."
    )


async def _bring_up_to_date(lists: Sequence[OaiList], wait_seconds: float) -> str | None:
    """Harvest or update what is needed. Returns a note if the index is incomplete or out of date."""
    jobs = _jobs()
    states = [_state(lst) for lst in lists]
    updated = [lst for lst, s in zip(lists, states, strict=True) if s["generation"] is None or _update_due(s)]
    if updated:
        tasks = [jobs.start(lst) for lst in updated]
        await asyncio.wait(tasks, timeout=wait_seconds, return_when=asyncio.FIRST_EXCEPTION)
        for task in tasks:  # in order, so that the same fault always gives the same error
            if task.done():
                task.result()
        states = [_state(lst) for lst in lists]
    if any(s["generation"] is None for s in states):
        raise IncompleteSearchError(_progress(lists, states))
    for lst, state in zip(lists, states, strict=True):
        # Only after an update, so that a failing harvest is tried once a day, not with every search.
        if lst in updated and _full_harvest_due(lst, state) and not _outdated(state):
            jobs.start(lst, again=True)

    notes = []
    if missing := sum(s["missing"] for s in states):
        notes.append(f"{lists[0].service}: the server did not send {missing} of the records it announced.")
    outdated = [s for s in states if _outdated(s)]
    if not outdated:
        return " ".join(notes) or None
    oldest = min(outdated, key=lambda s: s["refreshed_at"])
    day = datetime.fromtimestamp(oldest["refreshed_at"]).strftime("%Y-%m-%d")
    reason = f"could not be updated: {oldest['failure']}" if _failed_recently(oldest) else "is still being updated."
    notes.append(f"{lists[0].service}: from the local index of {day}, which {reason} Later changes are missing.")
    return " ".join(notes)


async def search_index(
    lists: Sequence[OaiList],
    to_paper: Callable[[ET.Element, Any], DAOPaper | None],
    *,
    max_results: int,
    year_from: int | None,
    year_to: int | None,
) -> list[DAOPaper]:
    """Search complete lists of one service, newest publications first.

    ``to_paper`` turns a record into a paper, or ``None`` if it does not match.
    Its second argument is what ``OaiList.fetch_extra`` returned. An empty
    result means that no record matches. If there are more than ``max_results``
    matches, the papers say so in ``verification_note``.
    """
    papers: dict[str, DAOPaper] = {}  # by record identifier, because a record can be in several sets
    try:
        note = await _bring_up_to_date(lists, WAIT_SECONDS)
        for lst in lists:
            with _transaction() as db:
                rows = db.execute(
                    "SELECT id, xml FROM records JOIN lists USING (key, generation) "
                    "WHERE key = ? AND xml NOT NULL ORDER BY id",
                    (lst.key,),
                ).fetchall()
            extra = json.loads(_state(lst)["extra"] or "null")
            for row in rows:
                paper = to_paper(ET.fromstring(row["xml"]), extra)
                if paper is not None and in_years(paper.year, year_from, year_to):
                    papers[row["id"]] = paper
    except (sqlite3.Error, OSError) as exc:
        raise PaperSearchError(
            f"The local index {_index_path()} could not be used ({exc}). If it is damaged, delete it. "
            f"DAO_PAPER_SEARCH_CACHE_DIR sets another directory. {NOT_EMPTY}"
        ) from exc
    if note and not papers:
        raise IncompleteSearchError(f"{note} Nothing matched in it, but this is not an empty result.")
    found = sorted(papers.values(), key=lambda p: p.year or 0, reverse=True)[:max_results]
    if len(found) < len(papers):
        cut = (
            f"{len(found)} of {len(papers)} matches, newest first; older ones, and possibly some of the last year "
            f"listed, are missing here. {SEE_THE_REST}"
        )
        note = f"{note} {cut}" if note else cut
    for paper in found:
        paper.verification_note = note
    return found
