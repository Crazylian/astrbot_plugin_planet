"""Data schema tests aligned with upstream Planet-Plugin `tests/data-schema.test.mjs`."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

import pytest
import yaml

ROOT = Path(__file__).resolve().parents[1]
RESOURCES = ROOT / "resources"
DATA_DIR = RESOURCES / "data"
FULL_DIR = RESOURCES / "data-full"
IMG_DIR = RESOURCES / "img"

STATIC_ARRAY_FILES = (
    "recipes.json",
    "items.json",
    "neighbors.json",
    "islands.json",
    "crossbreed.json",
    "guides.json",
    "codes.json",
)

FULL_JSON_FILES = (
    "catalog.json",
    "creatures.json",
    "crops.json",
    "flowers.json",
    "island-maps.json",
    "neighbors.json",
    "recipes.json",
    "ref_starsea.json",
)


def _load_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


@pytest.mark.parametrize(
    "relative_path",
    [
        *(f"data/{name}" for name in STATIC_ARRAY_FILES),
        "data/shop.json",
        "data/alias.yaml",
        "data/device.yaml",
        *(f"data-full/{name}" for name in FULL_JSON_FILES),
        "img-manifest.json",
        "ATTRIBUTION.md",
    ],
)
def test_required_resource_files_exist(relative_path: str) -> None:
    path = RESOURCES / relative_path
    assert path.is_file(), f"missing resource file: {relative_path}"


@pytest.mark.parametrize("file_name", FULL_JSON_FILES)
def test_all_data_full_json_files_are_valid_json(file_name: str) -> None:
    parsed = _load_json(FULL_DIR / file_name)
    assert isinstance(parsed, dict)


@pytest.mark.parametrize("file_name", STATIC_ARRAY_FILES)
def test_static_dataset_has_valid_source_verified_metadata_on_every_entry(file_name: str) -> None:
    """Mirrors upstream data-schema test: metadata is present on every static entry."""
    raw = _load_json(DATA_DIR / file_name)
    assert isinstance(raw, list), f"{file_name} must be a JSON array"
    assert raw, f"{file_name} must not be empty"
    for item in raw:
        assert isinstance(item, dict), f"{file_name} entries must be objects"
        assert isinstance(item.get("id"), str) and item["id"], f"{file_name} missing id"
        assert isinstance(item.get("name"), str) and item["name"], f"{file_name} missing name"
        assert isinstance(item.get("aliases"), list), f"{file_name} aliases must be array"
        assert isinstance(item.get("category"), str) and item["category"], f"{file_name} missing category"
        assert isinstance(item.get("source"), str) and item["source"], f"{file_name} missing source"
        assert item.get("verified") not in (None, ""), f"{file_name} missing verified"
        assert isinstance(item.get("updatedAt"), str) and item["updatedAt"], f"{file_name} missing updatedAt"


@pytest.mark.parametrize(
    ("file_name", "expected_count"),
    [
        ("recipes.json", 12),
        ("items.json", 27),
        ("neighbors.json", 7),
        ("islands.json", 5),
        ("crossbreed.json", 6),
        ("guides.json", 7),
        ("codes.json", 12),
    ],
)
def test_static_dataset_counts_and_unique_ids(file_name: str, expected_count: int) -> None:
    raw = _load_json(DATA_DIR / file_name)
    assert len(raw) == expected_count
    ids = [item["id"] for item in raw]
    assert len(ids) == len(set(ids)), f"{file_name} ids must be unique"


def test_guides_json_covers_days_1_through_7() -> None:
    guides = _load_json(DATA_DIR / "guides.json")
    days = sorted(g["day"] for g in guides)
    assert days == [1, 2, 3, 4, 5, 6, 7]
    for guide in guides:
        assert isinstance(guide.get("tasks"), list) and guide["tasks"]
        assert all(isinstance(t, dict) and t.get("title") for t in guide["tasks"])
        assert isinstance(guide.get("pitfalls"), list)


def test_static_recipes_json_contains_unrecorded_effect_placeholder_handling() -> None:
    """Mirrors upstream data-schema test for explicit `效果未记录` handling."""
    recipes = _load_json(DATA_DIR / "recipes.json")
    unrecorded = [
        recipe
        for recipe in recipes
        if any(effect.get("name") == "效果未记录" for effect in (recipe.get("effects") or []))
    ]
    assert unrecorded, "static recipes.json should include explicit 效果未记录 handling"
    for recipe in recipes:
        assert isinstance(recipe.get("slots"), list) and recipe["slots"]
        for slot in recipe["slots"]:
            assert isinstance(slot.get("anyOf"), list) and slot["anyOf"]


def test_static_codes_and_crossbreed_have_expected_fields() -> None:
    codes = _load_json(DATA_DIR / "codes.json")
    for code in codes:
        assert isinstance(code.get("code"), str) and code["code"]
        assert code.get("origin")
        assert code.get("status") in ("active", "expired", "pending")
        assert isinstance(code.get("aliases"), list)
        assert code.get("note") is None or isinstance(code["note"], str)
        assert code.get("validUntil") is None or isinstance(code["validUntil"], str)

    crossbreed = _load_json(DATA_DIR / "crossbreed.json")
    for item in crossbreed:
        assert isinstance(item.get("inputs"), list) and item["inputs"]
        assert isinstance(item.get("outputs"), list) and item["outputs"]
        assert item.get("layout")

    shop = _load_json(DATA_DIR / "shop.json")
    assert isinstance(shop, dict)
    for key in ("glennShop", "tvShopping", "gachaPool"):
        assert isinstance(shop.get(key), dict)
        assert shop[key].get("source")
        assert shop[key].get("verified")


def test_yaml_configs_are_valid_and_useful() -> None:
    aliases = yaml.safe_load((DATA_DIR / "alias.yaml").read_text(encoding="utf-8"))
    assert isinstance(aliases, dict) and len(aliases) >= 10
    for canonical, values in aliases.items():
        assert isinstance(canonical, str) and canonical
        assert isinstance(values, list) and values
        assert all(isinstance(v, str) and v for v in values)
    assert "竹笋" in aliases and "笋" in aliases["竹笋"]

    device = yaml.safe_load((DATA_DIR / "device.yaml").read_text(encoding="utf-8"))
    assert isinstance(device, dict)
    for key in ("productName", "productType", "modelName", "osVersion", "deviceInfo", "board"):
        assert isinstance(device.get(key), str) and device[key]


def test_full_catalog_counts_categories_and_items() -> None:
    catalog = _load_json(FULL_DIR / "catalog.json")
    assert catalog["count"] == len(catalog["items"]) == 2186
    assert sum(category["count"] for category in catalog["categories"]) == 2186
    for category in catalog["categories"]:
        assert category["id"] and category["name"]
        assert sum(sub["count"] for sub in category["subcategories"]) == category["count"]

    known_categories = {category["name"] for category in catalog["categories"]}
    item_ids: list[str] = []
    for item in catalog["items"]:
        assert isinstance(item.get("id"), str) and item["id"]
        assert isinstance(item.get("name"), str) and item["name"]
        assert item.get("category") in known_categories
        assert isinstance(item.get("subcategory"), str) and item["subcategory"]
        assert item.get("quality") in ("白色", "蓝色", "紫色", "金色", "幻彩")
        assert item.get("source")
        item_ids.append(item["id"])
    assert len(item_ids) == len(set(item_ids))


def test_full_recipes_contains_162_dishes_with_ingredient_structure() -> None:
    recipes = _load_json(FULL_DIR / "recipes.json")
    assert recipes["count"] == len(recipes["items"]) == 162
    qualities: Counter[str] = Counter()
    for recipe in recipes["items"]:
        assert isinstance(recipe.get("name"), str) and recipe["name"]
        assert isinstance(recipe.get("aliases"), list)
        assert recipe.get("category")
        assert recipe.get("cooker") is None or (isinstance(recipe["cooker"], str) and recipe["cooker"])
        assert recipe.get("quality") in ("S", "A", "B")
        qualities[recipe["quality"]] += 1
        assert isinstance(recipe.get("description"), str)
        ingredients = recipe.get("ingredients")
        assert isinstance(ingredients, list)
        for ingredient in ingredients:
            assert isinstance(ingredient.get("names"), list) and ingredient["names"]
            assert all(isinstance(name, str) and name for name in ingredient["names"])
    assert qualities == Counter({"A": 63, "B": 61, "S": 38})
    no_ingredient = [recipe for recipe in recipes["items"] if not recipe["ingredients"]]
    assert len(no_ingredient) == 8 and all(recipe.get("category") == "奇迹盛宴" for recipe in no_ingredient)
    names = [recipe["name"] for recipe in recipes["items"]]
    assert names.count("和煦花果茶") == 1
    # Upstream keeps duplicate-name recipes for search mode (same-name variants are legal).
    assert names.count("谷物粥") == 2


def test_full_flowers_neighbors_crops_creatures_are_consistent() -> None:
    flowers = _load_json(FULL_DIR / "flowers.json")
    assert flowers["flowerCount"] == len(flowers["flowers"]) == 87
    assert flowers["crossbreedCount"] == len(flowers["crossbreed"]) == 48
    flower_names = {flower["name"] for flower in flowers["flowers"]}
    assert len(flower_names) == 87
    for flower in flowers["flowers"]:
        assert flower.get("name") and flower.get("family")
        assert isinstance(flower.get("colors"), list) and flower["colors"]
        assert flower.get("grade") in ("S", "A", "B", "C")
    for cross in flowers["crossbreed"]:
        assert cross.get("result") in flower_names
        assert cross.get("family")
        assert isinstance(cross.get("parents"), list) and len(cross["parents"]) == 2
        assert all(parent in flower_names for parent in cross["parents"])

    neighbors = _load_json(FULL_DIR / "neighbors.json")
    assert neighbors["count"] == len(neighbors["items"]) == 12
    assert len({n["name"] for n in neighbors["items"]}) == 12
    for neighbor in neighbors["items"]:
        assert neighbor.get("name")
        assert neighbor.get("origin") is None or isinstance(neighbor["origin"], str)
        assert neighbor.get("birthday") and neighbor.get("job")
        assert isinstance(neighbor.get("likes"), list) and neighbor["likes"]
        assert all(isinstance(like, dict) and like.get("name") for like in neighbor["likes"])
        guide = neighbor.get("giftGuide")
        assert isinstance(guide, dict)
        assert set(guide) >= {"功能", "喜爱", "好感", "反感"}

    crops = _load_json(FULL_DIR / "crops.json")
    assert crops["kindCount"] == len(crops["crops"]) == 17
    assert crops["varietyCount"] == sum(len(group["varieties"]) for group in crops["crops"]) == 85
    variety_names: list[str] = []
    for group in crops["crops"]:
        assert group.get("kind")
        assert group.get("variantCount") == len(group["varieties"])
        for variety in group["varieties"]:
            assert variety.get("name") and variety.get("variant") and variety.get("quality")
            variety_names.append(variety["name"])
    assert len(variety_names) == len(set(variety_names)) == 85

    creatures = _load_json(FULL_DIR / "creatures.json")
    assert creatures["count"] == len(creatures["items"]) == 317
    subcategories = Counter(item["subcategory"] for item in creatures["items"])
    assert subcategories == Counter({"水生生物": 139, "陆地生物": 96, "海岸生物": 82})
    for creature in creatures["items"]:
        assert creature.get("id") and creature.get("name")
        assert creature.get("quality")


def test_full_island_maps_and_starsea_reference() -> None:
    island_maps = _load_json(FULL_DIR / "island-maps.json")
    assert len(island_maps["regions"]) == 3
    codes = []
    island_names: list[str] = []
    for region in island_maps["regions"]:
        codes.append(region["code"])
        assert region.get("name") and region.get("season")
        assert isinstance(region.get("resources"), list) and region["resources"]
        assert region.get("unlockNote")
        assert len(region["islands"]) == 12
        for island in region["islands"]:
            assert isinstance(island.get("no"), int) and 1 <= island["no"] <= 12
            assert island.get("name") and island.get("specialty")
            island_names.append(island["name"])
    assert codes == ["H83", "H84", "T31"]
    assert len(island_names) == len(set(island_names)) == 36

    starsea = _load_json(FULL_DIR / "ref_starsea.json")
    assert len(starsea["maps"]) == 3
    assert len(starsea["species"]) == 180
    assert len(starsea["point_types"]) == 11
    assert starsea.get("version")
    for ref_map in starsea["maps"]:
        assert ref_map.get("code") and ref_map.get("name")
        assert isinstance(ref_map.get("points"), list) and ref_map["points"]
    for species in starsea["species"]:
        assert species.get("id") and species.get("name")
        assert species.get("kind")

    from planet.data.starsea import NEIGHBORS, REGIONS

    assert len(REGIONS) == 3
    assert sum(len(region["islands"]) for region in REGIONS) == 36
    assert sum(len(values) for values in NEIGHBORS.values()) > 0


def test_img_manifest_references_existing_files_and_covers_core_entities(loader: Any) -> None:
    manifest = _load_json(RESOURCES / "img-manifest.json")
    assert isinstance(manifest, dict) and len(manifest) == 2239
    assert loader.get_img_manifest() == manifest
    assert all(isinstance(key, str) and key for key in manifest)
    assert all(isinstance(value, str) and value for value in manifest.values())
    assert all(value.endswith(".webp") for value in manifest.values())
    assert all("/" not in value and "\\" not in value for value in manifest.values())
    missing = [value for value in manifest.values() if not (IMG_DIR / value).is_file()]
    assert missing == []
    img_files = {path.name for path in IMG_DIR.glob("*.webp")}
    assert set(manifest.values()) <= img_files
    assert len(img_files) >= len(set(manifest.values()))

    for name in ("和煦花果茶", "草鱼", "白冰凌花", "番茄", "云果", "树胶"):
        assert name in manifest, f"image manifest missing key entity {name}"
        path = loader.get_img_path(name)
        assert path is not None and path.is_file()

    # Every recipe/flower/creature/neighbor/crop entity must have a manifest image.
    required_names: list[str] = []
    recipes = _load_json(FULL_DIR / "recipes.json")["items"]
    required_names.extend(recipe["name"] for recipe in recipes)
    required_names.extend(flower["name"] for flower in _load_json(FULL_DIR / "flowers.json")["flowers"])
    required_names.extend(creature["name"] for creature in _load_json(FULL_DIR / "creatures.json")["items"])
    required_names.extend(neighbor["name"] for neighbor in _load_json(FULL_DIR / "neighbors.json")["items"])
    for group in _load_json(FULL_DIR / "crops.json")["crops"]:
        required_names.extend(variety["name"] for variety in group["varieties"])
    assert [name for name in required_names if name not in manifest] == []

    catalog_items = _load_json(FULL_DIR / "catalog.json")["items"]
    catalog_missing = [item["name"] for item in catalog_items if item["name"] not in manifest]
    assert len(catalog_missing) <= 3, f"unexpected catalog items without image: {catalog_missing}"
