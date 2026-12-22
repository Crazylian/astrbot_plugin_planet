"""Shared pytest fixtures. Every test runs offline with isolated temporary storage."""

from __future__ import annotations

from typing import Any

import pytest

from planet.config import PluginConfig
from planet.data.loader import PlanetDataLoader
from planet.http_client import AsyncHttpClient
from planet.storage import JsonStore
from tests.support import ROOT, make_http_client
from tests.support import make_ctx as _make_ctx
from tests.support import make_source_ctx as _make_source_ctx


@pytest.fixture(scope="session")
def repo_root() -> Any:
    return ROOT


@pytest.fixture(scope="session")
def resources_dir(repo_root: Any) -> Any:
    return repo_root / "resources"


@pytest.fixture
def loader(resources_dir: Any) -> PlanetDataLoader:
    return PlanetDataLoader(resources_dir)


@pytest.fixture
def config() -> PluginConfig:
    return PluginConfig()


@pytest.fixture
def make_config() -> Any:
    def _factory(**kwargs: Any) -> PluginConfig:
        return PluginConfig.from_mapping(kwargs)

    return _factory


@pytest.fixture
def store(tmp_path: Any) -> JsonStore:
    return JsonStore(tmp_path / "plugin_data")


@pytest.fixture
def make_http() -> Any:
    def _factory(responder: Any) -> tuple[AsyncHttpClient, Any]:
        return make_http_client(responder)

    return _factory


@pytest.fixture
def make_ctx() -> Any:
    return _make_ctx


@pytest.fixture
def make_source_ctx() -> Any:
    return _make_source_ctx
