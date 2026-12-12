"""Async HTTP client abstraction with injectable mock transport and exponential backoff."""

from __future__ import annotations

import asyncio
import json
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

import aiohttp

from . import __version__
from .storage import redact_secrets

DEFAULT_USER_AGENT = (
    f"astrbot_plugin_planet/{__version__} (AstrBot; migrated from Petitopia/Planet-Plugin)"
)


@dataclass
class HttpResponse:
    ok: bool
    status: int
    data: Any = None
    error: str = ""
    headers: dict[str, str] | None = None


HttpRequestFn = Callable[
    [str, str, dict[str, str], Any, int],
    Awaitable[HttpResponse],
]


class AsyncHttpClient:
    """Shared async HTTP helper supporting aiohttp and test-time mock transport injection."""

    def __init__(
        self,
        *,
        default_timeout_ms: int = 8000,
        request_fn: HttpRequestFn | None = None,
    ) -> None:
        self.default_timeout_ms = default_timeout_ms
        self._request_fn = request_fn
        self._session: aiohttp.ClientSession | None = None

    async def _get_session(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(trust_env=True)
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()
        self._session = None

    async def fetch_json(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: dict[str, str] | None = None,
        body: Any = None,
        timeout_ms: int | None = None,
    ) -> HttpResponse:
        effective_timeout = timeout_ms if timeout_ms is not None else self.default_timeout_ms
        req_headers: dict[str, str] = {
            "Accept": "application/json",
            "User-Agent": DEFAULT_USER_AGENT,
        }
        if headers:
            req_headers.update(headers)

        if self._request_fn is not None:
            return await self._request_fn(
                method.upper(),
                url,
                req_headers,
                body,
                effective_timeout,
            )

        payload: str | bytes | None = None
        if body is not None:
            req_headers.setdefault("Content-Type", "application/json")
            payload = body if isinstance(body, (str, bytes)) else json.dumps(body, ensure_ascii=False)

        try:
            session = await self._get_session()
            timeout = aiohttp.ClientTimeout(total=max(1.0, effective_timeout / 1000.0))
            async with session.request(
                method.upper(),
                url,
                headers=req_headers,
                data=payload,
                timeout=timeout,
            ) as resp:
                raw_text = await resp.text()
                try:
                    parsed: Any = json.loads(raw_text) if raw_text else None
                except json.JSONDecodeError:
                    parsed = raw_text
                resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                if resp.status < 200 or resp.status >= 300:
                    err_msg = (
                        parsed.get("message")
                        if isinstance(parsed, dict) and parsed.get("message")
                        else f"HTTP {resp.status}"
                    )
                    return HttpResponse(
                        ok=False,
                        status=resp.status,
                        data=parsed,
                        error=redact_secrets(str(err_msg)),
                        headers=resp_headers,
                    )
                return HttpResponse(
                    ok=True,
                    status=resp.status,
                    data=parsed,
                    headers=resp_headers,
                )
        except asyncio.TimeoutError:
            return HttpResponse(ok=False, status=0, error=f"请求超时（>{effective_timeout}ms）")
        except Exception as exc:
            return HttpResponse(
                ok=False,
                status=0,
                error=redact_secrets(str(exc) or "网络请求失败"),
            )

    async def fetch_bytes(
        self,
        url: str,
        *,
        timeout_ms: int = 20000,
    ) -> tuple[bytes, str]:
        """Download binary content (e.g. ranking screenshot upload) and return (bytes, content_type)."""
        if self._request_fn is not None:
            resp = await self._request_fn("GET", url, {"User-Agent": DEFAULT_USER_AGENT}, None, timeout_ms)
            if not resp.ok:
                raise RuntimeError(resp.error or f"图片下载失败 {resp.status}")
            raw = resp.data if isinstance(resp.data, (bytes, bytearray)) else bytes(str(resp.data or ""), "utf-8")
            ct = (resp.headers or {}).get("content-type", "image/jpeg")
            return bytes(raw), ct

        session = await self._get_session()
        timeout = aiohttp.ClientTimeout(total=max(1.0, timeout_ms / 1000.0))
        async with session.get(url, headers={"User-Agent": DEFAULT_USER_AGENT}, timeout=timeout) as resp:
            if resp.status < 200 or resp.status >= 300:
                raise RuntimeError(f"图片下载失败 {resp.status}")
            data = await resp.read()
            ct = resp.headers.get("Content-Type", "image/jpeg").split(";")[0].strip()
            return data, ct

    async def post_multipart_image(
        self,
        url: str,
        *,
        field_name: str,
        filename: str,
        content: bytes,
        content_type: str,
        timeout_ms: int = 20000,
    ) -> HttpResponse:
        if self._request_fn is not None:
            return await self._request_fn(
                "POST",
                url,
                {"User-Agent": DEFAULT_USER_AGENT},
                {"field": field_name, "filename": filename, "content_type": content_type, "size": len(content)},
                timeout_ms,
            )

        form = aiohttp.FormData()
        form.add_field(field_name, content, filename=filename, content_type=content_type)
        try:
            session = await self._get_session()
            timeout = aiohttp.ClientTimeout(total=max(1.0, timeout_ms / 1000.0))
            async with session.post(url, data=form, headers={"User-Agent": DEFAULT_USER_AGENT}, timeout=timeout) as resp:
                raw_text = await resp.text()
                try:
                    parsed = json.loads(raw_text) if raw_text else {}
                except json.JSONDecodeError:
                    parsed = {}
                if resp.status < 200 or resp.status >= 300 or (isinstance(parsed, dict) and parsed.get("success") is False):
                    err = parsed.get("message") if isinstance(parsed, dict) else f"HTTP {resp.status}"
                    return HttpResponse(ok=False, status=resp.status, data=parsed, error=str(err or "图片上传失败"))
                return HttpResponse(ok=True, status=resp.status, data=parsed)
        except Exception as exc:
            return HttpResponse(ok=False, status=0, error=redact_secrets(str(exc) or "图片上传失败"))


class BackoffTracker:
    """Exponential backoff & polite throttling tracker (used by Miyoushe public BBS adapter)."""

    def __init__(self, base_cooldown_ms: int, max_cooldown_ms: int) -> None:
        self.base_cooldown_ms = max(0, base_cooldown_ms)
        self.max_cooldown_ms = max(self.base_cooldown_ms, max_cooldown_ms)
        self._failures = 0
        self._next_allowed_ms = 0

    def can_run(self, now_ms: int | None = None) -> tuple[bool, int]:
        current = int(time.time() * 1000) if now_ms is None else now_ms
        if current >= self._next_allowed_ms:
            return True, 0
        wait_sec = max(1, (self._next_allowed_ms - current + 999) // 1000)
        return False, wait_sec

    def record_success(self, now_ms: int | None = None) -> None:
        current = int(time.time() * 1000) if now_ms is None else now_ms
        self._failures = 0
        self._next_allowed_ms = current + self.base_cooldown_ms

    def record_failure(self, now_ms: int | None = None) -> int:
        current = int(time.time() * 1000) if now_ms is None else now_ms
        self._failures += 1
        delay = min(self.max_cooldown_ms, self.base_cooldown_ms * (2 ** (self._failures - 1)))
        self._next_allowed_ms = current + delay
        return delay

    @property
    def failure_count(self) -> int:
        return self._failures

    def reset(self) -> None:
        self._failures = 0
        self._next_allowed_ms = 0
