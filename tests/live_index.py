"""Helper for live tests of the catalogues that are searched in a local index."""

from __future__ import annotations

import time
from collections.abc import Awaitable, Callable
from typing import Any

from dao_paper_search_mcp.models import DAOPaper
from dao_paper_search_mcp.utils.oai import IncompleteSearchError


async def when_indexed(search: Callable[..., Awaitable[list[DAOPaper]]], *args: Any, **kwargs: Any) -> list[DAOPaper]:
    """Repeat a search until the first harvest is complete, as the error asks the caller to."""
    deadline = time.monotonic() + 300
    while True:
        try:
            return await search(*args, **kwargs)
        except IncompleteSearchError as exc:
            if "still being built" not in str(exc) or time.monotonic() > deadline:
                raise
