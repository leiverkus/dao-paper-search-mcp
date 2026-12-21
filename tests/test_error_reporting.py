"""Failures must reach the MCP client as readable text, not as empty results.

The tool-level tests use a real in-process client: the SDK decides there what
text is passed on, so calling the adapters directly would prove nothing.
"""

from __future__ import annotations

import asyncio

import httpx
import pytest
import respx
from mcp import Client

from dao_paper_search_mcp.adapters.biorxiv import EUROPEPMC_API, search_biorxiv_impl
from dao_paper_search_mcp.adapters.crossref import CROSSREF_API
from dao_paper_search_mcp.adapters.iaa import IAA_OAI, IAA_VOLUMES, search_iaa_impl
from dao_paper_search_mcp.adapters.ixtheo import BSZ_SRU
from dao_paper_search_mcp.adapters.openedition import OPENEDITION_OAI, search_openedition_impl
from dao_paper_search_mcp.adapters.propylaeum import PROPYLAEUM_OAI, search_propylaeum_impl
from dao_paper_search_mcp.errors import UpstreamError, describe_failure
from dao_paper_search_mcp.resolvers.wikidata_author import GND_LOOKUP, WIKIDATA_SPARQL, resolve_author_impl
from dao_paper_search_mcp.server import PaperSearchServer, mcp
from dao_paper_search_mcp.utils import oai_index

from .test_sru import DIAGNOSTIC, ZERO_HITS


async def _call(name: str, server: PaperSearchServer = mcp, **arguments: object) -> tuple[bool, str]:
    async with Client(server) as client:
        result = await client.call_tool(name, arguments)
    return bool(result.is_error), " ".join(getattr(c, "text", "") for c in result.content)


# --- What the client sees ------------------------------------------------


async def test_missing_core_key_is_explained(monkeypatch) -> None:
    monkeypatch.delenv("CORE_API_KEY", raising=False)
    is_error, text = await _call("search_core", query="Josephus")
    assert is_error
    assert "CORE_API_KEY environment variable is not set" in text
    assert "https://core.ac.uk/services/api" in text


@respx.mock
async def test_sru_diagnostic_is_explained() -> None:
    respx.get(BSZ_SRU).respond(200, text=DIAGNOSTIC)
    is_error, text = await _call("search_ixtheo", query="Josua")
    assert is_error
    assert "info:srw/diagnostic/1/19 Unsupported relation" in text
    assert "not an empty result" in text


@respx.mock
async def test_zero_hits_is_no_error() -> None:
    respx.get(BSZ_SRU).respond(200, text=ZERO_HITS)
    is_error, _ = await _call("search_ixtheo", query="xyzzy")
    assert not is_error


@respx.mock
async def test_http_status_is_explained_without_the_url() -> None:
    respx.get(CROSSREF_API).respond(429)
    is_error, text = await _call("search_crossref", query="Josephus")
    assert is_error
    assert "api.crossref.org answered HTTP 429 Too Many Requests" in text
    assert "retry later" in text
    assert "mailto" not in text


@respx.mock
async def test_timeout_is_explained() -> None:
    respx.get(CROSSREF_API).mock(side_effect=httpx.ReadTimeout(""))
    is_error, text = await _call("search_crossref", query="Josephus")
    assert is_error
    assert "api.crossref.org did not answer in time" in text


async def test_a_bug_keeps_the_generic_message() -> None:
    server = PaperSearchServer("test")

    @server.tool()
    async def broken() -> str:
        raise KeyError("internal detail")

    is_error, text = await _call("broken", server=server)
    assert is_error
    assert text == "Error executing tool broken"


def test_describe_failure_covers_connection_and_format_errors() -> None:
    assert "ConnectError" in (describe_failure(httpx.ConnectError("no route")) or "")
    try:
        httpx.Response(200, text="<html>").json()
    except ValueError as exc:
        assert "could not be read" in (describe_failure(exc) or "")


# --- Services that report errors with HTTP 200 ---------------------------


def _oai_error(code: str) -> str:
    return (
        '<OAI-PMH xmlns="http://www.openarchives.org/OAI/2.0/">'
        f'<responseDate>2026-12-21T14:00:13Z</responseDate><error code="{code}">reason</error></OAI-PMH>'
    )


ATIQOT_VOLUMES = '<a href="https://publications.iaa.org.il/atiqot/vol116/iss1/">Volume 116 (2024)</a>'

OAI_ADAPTERS = [
    pytest.param(search_iaa_impl, IAA_OAI, id="iaa"),
    pytest.param(search_propylaeum_impl, PROPYLAEUM_OAI, id="propylaeum"),
    pytest.param(search_openedition_impl, OPENEDITION_OAI, id="openedition"),
]


@pytest.mark.parametrize(("search", "url"), OAI_ADAPTERS)
@respx.mock
async def test_oai_error_raises(search, url) -> None:
    respx.get(IAA_VOLUMES.format(series="atiqot")).respond(200, text=ATIQOT_VOLUMES)
    respx.get(url).respond(200, text=_oai_error("badArgument"))
    with pytest.raises(UpstreamError, match="badArgument: reason"):
        await search("Negev")


@respx.mock
async def test_oai_no_records_match_is_empty() -> None:
    respx.get(OPENEDITION_OAI).respond(200, text=_oai_error("noRecordsMatch"))
    assert await search_openedition_impl("Negev") == []


@respx.mock
async def test_index_under_construction_is_explained(monkeypatch) -> None:
    async def slow(_: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1)
        return httpx.Response(503)

    monkeypatch.setattr(oai_index, "WAIT_SECONDS", 0.05)
    respx.get(PROPYLAEUM_OAI).mock(side_effect=slow)
    is_error, text = await _call("search_propylaeum", query="Negev")
    assert is_error
    assert "the local index is still being built" in text
    assert "not an empty result" in text


@respx.mock
async def test_europe_pmc_error_raises() -> None:
    respx.get(EUROPEPMC_API).respond(200, json={"errCode": 404, "errMsg": "No search criteria provided."})
    with pytest.raises(UpstreamError, match="404 No search criteria provided"):
        await search_biorxiv_impl("x")


@respx.mock
async def test_author_lookup_does_not_report_an_outage_as_no_match() -> None:
    respx.get(WIKIDATA_SPARQL).respond(503)
    respx.get(GND_LOOKUP).respond(200, json={"member": []})
    result = await resolve_author_impl("Definitely Not Real Scholar")
    assert result.source == "unresolved"
    assert "Wikidata could not be queried" in (result.verification_note or "")
    assert "No match" not in (result.verification_note or "")


@respx.mock
async def test_author_found_in_gnd_mentions_the_wikidata_outage() -> None:
    respx.get(WIKIDATA_SPARQL).respond(503)
    respx.get(GND_LOOKUP).respond(200, json={"member": [{"preferredName": "Scholar, Some", "gndIdentifier": "9"}]})
    result = await resolve_author_impl("Some Scholar")
    assert result.gnd_id == "9"
    assert "Wikidata could not be queried" in (result.verification_note or "")
