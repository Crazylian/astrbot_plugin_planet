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


def _is_help_render(template_name: str, data: dict[str, Any]) -> bool:
    if str(template_name) == "help.html":
        return True
    if not isinstance(data, dict):
        return False
    return bool(
        data.get("help_menu") is True
        or data.get("pillow_fallback") in ("help", "help_menu")
    )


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
        self._last_local_error: str | None = None
        self._last_astrbot_error: str | None = None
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
        hero_uri: str | None = None
        hero_name = data.get("hero_img_name")
        if (
            isinstance(hero_name, str)
            and hero_name.strip()
            and not _is_data_image_uri(data.get("hero_img"))
        ):
            hero_uri = self._inline_image_with_budget(
                self.loader.common_img_path(hero_name.strip()),
                budget,
                remaining_count=remaining_count,
                max_px=1400,
                max_bytes=200_000,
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
        if hero_uri and not hydrated.get("hero_img"):
            hydrated["hero_img"] = hero_uri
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
        self._last_local_error = None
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
        except PlaywrightUnavailableError as exc:
            detail = redact_secrets(str(exc)).strip() or "playwright or chromium unavailable"
            self._last_local_error = f"local Playwright unavailable ({detail})"
            return None
        except (asyncio.TimeoutError, TimeoutError):
            self._last_local_error = (
                f"local Playwright render timed out after {timeout_sec:.1f}s"
            )
            logger.warning(
                "Planet local Playwright render timed out after %.1fs for %s",
                timeout_sec,
                template_name,
            )
            return None
        except Exception as exc:
            detail = redact_secrets(str(exc))
            self._last_local_error = f"local Playwright render failed: {detail}"
            logger.warning(
                "Planet local Playwright render failed for %s: %s",
                template_name,
                detail,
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
        self._last_astrbot_error = None
        if html_render_fn is None:
            self._last_astrbot_error = "AstrBot html_render unavailable (no render function provided)"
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
            self._last_astrbot_error = "AstrBot html_render returned an empty result"
            return None
        except (asyncio.TimeoutError, TimeoutError):
            self._last_astrbot_error = (
                f"AstrBot html_render timed out after {timeout_sec:.1f}s"
            )
            logger.warning(
                "Planet AstrBot html_render timed out after %.1fs for %s",
                timeout_sec,
                template_name,
            )
            return None
        except Exception as exc:
            detail = redact_secrets(str(exc))
            self._last_astrbot_error = f"AstrBot html_render failed: {detail}"
            logger.warning(
                "Planet AstrBot html_render failed for %s: %s",
                template_name,
                detail,
            )
            return None

    async def _render_help_via_pillow(
        self,
        data: dict[str, Any],
        *,
        timeout_sec: float,
    ) -> str | None:
        try:
            from .help_image import render_help_image
        except Exception as exc:
            logger.warning(
                "Planet Pillow help menu renderer unavailable: %s",
                redact_secrets(str(exc)),
            )
            return None
        try:
            hydrated = await asyncio.to_thread(self.hydrate_images, data)
        except Exception:
            hydrated = dict(data)
        payload = dict(hydrated)
        sys_data = payload.get("sys")
        sys_dict = dict(sys_data) if isinstance(sys_data, dict) else {}
        sys_dict.setdefault("disclaimer", DISCLAIMER_TEXT)
        sys_dict["version"] = sys_dict.get("version") or self.version
        payload["sys"] = sys_dict
        payload.setdefault("version", self.version)

        assets = payload.get("assets") if isinstance(payload.get("assets"), dict) else {}
        assets = dict(assets)
        hero_name = data.get("hero_img_name")
        hero_path = None
        if isinstance(hero_name, str) and hero_name.strip():
            hero_path = self.loader.common_img_path(hero_name.strip())
        if hero_path is None:
            hero_path = self.loader.common_img_path("bg.jpg")
        if hero_path is not None:
            assets.setdefault("background", str(hero_path))
        logo_path = self.loader.logo_path()
        if logo_path is not None:
            assets.setdefault("logo", str(logo_path))
        starlight_logo = self.loader.starlight_logo_path()
        if starlight_logo is not None:
            assets.setdefault("starlight_logo", str(starlight_logo))
        payload["assets"] = assets
        try:
            return await asyncio.wait_for(
                asyncio.to_thread(render_help_image, payload, self.cache_dir),
                timeout=max(1.0, timeout_sec),
            )
        except (asyncio.TimeoutError, TimeoutError):
            logger.warning(
                "Planet Pillow help menu render timed out after %.1fs",
                timeout_sec,
            )
            return None
        except Exception as exc:
            logger.warning(
                "Planet Pillow help menu render failed: %s",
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

        self._last_local_error = None
        self._last_astrbot_error = None
        is_help = _is_help_render(template_name, data)
        backend = self.config.render_backend
        timeout_sec = float(self.config.render_timeout_sec)
        reasons: list[str] = []
        html: str | None = None

        if backend == "astrbot" and html_render_fn is None:
            if not is_help:
                return None
            reasons.append("AstrBot html_render unavailable (no render function provided)")
        else:
            try:
                html = await asyncio.to_thread(self.render_html, template_name, data)
            except Exception as exc:
                detail = redact_secrets(str(exc))
                logger.warning(
                    "Planet HTML template build failed for %s: %s",
                    template_name,
                    detail,
                )
                if not is_help:
                    return None
                reasons.append(f"HTML template build failed: {detail}")

        if html is not None:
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
                reasons.append(
                    self._last_local_error or "local Playwright unavailable or failed"
                )
                if backend == "local_playwright" and not is_help:
                    return None

            if backend in ("auto", "astrbot"):
                remote_path = await self._render_via_astrbot(
                    template_name,
                    html,
                    html_render_fn,
                    timeout_sec=timeout_sec,
                )
                if remote_path:
                    return remote_path
                reasons.append(
                    self._last_astrbot_error or "AstrBot html_render unavailable or failed"
                )

        if not is_help:
            return None

        pillow_path = await self._render_help_via_pillow(data, timeout_sec=timeout_sec)
        if pillow_path:
            logger.warning(
                "Planet help.html rendered with Pillow fallback (%s); image saved to %s",
                "; ".join(reasons) if reasons else "HTML renderers skipped",
                pillow_path,
            )
            return pillow_path
        reasons.append("Pillow help menu render failed")
        logger.warning(
            "Planet help.html image rendering failed, falling back to plain text (%s)",
            "; ".join(reasons),
        )
        return None

    async def close(self) -> None:
        """Cleanly shut down the persistent local Playwright Chromium browser if started."""
        await self.local_browser.close()
