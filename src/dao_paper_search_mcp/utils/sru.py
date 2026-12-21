"""Shared SRU handling for the BSZ (IxTheo) and K10plus (Gnomon) servers.

Both run the same software and were probed live on 2026-12-21
(``operation=explain`` plus test queries). What that showed:

- ``=`` is the only relation they accept for these indexes. ``all``, ``any``,
  ``<=`` and ``>=`` are refused with diagnostic 1/19. ``within`` is worse: it
  is accepted and matches nothing.
- The year index that takes ranges is ``pica.jhr``, and only the open form
  ``"2015-"`` is exact. ``"-2015"`` also returns later years, and closed ranges
  such as ``"2015-2020"`` mix in undated records. An upper bound is therefore
  written as ``not pica.jhr="2021-"``.
- They never send ``nextRecordPosition``, so the next page has to be worked
  out from ``numberOfRecords``.
- A refused query comes back as HTTP 200 with a ``diagnostics`` element.
"""

from __future__ import annotations

import re
import unicodedata
import xml.etree.ElementTree as ET

from ..errors import UpstreamError

_SRU_NS = {"zs": "http://www.loc.gov/zing/srw/"}
_PICA_NS = {"pica": "info:srw/schema/5/picaXML-v1.0"}

# PICA+ fields holding titles, persons, bodies, series, journals, subjects and
# abstracts, i.e. what the servers' word indexes are built from.
_TEXT_TAGS = ("021", "022", "027", "028", "029", "036", "039", "041", "044", "046", "047")


class SruDiagnosticError(UpstreamError):
    """The SRU server refused the query with a diagnostic."""

    def __init__(self, service: str, uri: str, message: str, details: str, cql: str) -> None:
        self.uri = uri
        self.code = uri.removeprefix("info:srw/diagnostic/")
        self.message = message
        self.details = details
        self.cql = cql
        text = f"{message} ({details})" if details else message
        super().__init__(f"{service} refused the query: {uri} {text}. CQL: {cql}")


def build_cql(index: str, query: str, year_from: int | None, year_to: int | None) -> str:
    """Build ``index="query"`` plus an optional inclusive year range."""
    # The servers AND the words themselves; a quote would end the CQL string.
    words = " ".join(re.sub(r'["\\]', " ", query).split())
    cql = f'{index}="{words}"'
    if year_from is not None:
        cql += f' and pica.jhr="{year_from}-"'
    if year_to is not None:
        cql += f' not pica.jhr="{year_to + 1}-"'
    return cql


def in_year_range(year: int | None, year_from: int | None, year_to: int | None) -> bool:
    """Check a parsed year against the bounds; undated fails once one is set."""
    if year_from is None and year_to is None:
        return True
    if year is None:
        return False
    return (year_from is None or year >= year_from) and (year_to is None or year <= year_to)


def fold(text: str) -> str:
    """Fold case, diacritics, ``ß`` and punctuation, as the servers' indexes do."""
    decomposed = unicodedata.normalize("NFKD", text.casefold())
    bare = "".join(c for c in decomposed if not unicodedata.combining(c))
    return " ".join(re.sub(r"[\W_]+", " ", bare).split())


def record_text(record: ET.Element) -> str:
    """Folded text of a record's title, person, series, subject and abstract fields."""
    parts = [
        sf.text or ""
        for df in record.findall("pica:datafield", _PICA_NS)
        if df.get("tag", "").startswith(_TEXT_TAGS)
        for sf in df.findall("pica:subfield", _PICA_NS)
    ]
    return fold(" ".join(parts))


def _child_text(el: ET.Element, name: str) -> str:
    # Matched by local name: SRU 1.1 and 1.2 use different diagnostic namespaces.
    for child in el:
        if child.tag.rsplit("}", 1)[-1] == name:
            return (child.text or "").strip()
    return ""


def parse_response(
    xml_text: str,
    *,
    service: str,
    cql: str = "",
    start_record: int = 1,
) -> tuple[list[ET.Element], int | None]:
    """Return the page's PICA records and the next ``startRecord``, if any.

    Raises ``SruDiagnosticError`` when the server refused the query and
    ``UpstreamError`` when the response is no search result. Zero hits is a
    valid result: ``([], None)``.
    """
    root = ET.fromstring(xml_text)

    diagnostics = root.find("zs:diagnostics", _SRU_NS)
    if diagnostics is not None:
        first = diagnostics[0] if len(diagnostics) else diagnostics
        raise SruDiagnosticError(
            service,
            uri=_child_text(first, "uri") or "(no code)",
            message=_child_text(first, "message") or "(no message)",
            details=_child_text(first, "details"),
            cql=cql,
        )

    total_text = (root.findtext("zs:numberOfRecords", namespaces=_SRU_NS) or "").strip()
    if not total_text.isdigit():
        raise UpstreamError(f"{service} sent a response without a hit count.")
    total = int(total_text)

    sent = root.findall("zs:records/zs:record", _SRU_NS)
    records = [r for el in sent if (r := el.find("zs:recordData/pica:record", _PICA_NS | _SRU_NS)) is not None]
    if total and not records:
        raise UpstreamError(f"{service} reports {total} hits but sent no readable records.")

    next_text = (root.findtext("zs:nextRecordPosition", namespaces=_SRU_NS) or "").strip()
    if next_text.isdigit():
        return records, int(next_text)
    next_start = start_record + len(sent)
    return records, next_start if next_start <= total else None
