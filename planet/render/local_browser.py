"""Persistent local headless Chromium renderer via optional Playwright with SHA-256 disk cache."""

from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
import uuid
from pathlib import Path
from typing import Any

from ..storage import redact_secrets

logger = logging.getLogger("astrbot_plugin_planet")

DEFAULT_MAX_CACHE_FILES = 64
DEFAULT_MAX_CONCURRENT_PAGES = 2
DEFAULT_VIEWPORT_HEIGHT = 720
DEFAULT_DEVICE_SCALE_FACTOR = 2

_STALE_TMP_AGE_SEC = 600.0
_REMOTE_RESOURCE_RE = re.compile(
    r"""(?:src|href)\s*=\s*["']https?://|url\(\s*["']?https?://""",
    re.I,
)
_MISSING_BROWSER_MARKERS = (
    "executable doesn't exist",
    "playwright install",
    "download new browsers",
    "enoent",
)
_WAIT_IMAGES_JS = """
(maxWaitMs) => new Promise((resolve) => {
  const imgs = Array.from(document.images || []);
  const pending = imgs.filter((img) => !img.complete);
  if (!pending.length) {
    resolve(true);
    return;
  }
  let done = 0;
  const timer = setTimeout(() => resolve(false), maxWaitMs);
  const onFinish = () => {
    done += 1;
    if (done >= pending.length) {
      clearTimeout(timer);
      resolve(true);
    }
  };
  for (const img of pending) {
    img.addEventListener("load", onFinish, { once: true });
    img.addEventListener("error", onFinish, { once: true });
  }
})
"""


class PlaywrightUnavailableError(RuntimeError):
    """Raised when optional Playwright or its Chromium binary is unavailable in the current environment."""


def compute_render_cache_key(html: str, *, quality: int, viewport_width: int) -> str:
    """Compute a deterministic SHA-256 digest over (html, quality, viewport_width)."""
    hasher = hashlib.sha256()
    hasher.update(f"q={int(quality)};w={int(viewport_width)};".encode())
    hasher.update(html.encode("utf-8"))
    return hasher.hexdigest()


def has_remote_resources(html: str) -> bool:
    """Detect whether the rendered HTML references external http(s) image/style resources."""
    return bool(_REMOTE_RESOURCE_RE.search(html))


def _is_browser_connected(browser: Any) -> bool:
    fn = getattr(browser, "is_connected", None)
    if callable(fn):
        try:
            return bool(fn())
        except Exception:
            return False
    return True


def _looks_like_missing_browser(exc: BaseException) -> bool:
    msg = str(exc).lower()
    return any(marker in msg for marker in _MISSING_BROWSER_MARKERS)


def _remaining_sec(deadline: float) -> float:
    rem = deadline - time.monotonic()
    if rem <= 0:
        raise asyncio.TimeoutError("Local Playwright render timed out")
    return rem


