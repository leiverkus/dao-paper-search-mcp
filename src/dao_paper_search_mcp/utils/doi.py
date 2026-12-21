"""DOI normalisation.

Each aggregator hands back DOIs in a slightly different envelope:
OpenAlex emits the resolver URL (``https://doi.org/10.x/y``), Crossref
the bare DOI, IAA an OAI ``info:doi/...`` URI, Zenon either bare or as a
``urls`` entry. Adapters used to carry a per-module ``_strip_doi_prefix``;
this module centralises that to keep normalisation consistent and to
make case-insensitive dedupe keys reliable.

The normalised form is lower-case, prefix-free, and starts with ``10.``.
Percent-encoding belongs to URLs, not to DOIs: it is undone when a DOI is
taken from a URL, and ``doi_url`` applies it when a link is built.
Any input that does not resolve to that form is treated as missing
(``None``).
"""

from __future__ import annotations

import re
from urllib.parse import quote, unquote

_PREFIXES: tuple[str, ...] = (
    "https://doi.org/",
    "http://doi.org/",
    "https://dx.doi.org/",
    "http://dx.doi.org/",
    "doi.org/",
    "dx.doi.org/",
    "info:doi/",
    "doi:",
)

# Query and fragment of a resolver URL. A final "#" is kept: it is the check
# character of many Wiley DOIs (``…3.0.co;2-#``), which are often not encoded.
_QUERY_OR_FRAGMENT_RE = re.compile(r"\?.+|#[^?].*")


def normalize_doi(value: str | None) -> str | None:
    """Return the bare, lower-cased DOI, or ``None`` if absent/invalid.

    DOIs are case-insensitive per the DOI Handbook; lower-casing makes
    dedupe keys reliable. Whitespace, empty strings, and inputs that do
    not resolve to a ``10.<registrant>/<suffix>`` form return ``None``.
    """
    if value is None:
        return None
    s = value.strip()
    if not s:
        return None
    lowered = s.lower()
    for prefix in _PREFIXES:
        if lowered.startswith(prefix):
            s = s[len(prefix) :]
            if prefix.endswith("doi.org/"):
                s = _QUERY_OR_FRAGMENT_RE.sub("", s, count=1)
            if prefix != "doi:":  # the others are URIs
                s = unquote(s)
            lowered = s.lower()
            break
    if not lowered.startswith("10."):
        return None
    return lowered


def doi_url(doi: str) -> str:
    """Return the resolver link for a normalised DOI.

    A suffix may contain characters such as ``#``, ``?``, ``<`` or ``%``,
    which would end or break the URL.
    """
    return "https://doi.org/" + quote(doi, safe="/:;()!$&'*,=@+")
