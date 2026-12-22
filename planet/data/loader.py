"""Static JSON/YAML and watermark-free image loader for astrbot_plugin_planet."""

from __future__ import annotations

import base64
import io
import json
import logging
import mimetypes
import re
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

from ..fuzzy import build_alias_map

logger = logging.getLogger("astrbot_plugin_planet")

IMG_NAME_ALIAS: dict[str, str] = {
    "梦幻百香满溢杯": "梦幻百香溢满杯",
    "阳光波波蛋糕": "阳光菠菠蛋糕",
}

_PAREN_RE = re.compile(r"[（(].*?[)）]")
_BRACKET_RE = re.compile(r"[【\[].*?[】\]]")
_COUNT_RE = re.compile(r"\s*[x×]\s*\d+\s*$", re.I)
_SPACE_RE = re.compile(r"\s+")


def default_resources_dir() -> Path:
    return Path(__file__).resolve().parents[2] / "resources"


class PlanetDataLoader:
    """Loads bundled data-full/*.json, data/*.json, YAML configs, and image manifest."""

    def __init__(self, resources_dir: Path | None = None) -> None:
        self.resources_dir = Path(resources_dir) if resources_dir else default_resources_dir()
        self.data_full_dir = self.resources_dir / "data-full"
        self.data_dir = self.resources_dir / "data"
        self.img_dir = self.resources_dir / "img"
        self.common_img_dir = self.resources_dir / "common" / "images"
        self._full_cache: dict[str, Any] = {}
        self._static_cache: dict[str, Any] = {}
        self._manifest: dict[str, str] | None = None
        self._alias_map: dict[str, str] | None = None
        self._device_cfg: dict[str, Any] | None = None

    def load_full(self, name: str, fallback: Any = None) -> Any:
        if name in self._full_cache:
            return self._full_cache[name]
        p = self.data_full_dir / f"{name}.json"
        if not p.exists():
            return fallback
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            self._full_cache[name] = data
            return data
        except Exception as exc:
            logger.warning("Failed to load data-full/%s.json: %s", name, exc)
            return fallback

    def load_static(self, filename: str, fallback: Any = None) -> Any:
        if filename in self._static_cache:
            return self._static_cache[filename]
        p = self.data_dir / filename
        if not p.exists():
            return fallback
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
            self._static_cache[filename] = data
            return data
        except Exception as exc:
            logger.warning("Failed to load data/%s: %s", filename, exc)
            return fallback

    def get_alias_map(self) -> dict[str, str]:
        if self._alias_map is not None:
            return self._alias_map
        p = self.data_dir / "alias.yaml"
        if not p.exists():
            self._alias_map = {}
            return self._alias_map
        try:
            raw = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            self._alias_map = build_alias_map(raw if isinstance(raw, dict) else {})
        except Exception:
            self._alias_map = {}
        return self._alias_map

    def get_device_config(self) -> dict[str, Any]:
        if self._device_cfg is not None:
            return self._device_cfg
        p = self.data_dir / "device.yaml"
        defaults = {
            "productName": "XQ-BC52_EEA",
            "productType": "XQ-BC52",
            "modelName": "XQ-BC52",
            "osVersion": "13",
            "deviceInfo": "Sony/XQ-BC52_EEA/XQ-BC52:13/61.2.A.0.472A/061002A0000472A0046651803:user/release-keys",
            "board": "lahaina",
        }
        if not p.exists():
            self._device_cfg = defaults
            return self._device_cfg
        try:
            parsed = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
            if isinstance(parsed, dict):
                defaults.update(parsed)
        except Exception:
            pass
        self._device_cfg = defaults
        return self._device_cfg

    def get_img_manifest(self) -> dict[str, str]:
        if self._manifest is not None:
            return self._manifest
        p = self.resources_dir / "img-manifest.json"
        if not p.exists():
            self._manifest = {}
            return self._manifest
        try:
            raw = json.loads(p.read_text(encoding="utf-8"))
            self._manifest = raw if isinstance(raw, dict) else {}
        except Exception:
            self._manifest = {}
        return self._manifest

    def get_img_path(self, name: str) -> Path | None:
        if not name:
            return None
        manifest = self.get_img_manifest()
        filename = manifest.get(name) or manifest.get(IMG_NAME_ALIAS.get(name, ""))
        if not filename:
            return None
        p = self.img_dir / filename
        return p if p.exists() else None

    def get_gameta_items(self) -> dict[str, str]:
        """Load upstream `resources/data/gameta-items.json` (name -> gameta.gg item id)."""
        data = self.load_static("gameta-items.json", {})
        return data if isinstance(data, dict) else {}

    def gameta_img(self, name: str) -> str | None:
        """Map an item/recipe name to a local thumbnail name usable as `img_name`.

        Mirrors upstream `gametaImg(name)` lookup in `gameta-items.json`; this plugin uses
        bundled watermark-free thumbnails from `img-manifest.json` instead of fetching
        remote gameta.gg URLs, so return a locally resolvable name or ``None``.
        """
        raw = str(name or "").strip()
        if not raw:
            return None
        catalog = self.get_gameta_items()
        if not catalog:
            return None
        alias_map = self.get_alias_map()
        candidates: list[str] = []

        def _add(value: str) -> None:
            s = str(value or "").strip()
            if s and s not in candidates:
                candidates.append(s)

        _add(raw)
        _add(IMG_NAME_ALIAS.get(raw, ""))
        canonical = alias_map.get(raw.lower(), "")
        _add(canonical)
        if canonical:
            _add(IMG_NAME_ALIAS.get(canonical, ""))
        for cand in candidates:
            if cand in catalog and self.resolve_img_path(cand) is not None:
                return cand
        return None

    def gameta_img_name(self, name: str) -> str | None:
        """Alias of :meth:`gameta_img` returning a value suitable for `img_name`."""
        return self.gameta_img(name)

    def resolve_img_path(self, name: str) -> Path | None:
        if not name:
            return None
        raw = str(name).strip()
        cands: list[str] = []
        for candidate in (
            raw,
            _PAREN_RE.sub("", raw).strip(),
            _BRACKET_RE.sub("", raw).strip(),
            _COUNT_RE.sub("", raw).strip(),
            _SPACE_RE.sub("", raw),
        ):
            if candidate and candidate not in cands:
                cands.append(candidate)

        for c in cands:
            direct = self.get_img_path(c)
            if direct is not None:
                return direct

        keys = list(self.get_img_manifest().keys())
        for c in cands:
            if len(c) < 2:
                continue
            hit = (
                next((k for k in keys if k == c), None)
                or next((k for k in keys if c in k), None)
                or next((k for k in keys if len(k) >= 2 and k in c), None)
            )
            if hit:
                direct = self.get_img_path(hit)
                if direct is not None:
                    return direct
        return None

    def common_img_path(self, filename: str) -> Path | None:
        p = self.common_img_dir / filename
        return p if p.exists() else None

    def logo_path(self) -> Path | None:
        return self.common_img_path("logo.png")

    def starlight_logo_path(self) -> Path | None:
        return self.common_img_path("starlight-logo.png")

    def get_recipes_full(self) -> list[dict[str, Any]]:
        data = self.load_full("recipes", {})
        return list(data.get("items") or []) if isinstance(data, dict) else []

    def get_flowers_full(self) -> dict[str, Any]:
        data = self.load_full("flowers", {})
        return data if isinstance(data, dict) else {"flowers": [], "crossbreed": []}

    def get_crops_full(self) -> dict[str, Any]:
        data = self.load_full("crops", {})
        return data if isinstance(data, dict) else {"crops": []}

    def get_neighbors_full(self) -> list[dict[str, Any]]:
        data = self.load_full("neighbors", {})
        return list(data.get("items") or []) if isinstance(data, dict) else []

    def get_creatures_full(self) -> list[dict[str, Any]]:
        data = self.load_full("creatures", {})
        return list(data.get("items") or []) if isinstance(data, dict) else []

    def get_catalog_full(self) -> dict[str, Any]:
        data = self.load_full("catalog", {})
        return data if isinstance(data, dict) else {"items": [], "categories": []}

    def get_island_maps_full(self) -> list[dict[str, Any]]:
        data = self.load_full("island-maps", {})
        return list(data.get("regions") or []) if isinstance(data, dict) else []

    def get_starsea_full(self) -> dict[str, Any]:
        data = self.load_full("ref_starsea", {})
        return data if isinstance(data, dict) else {"maps": []}

    def get_static_items(self) -> list[dict[str, Any]]:
        data = self.load_static("items.json", [])
        return list(data) if isinstance(data, list) else []

    def get_static_recipes(self) -> list[dict[str, Any]]:
        data = self.load_static("recipes.json", [])
        return list(data) if isinstance(data, list) else []

    def get_static_neighbors(self) -> list[dict[str, Any]]:
        data = self.load_static("neighbors.json", [])
        return list(data) if isinstance(data, list) else []

    def get_static_islands(self) -> list[dict[str, Any]]:
        data = self.load_static("islands.json", [])
        return list(data) if isinstance(data, list) else []

    def get_static_crossbreed(self) -> list[dict[str, Any]]:
        data = self.load_static("crossbreed.json", [])
        return list(data) if isinstance(data, list) else []

    def get_static_guides(self) -> list[dict[str, Any]]:
        data = self.load_static("guides.json", [])
        return list(data) if isinstance(data, list) else []

    def get_static_codes(self) -> list[dict[str, Any]]:
        data = self.load_static("codes.json", [])
        return list(data) if isinstance(data, list) else []

    def get_static_shop(self) -> dict[str, Any]:
        data = self.load_static("shop.json", {})
        return data if isinstance(data, dict) else {}


@lru_cache(maxsize=512)
def encode_image_data_uri(path_str: str, max_px: int = 96, max_bytes: int = 24000) -> str | None:
    """Read a local image and return a compact base64 data URI suitable for remote HTML rendering."""
    p = Path(path_str)
    if not p.exists():
        return None
    try:
        raw = p.read_bytes()
        mime = mimetypes.guess_type(p.name)[0] or "image/webp"
        if len(raw) <= max_bytes and max_px <= 0:
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

        if len(raw) <= max_bytes:
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"

        # Downscale oversized local icons via Pillow so remote t2i requests stay fast and compact.
        try:
            from PIL import Image as PILImage

            with PILImage.open(io.BytesIO(raw)) as im:
                im.thumbnail((max_px, max_px))
                buf = io.BytesIO()
                im.save(buf, format="WEBP", quality=75)
                compact = buf.getvalue()
                if len(compact) <= max_bytes * 2:
                    return f"data:image/webp;base64,{base64.b64encode(compact).decode('ascii')}"
        except Exception:
            pass

        if len(raw) <= max_bytes * 2:
            return f"data:{mime};base64,{base64.b64encode(raw).decode('ascii')}"
        return None
    except Exception:
        return None
