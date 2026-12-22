"""W4 loader tests for local gameta thumbnail resolution (no network access)."""

from __future__ import annotations

import socket
from pathlib import Path
from typing import Any

from planet.data.loader import PlanetDataLoader


def test_gameta_img_hits_alias_missing_fallback_and_no_network(
    loader: PlanetDataLoader, monkeypatch: Any
) -> None:
    catalog = loader.get_gameta_items()
    assert isinstance(catalog, dict) and len(catalog) == 1879
    assert isinstance(catalog["树胶"], str) and catalog["树胶"]

    for name in ("树胶", "草鱼", "白冰凌花"):
        assert loader.gameta_img(name) == name
        assert loader.gameta_img_name(name) == name
        path = loader.resolve_img_path(name)
        assert path is not None and path.is_file()
        assert "resources" in path.parts and "img" in path.parts

    # Alias resolution comes from resources/data/alias.yaml, then requires a local image.
    assert loader.get_alias_map()["西红柿"] == "番茄"
    assert loader.get_alias_map()["胶"] == "树胶"
    assert loader.gameta_img("西红柿") == "番茄"
    assert loader.gameta_img_name("西红柿") == "番茄"
    assert loader.gameta_img("胶") == "树胶"

    # Missing from the gameta catalog returns None even when a local manifest image exists;
    # callers such as publish_shop_items fall back to resolve_img_path().
    assert "和煦花果茶" not in catalog
    assert loader.gameta_img("和煦花果茶") is None
    assert loader.resolve_img_path("和煦花果茶") is not None

    for missing in ("", "   ", "不存在的物品", None):
        assert loader.gameta_img(missing) is None
        assert loader.gameta_img_name(missing) is None

    # Prove the lookup path is fully local: any socket connect would fail the test.
    def fail_network(*args: Any, **kwargs: Any) -> Any:
        raise AssertionError("gameta_img must not access the network")

    monkeypatch.setattr(socket, "create_connection", fail_network)
    monkeypatch.setattr(socket.socket, "connect", fail_network)
    assert loader.gameta_img("树胶") == "树胶"
    assert loader.gameta_img_name("西红柿") == "番茄"


def test_gameta_img_img_name_alias_and_catalog_image_requirement(
    loader: PlanetDataLoader, monkeypatch: Any
) -> None:
    # IMG_NAME_ALIAS entry whose alias target is absent from the bundled gameta catalog.
    assert loader.gameta_img("梦幻百香满溢杯") is None
    assert loader.resolve_img_path("梦幻百香满溢杯") is not None
    monkeypatch.setattr(loader, "get_gameta_items", lambda: {"梦幻百香溢满杯": "1"})
    assert loader.gameta_img("梦幻百香满溢杯") == "梦幻百香溢满杯"
    assert loader.gameta_img_name("梦幻百香满溢杯") == "梦幻百香溢满杯"

    # Canonical alias from alias.yaml (西红柿 -> 番茄) when the catalog contains it and the image exists.
    monkeypatch.setattr(loader, "get_gameta_items", lambda: {"番茄": "2"})
    assert loader.gameta_img("西红柿") == "番茄"
    assert loader.gameta_img_name("西红柿") == "番茄"

    # A catalog entry without a resolvable local image must fall back to None.
    monkeypatch.setattr(loader, "get_gameta_items", lambda: {"没有本地图片": "3"})
    assert loader.gameta_img("没有本地图片") is None
    assert loader.gameta_img_name("没有本地图片") is None


def test_gameta_items_missing_invalid_or_non_dict_file_falls_back(
    tmp_path: Path,
) -> None:
    missing_loader = PlanetDataLoader(tmp_path)
    assert missing_loader.get_gameta_items() == {}
    assert missing_loader.gameta_img("树胶") is None

    resources = tmp_path / "resources"
    data_dir = resources / "data"
    data_dir.mkdir(parents=True)
    (data_dir / "gameta-items.json").write_text('["not", "a", "dict"]', encoding="utf-8")
    non_dict_loader = PlanetDataLoader(resources)
    assert non_dict_loader.get_gameta_items() == {}
    assert non_dict_loader.gameta_img("树胶") is None

    (data_dir / "gameta-items.json").write_text("{broken json", encoding="utf-8")
    broken_loader = PlanetDataLoader(resources)
    assert broken_loader.get_gameta_items() == {}
    assert broken_loader.gameta_img("树胶") is None

    (data_dir / "gameta-items.json").write_text('{"树胶": "1"}', encoding="utf-8")
    dict_loader = PlanetDataLoader(resources)
    assert dict_loader.get_gameta_items() == {"树胶": "1"}
    # The temp resources directory has no img-manifest / img files, so resolution still returns None.
    assert dict_loader.gameta_img("树胶") is None
