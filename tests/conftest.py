"""The local OAI-PMH index must never be the user's own."""

from __future__ import annotations

from pathlib import Path

import pytest


@pytest.fixture(scope="session")
def live_cache_dir(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Shared by the live tests, so that each catalogue is harvested once."""
    return tmp_path_factory.mktemp("live-index")


@pytest.fixture(autouse=True)
def oai_cache_dir(request: pytest.FixtureRequest, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    live = request.node.get_closest_marker("live")
    path: Path = request.getfixturevalue("live_cache_dir") if live else tmp_path / "cache"
    monkeypatch.setenv("DAO_PAPER_SEARCH_CACHE_DIR", str(path))
    return path