class LocalPlaywrightRenderer:
    """Lazily initialized persistent Chromium renderer with bounded concurrency and atomic disk cache."""

    def __init__(
        self,
        cache_dir: Path,
        *,
        max_cache_files: int = DEFAULT_MAX_CACHE_FILES,
        max_concurrent_pages: int = DEFAULT_MAX_CONCURRENT_PAGES,
        device_scale_factor: int = DEFAULT_DEVICE_SCALE_FACTOR,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.max_cache_files = max(1, int(max_cache_files))
        self.device_scale_factor = max(1, int(device_scale_factor))
        self._launch_lock = asyncio.Lock()
        self._page_semaphore = asyncio.Semaphore(max(1, int(max_concurrent_pages)))
        self._playwright: Any = None
        self._browser: Any = None
        self._unavailable_reason: str | None = None
        self._warned_unavailable: bool = False

    def _warn_unavailable_once(self, reason: str, message: str) -> None:
        self._unavailable_reason = reason
        if not self._warned_unavailable:
            self._warned_unavailable = True
            logger.warning("%s", message)

    @staticmethod
    def _try_get_cached_file(cache_path: Path, cache_ttl_sec: int) -> str | None:
        if cache_ttl_sec <= 0:
            return None
        try:
            st = cache_path.stat()
        except OSError:
            return None
        if not cache_path.is_file() or st.st_size <= 0:
            return None
        age = time.time() - st.st_mtime
        if age < cache_ttl_sec:
            return str(cache_path)
        return None

    def _prune_cache(self, *, keep_path: Path | None = None) -> None:
        if not self.cache_dir.is_dir():
            return
        now = time.time()
        keep_resolved = keep_path.resolve() if keep_path is not None else None
        entries: list[tuple[int, str, Path]] = []

        try:
            dir_items = list(self.cache_dir.iterdir())
        except OSError:
            return

        for p in dir_items:
            if not p.is_file():
                continue
            if p.name.startswith(".tmp-"):
                try:
                    if now - p.stat().st_mtime > _STALE_TMP_AGE_SEC:
                        p.unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            if p.name.startswith(".") or p.suffix.lower() != ".jpg":
                continue
            try:
                st = p.stat()
            except OSError:
                continue
            entries.append((st.st_mtime_ns, p.name, p))

        if len(entries) <= self.max_cache_files:
            return

        entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
        kept = 0
        for _, _, p in entries:
            is_keep = keep_resolved is not None and p.resolve() == keep_resolved
            if is_keep:
                kept += 1
                continue
            if kept < self.max_cache_files:
                kept += 1
                continue
            try:
                p.unlink(missing_ok=True)
            except OSError:
                pass

    async def _reset_dead_browser(self, expected_browser: Any | None = None) -> None:
        async with self._launch_lock:
            if expected_browser is not None and self._browser is not expected_browser:
                return
            browser = self._browser
            self._browser = None
        if browser is not None:
            try:
                await asyncio.wait_for(browser.close(), timeout=3.0)
            except Exception:
                pass

    async def _ensure_browser(self, deadline: float) -> Any:
        if self._unavailable_reason is not None:
            raise PlaywrightUnavailableError(self._unavailable_reason)

        existing = self._browser
        if existing is not None and _is_browser_connected(existing):
            return existing

        await asyncio.wait_for(self._launch_lock.acquire(), timeout=_remaining_sec(deadline))
        try:
            if self._unavailable_reason is not None:
                raise PlaywrightUnavailableError(self._unavailable_reason)

            if self._browser is not None and _is_browser_connected(self._browser):
                return self._browser

            if self._browser is not None:
                stale_browser = self._browser
                self._browser = None
                try:
                    await asyncio.wait_for(stale_browser.close(), timeout=2.0)
                except Exception:
                    pass

            try:
                from playwright.async_api import async_playwright
            except ImportError as exc:
                self._warn_unavailable_once(
                    "playwright not installed",
                    "Local Playwright renderer unavailable (playwright not installed); "
                    "install optional `playwright` and run `playwright install chromium` "
                    "for fast local card rendering. Falling back automatically.",
                )
                raise PlaywrightUnavailableError("playwright not installed") from exc

            pw = self._playwright
            if pw is None:
                pw = await asyncio.wait_for(async_playwright().start(), timeout=_remaining_sec(deadline))
                self._playwright = pw

            try:
                browser = await asyncio.wait_for(
                    pw.chromium.launch(headless=True),
                    timeout=_remaining_sec(deadline),
                )
            except Exception as exc:
                self._playwright = None
                try:
                    await asyncio.wait_for(pw.stop(), timeout=3.0)
                except Exception:
                    pass
                if _looks_like_missing_browser(exc):
                    reason = f"chromium executable missing: {redact_secrets(str(exc))}"
                    self._warn_unavailable_once(
                        reason,
                        "Local Playwright Chromium executable missing; run `playwright install chromium` "
                        "to enable fast local card rendering. Falling back automatically.",
                    )
                    raise PlaywrightUnavailableError(reason) from exc
                raise

            self._browser = browser
            return browser
        finally:
            self._launch_lock.release()

    async def _capture_once(
        self,
        browser: Any,
        html: str,
        *,
        quality: int,
        viewport_width: int,
        tmp_path: Path,
        deadline: float,
    ) -> None:
        page: Any = None
        try:
            page = await asyncio.wait_for(
                browser.new_page(
                    viewport={"width": viewport_width, "height": DEFAULT_VIEWPORT_HEIGHT},
                    device_scale_factor=self.device_scale_factor,
                ),
                timeout=_remaining_sec(deadline),
            )
            remote = has_remote_resources(html)
            wait_until = "domcontentloaded" if remote else "load"
            rem_content = _remaining_sec(deadline)
            await asyncio.wait_for(
                page.set_content(html, wait_until=wait_until, timeout=max(100, int(rem_content * 1000))),
                timeout=rem_content,
            )
            if remote and callable(getattr(page, "evaluate", None)):
                rem_for_imgs = deadline - time.monotonic()
                if rem_for_imgs > 0.6:
                    img_wait_sec = min(2.5, max(0.25, rem_for_imgs * 0.4))
                    try:
                        await asyncio.wait_for(
                            page.evaluate(_WAIT_IMAGES_JS, int(img_wait_sec * 1000)),
                            timeout=img_wait_sec + 0.5,
                        )
                    except Exception:
                        pass

            rem_shot = _remaining_sec(deadline)
            await asyncio.wait_for(
                page.screenshot(
                    path=str(tmp_path),
                    full_page=True,
                    type="jpeg",
                    quality=quality,
                ),
                timeout=rem_shot,
            )
        finally:
            if page is not None:
                try:
                    await asyncio.wait_for(page.close(), timeout=2.0)
                except Exception:
                    pass

    async def render_html(
        self,
        html: str,
        *,
        quality: int = 80,
        viewport_width: int = 820,
        timeout_sec: float = 10.0,
        cache_ttl_sec: int = 600,
    ) -> str:
        """Render HTML to a JPEG file under `cache_dir` and return its filesystem path."""
        digest = compute_render_cache_key(html, quality=quality, viewport_width=viewport_width)
        if cache_ttl_sec > 0:
            target_path = self.cache_dir / f"{digest}.jpg"
            cached = self._try_get_cached_file(target_path, cache_ttl_sec)
            if cached is not None:
                return cached
        else:
            target_path = self.cache_dir / f"{digest[:16]}-{uuid.uuid4().hex[:8]}.jpg"

        if self._unavailable_reason is not None:
            raise PlaywrightUnavailableError(self._unavailable_reason)

        deadline = time.monotonic() + max(0.1, float(timeout_sec))
        await asyncio.wait_for(self._page_semaphore.acquire(), timeout=_remaining_sec(deadline))
        try:
            # Re-check disk cache in case a concurrent identical render completed while waiting.
            if cache_ttl_sec > 0:
                cached = self._try_get_cached_file(target_path, cache_ttl_sec)
                if cached is not None:
                    return cached

            self.cache_dir.mkdir(parents=True, exist_ok=True)
            tmp_path = self.cache_dir / f".tmp-{digest[:12]}-{uuid.uuid4().hex[:8]}.jpg"
            try:
                browser = await self._ensure_browser(deadline)
                try:
                    await self._capture_once(
                        browser,
                        html,
                        quality=quality,
                        viewport_width=viewport_width,
                        tmp_path=tmp_path,
                        deadline=deadline,
                    )
                except (asyncio.TimeoutError, TimeoutError, PlaywrightUnavailableError):
                    raise
                except Exception:
                    if not _is_browser_connected(browser) and (deadline - time.monotonic()) > 0.5:
                        await self._reset_dead_browser(expected_browser=browser)
                        tmp_path.unlink(missing_ok=True)
                        browser = await self._ensure_browser(deadline)
                        await self._capture_once(
                            browser,
                            html,
                            quality=quality,
                            viewport_width=viewport_width,
                            tmp_path=tmp_path,
                            deadline=deadline,
                        )
                    else:
                        raise

                if not tmp_path.is_file() or tmp_path.stat().st_size <= 0:
                    raise RuntimeError("Local Playwright screenshot produced an empty file")

                os.replace(tmp_path, target_path)
                self._prune_cache(keep_path=target_path)
                return str(target_path)
            finally:
                if tmp_path.exists():
                    tmp_path.unlink(missing_ok=True)
        finally:
            self._page_semaphore.release()

    async def close(self) -> None:
        """Close the persistent Chromium browser and Playwright driver cleanly."""
        async with self._launch_lock:
            browser = self._browser
            pw = self._playwright
            self._browser = None
            self._playwright = None
            self._unavailable_reason = None
            self._warned_unavailable = False

        if browser is not None:
            try:
                await asyncio.wait_for(browser.close(), timeout=5.0)
            except Exception as exc:
                logger.warning("Failed to close local Playwright browser: %s", redact_secrets(str(exc)))
        if pw is not None:
            try:
                await asyncio.wait_for(pw.stop(), timeout=5.0)
            except Exception as exc:
                logger.warning("Failed to stop Playwright runtime: %s", redact_secrets(str(exc)))
