"""Jinja2 HTML renderer with image budget control, AstrBot html_render integration, and text fallback."""

from __future__ import annotations

import asyncio
import logging
import tempfile
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from jinja2 import Environment, FileSystemLoader, select_autoescape

from .. import __version__
from ..config import PluginConfig
from ..data.loader import PlanetDataLoader, encode_image_data_uri
from ..storage import redact_secrets
from .local_browser import LocalPlaywrightRenderer, PlaywrightUnavailableError

logger = logging.getLogger("astrbot_plugin_planet")

DISCLAIMER_TEXT = (
    "非官方玩家自制插件，仅供学习使用；数据来自官方公开信息与明确标注来源的测试期内容，以游戏内实际为准。"
)

HtmlRenderFn = Callable[[str, dict[str, Any], dict[str, Any] | None], Awaitable[str]]


def _normalize_data_image_uri(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    normalized = value.lstrip()
    if normalized[:11].lower() == "data:image/":
        return normalized
    return None


def _is_data_image_uri(value: Any) -> bool:
    return _normalize_data_image_uri(value) is not None


def _resolve_viewport_width(data: dict[str, Any]) -> int:
    raw = data.get("page_width")
    if raw is None or isinstance(raw, bool):
        return 820
    try:
        width = int(round(float(raw)))
    except (TypeError, ValueError):
        return 820
    return max(320, min(4096, width)) if width > 0 else 820


class PlanetRenderer:
    """Renders Planet-Plugin Jinja2 HTML templates via local Playwright or AstrBot html_render with fallback."""

    def __init__(
        self,
        config: PluginConfig,
        loader: PlanetDataLoader,
        *,
        templates_dir: Path | None = None,
        cache_dir: Path | None = None,
        version: str = __version__,
        local_browser: LocalPlaywrightRenderer | None = None,
    ) -> None:
        self.config = config
        self.loader = loader
        self.version = version
        self.cache_dir = (
            Path(cache_dir)
            if cache_dir is not None
            else (Path(tempfile.gettempdir()) / "astrbot_plugin_planet_render_cache")
        )
        self.local_browser = local_browser or LocalPlaywrightRenderer(cache_dir=self.cache_dir)
        tdir = templates_dir or (Path(__file__).resolve().parent / "templates")
        self.env = Environment(
            loader=FileSystemLoader(str(tdir)),
            autoescape=select_autoescape(["html", "xml"]),
            trim_blocks=True,
            lstrip_blocks=True,
        )

    def _consume_inline_uri_with_budget(
        self,
        uri: str,
        budget: list[int],
        remaining_count: list[int] | None = None,
    ) -> str | None:
        if not self.config.render_inline_images or budget[0] <= 0:
            return None
        if remaining_count is not None and remaining_count[0] <= 0:
            return None
        size = len(uri.encode("utf-8"))
        if size > budget[0]:
            return None
        budget[0] -= size
        if remaining_count is not None:
            remaining_count[0] -= 1
        return uri

    def _inline_image_with_budget(
        self,
        path: Path | None,
        budget: list[int],
        *,
        remaining_count: list[int] | None = None,
        max_px: int = 96,
        max_bytes: int = 24000,
    ) -> str | None:
        if not self.config.render_inline_images or path is None or budget[0] <= 0:
            return None
        if remaining_count is not None and remaining_count[0] <= 0:
            return None
        uri = encode_image_data_uri(str(path), max_px=max_px, max_bytes=max_bytes)
        if not uri:
            return None
        return self._consume_inline_uri_with_budget(uri, budget, remaining_count)

    def hydrate_images(
        self,
        data: dict[str, Any],
        *,
        budget_bytes: int = 520_000,
        max_images: int = 36,
    ) -> dict[str, Any]:
        """Resolve `img_name` keys recursively into compact base64 data URIs within byte and count budgets.

        Pre-filled `data:image/...` strings already present in `data` are also accounted against
        both `max_images` and `budget_bytes`, and cleared if they exceed remaining capacity.
        """
        budget = [max(0, budget_bytes)]
        remaining_count = [max(0, max_images)]

        # Reserve brand logos first out of the unified max_images & byte budgets so total
        # inlined images (brand + pre-filled + newly resolved) never exceeds max_images or budget_bytes.
        logo = self._inline_image_with_budget(
            self.loader.logo_path(),
            budget,
            remaining_count=remaining_count,
            max_px=120,
            max_bytes=32000,
        )
        sl_logo = self._inline_image_with_budget(
            self.loader.starlight_logo_path(),
            budget,
            remaining_count=remaining_count,
            max_px=96,
            max_bytes=24000,
        )

        def _walk(obj: Any, *, is_top_sys: bool = False) -> Any:
            if isinstance(obj, str):
                normalized_uri = _normalize_data_image_uri(obj)
                if normalized_uri is not None:
                    return self._consume_inline_uri_with_budget(normalized_uri, budget, remaining_count)
                return obj
            if isinstance(obj, list):
                return [_walk(x) for x in obj]
            if isinstance(obj, tuple):
                return tuple(_walk(x) for x in obj)
            if isinstance(obj, dict):
                had_prefilled_img = _is_data_image_uri(obj.get("img"))
                out: dict[str, Any] = {}
                for k, v in obj.items():
                    if is_top_sys and k in ("logo", "starlight_logo"):
                        # Recomputed above under the unified budget; avoid double-counting on re-hydration.
                        out[k] = None
                        continue
                    out[k] = _walk(v, is_top_sys=(obj is data and k == "sys"))
                img_name = out.get("img_name")
                if (
                    img_name
                    and not had_prefilled_img
                    and not out.get("img")
                    and remaining_count[0] > 0
                    and budget[0] > 0
                ):
                    p = self.loader.resolve_img_path(str(img_name))
                    uri = self._inline_image_with_budget(p, budget, remaining_count=remaining_count)
                    if uri:
                        out["img"] = uri
                return out
            return obj

        hydrated = _walk(data)
        hydrated.setdefault("sys", {})
        hydrated["sys"].update(
            {
                "logo": logo,
                "starlight_logo": sl_logo,
                "disclaimer": DISCLAIMER_TEXT,
                "version": self.version,
            }
        )
        return hydrated

    def render_html(self, template_name: str, data: dict[str, Any]) -> str:
        """Render a Jinja2 template into a self-contained HTML string."""
        context = self.hydrate_images(data)
        tmpl = self.env.get_template(template_name)
        return tmpl.render(**context)

    async def _render_via_local_playwright(
        self,
        template_name: str,
        html: str,
        *,
        viewport_width: int,
        timeout_sec: float,
    ) -> str | None:
        try:
            return await asyncio.wait_for(
                self.local_browser.render_html(
                    html,
                    quality=self.config.render_quality,
                    viewport_width=viewport_width,
                    timeout_sec=timeout_sec,
                    cache_ttl_sec=self.config.render_cache_ttl_sec,
                ),
                timeout=timeout_sec + 1.0,
            )
        except PlaywrightUnavailableError:
            return None
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning(
                "Planet local Playwright render timed out after %.1fs for %s",
                timeout_sec,
                template_name,
            )
            return None
        except Exception as exc:
            logger.warning(
                "Planet local Playwright render failed for %s: %s",
                template_name,
                redact_secrets(str(exc)),
            )
            return None

    async def _render_via_astrbot(
        self,
        template_name: str,
        html: str,
        html_render_fn: HtmlRenderFn | None,
        *,
        timeout_sec: float,
    ) -> str | None:
        if html_render_fn is None:
            return None
        options = {
            "full_page": True,
            "type": "jpeg",
            "quality": self.config.render_quality,
        }
        try:
            result = await asyncio.wait_for(html_render_fn(html, {}, options), timeout=timeout_sec)
            if result and isinstance(result, str) and result.strip():
                return result.strip()
            return None
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning(
                "Planet AstrBot html_render timed out after %.1fs for %s, falling back to plain text",
                timeout_sec,
                template_name,
            )
            return None
        except Exception as exc:
            logger.warning(
                "Planet HTML render failed for %s, falling back to plain text: %s",
                template_name,
                redact_secrets(str(exc)),
            )
            return None

    async def render_to_image(
        self,
        template_name: str,
        data: dict[str, Any],
        html_render_fn: HtmlRenderFn | None = None,
    ) -> str | None:
        """Render HTML via local Playwright and/or AstrBot html_render with timeout & graceful fallback."""
        if not self.config.render_enabled:
            return None

        backend = self.config.render_backend
        if backend == "astrbot" and html_render_fn is None:
            return None

        try:
            html = await asyncio.to_thread(self.render_html, template_name, data)
        except Exception as exc:
            logger.warning(
                "Planet HTML template build failed for %s, falling back to plain text: %s",
                template_name,
                redact_secrets(str(exc)),
            )
            return None

        timeout_sec = float(self.config.render_timeout_sec)
        viewport_width = _resolve_viewport_width(data)

        if backend in ("auto", "local_playwright"):
            local_path = await self._render_via_local_playwright(
                template_name,
                html,
                viewport_width=viewport_width,
                timeout_sec=timeout_sec,
            )
            if local_path:
                return local_path
            if backend == "local_playwright":
                return None

        if backend in ("auto", "astrbot"):
            return await self._render_via_astrbot(
                template_name,
                html,
                html_render_fn,
                timeout_sec=timeout_sec,
            )
        return None

    async def close(self) -> None:
        """Cleanly shut down the persistent local Playwright Chromium browser if started."""
        await self.local_browser.close()
