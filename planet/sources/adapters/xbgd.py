"""Xingguang Station (星光小站) dynamic community source adapter with TTL cache & outage fallback."""

from __future__ import annotations

import asyncio
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from urllib.parse import quote

from ...http_client import AsyncHttpClient
from ...models.types import (
    RankingEntry,
    ShopReport,
    TeamPost,
    TradeItem,
    VegPriceItem,
    VegPriceRound,
)
from ...storage import JsonStore
from ..base import SourceAdapter, SourceQueryContext

DEFAULT_XBGD_BASE = "https://xbgd.sanha2333.cn/api"
BJ_TZ = timezone(timedelta(hours=8))


def compute_veg_countdown(
    now: datetime | None = None,
    refresh_hours: tuple[int, ...] = (12, 20),
) -> tuple[str, str, str]:
    """Compute current veg-price round label, next refresh ISO time, and Chinese countdown."""
    current = (now or datetime.now(BJ_TZ)).astimezone(BJ_TZ)
    sorted_hours = sorted({h % 24 for h in refresh_hours}) or [12, 20]

    next_dt: datetime | None = None
    for h in sorted_hours:
        candidate = current.replace(hour=h, minute=0, second=0, microsecond=0)
        if candidate > current:
            next_dt = candidate
            break
    if next_dt is None:
        next_dt = (current + timedelta(days=1)).replace(
            hour=sorted_hours[0], minute=0, second=0, microsecond=0
        )

    diff_sec = max(0, int((next_dt - current).total_seconds()))
    hours = diff_sec // 3600
    mins = (diff_sec % 3600) // 60

    if len(sorted_hours) >= 2:
        h0, h1 = sorted_hours[0], sorted_hours[1]
        if h0 <= current.hour < h1:
            round_label = f"日间轮次（{h0:02d}:00-{h1:02d}:00）"
        else:
            round_label = f"夜间轮次（{h1:02d}:00-{h0:02d}:00）"
    else:
        round_label = f"菜价轮次（下次 {next_dt.hour:02d}:00 刷新）"

    return round_label, next_dt.isoformat(), f"{hours}小时{mins}分钟"


def _veg_round_to_dict(r: VegPriceRound) -> dict[str, Any]:
    return {
        "roundLabel": r.round_label,
        "nextRefreshAt": r.next_refresh_at,
        "countdownText": r.countdown_text,
        "presets": list(r.presets),
        "items": [
            {
                "crop": i.crop,
                "price": i.price,
                "prevPrice": i.prev_price,
                "changePct": i.change_pct,
                "trend": i.trend,
                "reporter": i.reporter,
                "starCode": i.star_code,
                "updatedAt": i.updated_at,
                "history": list(i.history),
            }
            for i in r.items
        ],
    }


def _veg_round_from_dict(d: dict[str, Any]) -> VegPriceRound:
    return VegPriceRound(
        round_label=str(d.get("roundLabel") or ""),
        next_refresh_at=str(d.get("nextRefreshAt") or ""),
        countdown_text=str(d.get("countdownText") or ""),
        presets=list(d.get("presets") or []),
        items=[
            VegPriceItem(
                crop=str(x.get("crop") or "未知作物"),
                price=float(x.get("price") or 0),
                prev_price=float(x.get("prevPrice") or 0),
                change_pct=float(x.get("changePct") or 0),
                trend=x.get("trend") if x.get("trend") in ("up", "down", "flat") else "flat",
                reporter=str(x.get("reporter") or "社区玩家"),
                star_code=str(x.get("starCode") or ""),
                updated_at=str(x.get("updatedAt") or ""),
                history=[float(h) for h in (x.get("history") or [])],
            )
            for x in (d.get("items") or [])
            if isinstance(x, dict)
        ],
    )


