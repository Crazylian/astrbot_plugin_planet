"""Holyfox Petit Planet redeem codes adapter with TTL caching and stale fallback."""

from __future__ import annotations

import re
from datetime import datetime, timezone
from typing import Any

from ...http_client import AsyncHttpClient
from ...models.types import RedeemCode
from ...storage import JsonStore
from ..base import SourceAdapter, SourceQueryContext

DEFAULT_CODES_URL = "https://petiti-planet.holyfox.net/api/codes"
_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")


def _normalize_valid_until(raw: Any) -> str:
    val = str(raw or "").strip()
    if not val:
        return ""
    m = _DATE_RE.match(val)
    return m.group(1) if m else val


def normalize_holyfox_codes(
    rows: list[dict[str, Any]],
    today_str: str | None = None,
) -> list[RedeemCode]:
    today = today_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")
    out: list[RedeemCode] = []
    for raw in rows or []:
        if not isinstance(raw, dict):
            continue
        code = str(raw.get("code") or "").strip()
        if not code:
            continue
        valid_until = _normalize_valid_until(raw.get("expires_at"))
        is_expired = raw.get("status") == "expired" or (bool(valid_until) and valid_until < today)
        reward = str(raw.get("reward") or raw.get("all_rewards") or "未知奖励").strip()
        origin = str(raw.get("origin") or "官方").strip()
        server = str(raw.get("server") or "").strip()
        note = str(raw.get("note") or "").strip()
        status = "expired" if is_expired else ("pending" if raw.get("status") == "pending" else "active")
        out.append(
            RedeemCode(
                id=f"holyfox-{code.lower()}",
                name=str(raw.get("name") or code).strip(),
                code=code,
                origin=origin,
                valid_until=valid_until,
                reward=reward,
                status=status,
                server=server,
                note=note,
                source="Holyfox 兑换码库",
                verified="community",
                updated_at=today,
            )
        )
    return out


class HolyfoxAdapter(SourceAdapter):
    """Fetches community-curated Petit Planet redeem codes from petiti-planet.holyfox.net."""

    id = "holyfox"
    writable = False

    def __init__(self, http_client: AsyncHttpClient, store: JsonStore) -> None:
        self.http = http_client
        self.store = store

    async def get_codes(self, ctx: SourceQueryContext) -> list[RedeemCode] | None:
        ttl = ctx.config.cache_ttl_sec
        if ttl > 0:
            fresh = self.store.read_cache(self.id, "codes", max_age_sec=ttl)
            if fresh and isinstance(fresh.data, list):
                return [RedeemCode(**x) for x in fresh.data if isinstance(x, dict)]

        url = (ctx.config.base_url or DEFAULT_CODES_URL).rstrip("/")
        res = await self.http.fetch_json(url, timeout_ms=ctx.config.timeout_ms)
        if not res.ok:
            stale = self.store.read_cache(self.id, "codes", max_age_sec=0)
            if stale and isinstance(stale.data, list):
                return [RedeemCode(**x) for x in stale.data if isinstance(x, dict)]
            raise RuntimeError(res.error or "Holyfox 兑换码接口不可达")

        raw_list = res.data.get("codes") if isinstance(res.data, dict) else []
        if not isinstance(raw_list, list) or not raw_list:
            return []

        normalized = normalize_holyfox_codes(raw_list)
        if normalized:
            self.store.write_cache(self.id, "codes", [c.__dict__ for c in normalized])
        return normalized