async def _fetch_paged_items(
    http: AsyncHttpClient,
    url: str,
    *,
    timeout_ms: int,
    item_keys: tuple[str, ...] = ("items",),
    search: str = "",
    max_pages: int = 50,
    headers: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], bool, str]:
    """Fetch every cursor page of an xbgd list endpoint (limit=100 per page)."""
    kw = (search or "").strip()
    sq = f"&search={quote(kw, safe='')}" if kw else ""
    rows: list[dict[str, Any]] = []
    seen_cursors: set[str] = set()
    cursor = ""
    ok = True
    error = ""
    sep = "&" if "?" in url else "?"
    for _ in range(max_pages):
        cursor_qs = f"&cursor={quote(cursor, safe='')}" if cursor else ""
        res = await http.fetch_json(
            f"{url}{sep}limit=100{sq}{cursor_qs}",
            headers=headers,
            timeout_ms=timeout_ms,
        )
        if not res.ok:
            ok = False
            error = res.error or "接口异常"
            break
        box = res.data.get("data") if isinstance(res.data, dict) else None
        if not isinstance(box, dict):
            box = res.data if isinstance(res.data, dict) else {}
        page_rows: list[Any] = []
        for key in item_keys:
            maybe = box.get(key)
            if isinstance(maybe, list) and maybe:
                page_rows = maybe
                break
        rows.extend(r for r in page_rows if isinstance(r, dict))
        next_cursor = str(box.get("nextCursor") or "")
        has_more = bool(box.get("hasMore"))
        if not has_more or not next_cursor or next_cursor in seen_cursors:
            break
        cursor = next_cursor
        seen_cursors.add(cursor)
    return rows, ok, error


class XbgdAdapter(SourceAdapter):
    """Xingguang Station adapter with TTL cache and stale-cache fallback on outage."""

    id = "xbgd"
    writable = True

    def __init__(
        self,
        http_client: AsyncHttpClient,
        store: JsonStore,
        *,
        refresh_hours: tuple[int, ...] = (12, 20),
    ) -> None:
        self.http = http_client
        self.store = store
        self.refresh_hours = refresh_hours

    def _base(self, ctx: SourceQueryContext) -> str:
        return (ctx.config.base_url or DEFAULT_XBGD_BASE).rstrip("/")

    def _headers(self, ctx: SourceQueryContext) -> dict[str, str]:
        if not ctx.config.token:
            return {}
        return {
            "Authorization": f"Bearer {ctx.config.token}",
            "X-Service-Token": ctx.config.token,
        }

    async def get_veg_prices(
        self, ctx: SourceQueryContext, search: str = ""
    ) -> VegPriceRound | None:
        ttl = ctx.config.cache_ttl_sec
        if ttl > 0:
            fresh = self.store.read_cache(self.id, "vegPrices", max_age_sec=ttl)
            if fresh and isinstance(fresh.data, dict):
                return _veg_round_from_dict(fresh.data)

        base = self._base(ctx)
        timeout = ctx.config.timeout_ms
        tickets_result, preset_res = await asyncio.gather(
            _fetch_paged_items(
                self.http,
                f"{base}/tickets?type=vegetable_price",
                timeout_ms=timeout,
                item_keys=("items", "tickets"),
                search=search,
                max_pages=30,
                headers=self._headers(ctx),
            ),
            self.http.fetch_json(
                f"{base}/admin/vegetable-preset/public",
                headers=self._headers(ctx),
                timeout_ms=timeout,
            ),
        )
        tickets_rows, tickets_ok, tickets_err = tickets_result
        if not tickets_ok and not preset_res.ok:
            stale = self.store.read_cache(self.id, "vegPrices", max_age_sec=0)
            if stale and isinstance(stale.data, dict):
                return _veg_round_from_dict(stale.data)
            raise RuntimeError(tickets_err or "星光小站菜价接口不可达")

        preset_box = preset_res.data.get("data") if isinstance(preset_res.data, dict) else []
        presets = [str(x) for x in preset_box] if isinstance(preset_box, list) else []
        raw_items = tickets_rows if tickets_ok else []

        if not raw_items:
            stale = self.store.read_cache(self.id, "vegPrices", max_age_sec=0)
            if stale and isinstance(stale.data, dict):
                return _veg_round_from_dict(stale.data)
            return None

        items: list[VegPriceItem] = []
        for row in raw_items:
            if not isinstance(row, dict):
                continue
            price = float(row.get("price") or row.get("current_price") or row.get("related_value") or 0)
            prev_price = float(row.get("prev_price") or row.get("base_price") or price)
            change_pct = round(((price - prev_price) / prev_price) * 100, 1) if prev_price > 0 else 0.0
            trend: Literal["up", "down", "flat"] = "up" if change_pct > 0 else ("down" if change_pct < 0 else "flat")
            items.append(
                VegPriceItem(
                    crop=str(row.get("crop_name") or row.get("related_name") or row.get("crop") or row.get("name") or "未知作物"),
                    price=price,
                    prev_price=prev_price,
                    change_pct=change_pct,
                    trend=trend,
                    reporter=str(row.get("author_name") or row.get("reporter") or "社区玩家"),
                    star_code=str(row.get("star_code") or ""),
                    updated_at=str(row.get("created_at") or row.get("updated_at") or ""),
                )
            )

        round_label, next_refresh, countdown = compute_veg_countdown(refresh_hours=self.refresh_hours)
        result = VegPriceRound(
            round_label=round_label,
            next_refresh_at=next_refresh,
            countdown_text=countdown,
            items=items,
            presets=presets,
        )
        self.store.write_cache(self.id, "vegPrices", _veg_round_to_dict(result))
        return result

    async def get_rankings(self, species: str | None, ctx: SourceQueryContext) -> list[RankingEntry] | None:
        ttl = ctx.config.cache_ttl_sec
        entries: list[RankingEntry] | None = None
        if ttl > 0:
            fresh = self.store.read_cache(self.id, "ranking", max_age_sec=ttl)
            if fresh and isinstance(fresh.data, list):
                entries = [RankingEntry(**r) for r in fresh.data if isinstance(r, dict)]

        if entries is None:
            res = await self.http.fetch_json(
                f"{self._base(ctx)}/rankings/top",
                headers=self._headers(ctx),
                timeout_ms=ctx.config.timeout_ms,
            )
            if not res.ok:
                stale = self.store.read_cache(self.id, "ranking", max_age_sec=0)
                if stale and isinstance(stale.data, list):
                    entries = [RankingEntry(**r) for r in stale.data if isinstance(r, dict)]
                else:
                    raise RuntimeError(res.error or "星光小站排行榜接口异常")
            else:
                groups = (res.data.get("data") or {}).get("groups") or [] if isinstance(res.data, dict) else []
                parsed: list[RankingEntry] = []
                for g in groups:
                    if not isinstance(g, dict):
                        continue
                    cat = str(g.get("category") or "其他")
                    rows = (g.get("size") or {}).get("items") or g.get("items") or []
                    for r in rows:
                        if not isinstance(r, dict):
                            continue
                        parsed.append(
                            RankingEntry(
                                id=str(r.get("id") or ""),
                                species=str(
                                    r.get("creature_name")
                                    or r.get("item_name")
                                    or r.get("species")
                                    or r.get("related_name")
                                    or "未知物种"
                                ),
                                category=cat,
                                size_cm=float(r.get("size") or r.get("size_cm") or r.get("related_value") or 0),
                                player_name=str(r.get("player_name") or r.get("author_name") or "匿名玩家"),
                                player_qq=str(r.get("author_qq") or ""),
                                catch_count=int(r.get("capture_count") or r.get("catch_count") or 1),
                                status="approved",
                                updated_at=str(r.get("updated_at") or r.get("created_at") or ""),
                                source="星光小站",
                            )
                        )
                if not parsed:
                    return None
                self.store.write_cache(self.id, "ranking", [e.__dict__ for e in parsed])
                entries = parsed

        if not species:
            return entries
        q = species.strip().lower()
        return [e for e in entries if q in e.species.lower()]

    async def get_team_posts(self, ctx: SourceQueryContext) -> list[TeamPost] | None:
        res = await self.http.fetch_json(
            f"{self._base(ctx)}/team-up",
            headers=self._headers(ctx),
            timeout_ms=ctx.config.timeout_ms,
        )
        if not res.ok:
            stale = self.store.read_cache(self.id, "team", max_age_sec=0)
            if stale and isinstance(stale.data, list):
                return [TeamPost(**r) for r in stale.data if isinstance(r, dict)]
            raise RuntimeError(res.error or "星光小站组队接口异常")
        rows = (res.data.get("data") or {}).get("items") or [] if isinstance(res.data, dict) else []
        if not rows:
            return None
        mapped = [
            TeamPost(
                id=str(r.get("id") or ""),
                type="friend" if r.get("type") == "friend" else "team",
                title=str(r.get("title") or r.get("content") or "组队/交友"),
                content=str(r.get("description") or r.get("content") or r.get("title") or ""),
                game=str(r.get("game") or ""),
                planet_code=str(r.get("starCode") or r.get("star_code") or r.get("planet_code") or ""),
                time_slot=str(r.get("time_slot") or ""),
                author_qq=str(r.get("author_qq") or ""),
                author_uid=str(r.get("authorUid") or r.get("author_uid") or ""),
                author_name=str(r.get("authorName") or r.get("author_name") or "星谷旅人"),
                max_players=int(r.get("maxPlayers") or r.get("max_players") or 4),
                member_count=int(r.get("memberCount") or len(r.get("members") or []) or 1),
                members=list(r.get("members") or []),
                start_at=str(r.get("startAt") or r.get("start_at") or ""),
                status="closed" if r.get("status") == "closed" else "open",
                created_at=str(r.get("created_at") or ""),
                source="星光小站",
            )
            for r in rows
            if isinstance(r, dict)
        ]
        self.store.write_cache(self.id, "team", [m.__dict__ for m in mapped])
        return mapped

    async def create_team_post(self, post: TeamPost, ctx: SourceQueryContext) -> TeamPost | None:
        if not ctx.config.token:
            return None
        res = await self.http.fetch_json(
            f"{self._base(ctx)}/team-up",
            method="POST",
            headers=self._headers(ctx),
            body={
                "title": post.title,
                "description": post.content,
                "planet_code": post.planet_code,
                "time_slot": post.time_slot,
                "author_name": post.author_name,
                "author_qq": post.author_qq,
            },
            timeout_ms=ctx.config.timeout_ms,
        )
        if not res.ok or not (isinstance(res.data, dict) and res.data.get("success", True)):
            raise RuntimeError(res.error or "星光小站组队写入失败")
        created_id = str(((res.data or {}).get("data") or {}).get("id") or post.id)
        return TeamPost(**{**post.__dict__, "id": created_id, "source": "星光小站"})

    async def get_trades(
        self,
        trade_type: Literal["consignment", "wanted", "all"],
        ctx: SourceQueryContext,
        search: str = "",
    ) -> list[TradeItem] | None:
        base = self._base(ctx)
        timeout = ctx.config.timeout_ms
        endpoints: list[tuple[Literal["consignment", "wanted"], str]] = []
        if trade_type in ("consignment", "all"):
            endpoints.append(("consignment", f"{base}/shop/consignment/items"))
        if trade_type in ("wanted", "all"):
            endpoints.append(("wanted", f"{base}/shop/wanted/items"))

        results = await asyncio.gather(
            *(
                _fetch_paged_items(
                    self.http,
                    url,
                    timeout_ms=timeout,
                    search=search,
                    max_pages=400,
                    headers=self._headers(ctx),
                )
                for _, url in endpoints
            )
        )
        if results and all(not ok for _, ok, _ in results):
            stale = self.store.read_cache(self.id, f"trade_{trade_type}", max_age_sec=0)
            if stale and isinstance(stale.data, list):
                return [TradeItem(**x) for x in stale.data if isinstance(x, dict)]
            first_error = next((err for _, _, err in results if err), "")
            raise RuntimeError(first_error or "星光小站寄售/求购接口异常")

        items: list[TradeItem] = []
        for (kind, _), (rows, ok, _) in zip(endpoints, results, strict=False):
            if not ok:
                continue
            for r in rows:
                if not isinstance(r, dict):
                    continue
                price_raw = r.get("price_ref") or r.get("price")
                items.append(
                    TradeItem(
                        id=str(r.get("id") or ""),
                        type=kind,
                        item_name=str(r.get("item_name") or r.get("itemName") or r.get("title") or "未知物品"),
                        quantity=int(r.get("quantity") or r.get("item_count") or 1),
                        price_ref=str(price_raw) if price_raw is not None else "",
                        note=str(r.get("note") or r.get("description") or ""),
                        star_code=str(r.get("star_code") or ""),
                        author_qq=str(r.get("author_qq") or ""),
                        author_name=str(r.get("author_name") or "星谷玩家"),
                        status="closed" if r.get("status") == "closed" else "open",
                        created_at=str(r.get("created_at") or ""),
                        source="星光小站",
                    )
                )
        if not items:
            return None
        self.store.write_cache(self.id, f"trade_{trade_type}", [i.__dict__ for i in items])
        return items

    async def get_shop_reports(
        self, ctx: SourceQueryContext, search: str = ""
    ) -> list[ShopReport] | None:
        base = self._base(ctx)
        timeout = ctx.config.timeout_ms
        rows, ok, error = await _fetch_paged_items(
            self.http,
            f"{base}/shop/shop/items",
            timeout_ms=timeout,
            search=search,
            max_pages=200 if (search or "").strip() else 50,
            headers=self._headers(ctx),
        )
        if not ok:
            stale = self.store.read_cache(self.id, "shop", max_age_sec=0)
            if stale and isinstance(stale.data, list):
                return [ShopReport(**x) for x in stale.data if isinstance(x, dict)]
            raise RuntimeError(error or "星光小站商店接口异常")
        if not rows:
            return None
        mapped = [
            ShopReport(
                id=str(r.get("id") or ""),
                shop_type="tv" if r.get("shop_type") == "tv" else "glenn",
                items=list(r["items"]) if isinstance(r.get("items"), list) else [str(r.get("item_name") or r.get("title") or "商店商品")],
                note=str(r.get("note") or r.get("description") or ""),
                author_qq=str(r.get("author_qq") or ""),
                author_name=str(r.get("author_name") or "星谷玩家"),
                status="approved",
                reported_at=str(r.get("created_at") or ""),
                source="星光小站",
            )
            for r in rows
            if isinstance(r, dict)
        ]
        self.store.write_cache(self.id, "shop", [m.__dict__ for m in mapped])
        return mapped

    async def get_planet_shares(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        res = await self.http.fetch_json(
            f"{self._base(ctx)}/planet-share",
            headers=self._headers(ctx),
            timeout_ms=ctx.config.timeout_ms,
        )
        if not res.ok:
            stale = self.store.read_cache(self.id, "planetShare", max_age_sec=0)
            if stale and isinstance(stale.data, list):
                return stale.data
            raise RuntimeError(res.error or "星光小站星球分享接口异常")
        rows = (res.data.get("data") or {}).get("items") or [] if isinstance(res.data, dict) else []
        if not rows:
            return None
        mapped: list[dict[str, Any]] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            title = str(r.get("title") or "星球分享")
            code_match = re.search(r"\d{4,10}", title)
            code = str(r.get("workshop_code") or r.get("share_code") or (code_match.group(0) if code_match else r.get("id")))
            mapped.append(
                {
                    "id": str(r.get("id") or ""),
                    "code": code,
                    "title": title,
                    "description": str(r.get("description") or ""),
                    "authorName": str(r.get("uploaderName") or r.get("author_name") or "建筑师"),
                    "workshopUrl": f"https://petitmaker.com.cn/?id={code}",
                    "source": "星光小站",
                }
            )
        self.store.write_cache(self.id, "planetShare", mapped)
        return mapped
