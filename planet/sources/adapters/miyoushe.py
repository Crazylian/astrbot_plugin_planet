"""Miyoushe public BBS (gids=10, forums 949/950/951) client and adapter."""

from __future__ import annotations

import asyncio
import math
import re
from datetime import datetime, timezone
from typing import Any, Literal

from ...http_client import AsyncHttpClient, BackoffTracker
from ...models.types import (
    NewsItem,
    RedeemCode,
    ReservedAccountNote,
    ReservedGachaSummary,
)
from ...mysapi import (
    HYG_BBS_FORUM_MARKET,
    HYG_BBS_FORUM_OFFICIAL,
    HYG_BBS_GIDS,
    MysHygApi,
)
from ..base import IMiyousheClient, NewsQueryOptions, SourceAdapter, SourceQueryContext

_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SPACE_RE = re.compile(r"\s+")
_GUIDE_TITLE_RE = re.compile(r"攻略|指南|汇总|教学|图鉴|教程")


def _clean_summary(raw: Any, max_len: int = 140) -> str:
    text = _SPACE_RE.sub(" ", _HTML_TAG_RE.sub(" ", str(raw or ""))).strip()
    if not text:
        return "点击原文链接查看详细内容"
    return f"{text[:max_len]}…" if len(text) > max_len else text


MIN_VALID_TS = datetime(2020, 1, 1, tzinfo=timezone.utc).timestamp()
MAX_FUTURE_SKEW_SEC = 24 * 3600  # Loose ingestion bound for display parsing; rejects far-future/11-digit anomalies.
MAX_CLOCK_SKEW_SEC = 5 * 60  # Strict small clock-skew bound (5 min) for push scheduling & news_since baselines.


def is_valid_timestamp_window(
    ts: float,
    *,
    now: datetime | None = None,
    max_future_skew_sec: float = MAX_FUTURE_SKEW_SEC,
) -> bool:
    """Return True iff Unix epoch seconds `ts` falls in [2020-01-01 UTC, now + max_future_skew_sec]."""
    if not math.isfinite(ts):
        return False
    ref = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).timestamp()
    return MIN_VALID_TS <= ts <= ref + max(0.0, float(max_future_skew_sec))


def _parse_ts_iso(raw: Any, *, now: datetime | None = None) -> str:
    """Parse a Unix timestamp (s/ms) or ISO-8601 string into an ISO UTC timestamp.

    Returns an empty string when missing, invalid, pre-2020, or unreasonably far in the
    future (> now + 24h) so undated posts or abnormal 11-digit timestamps never poison
    `news_since` baselines.
    """
    if raw is None or isinstance(raw, bool):
        return ""
    if isinstance(raw, (int, float)):
        num = float(raw)
        if not math.isfinite(num) or num <= 0:
            return ""
        sec = num / 1000.0 if 1e12 <= num < 1e15 else num
        if not is_valid_timestamp_window(sec, now=now):
            return ""
        try:
            return datetime.fromtimestamp(sec, tz=timezone.utc).isoformat()
        except (OverflowError, OSError, ValueError):
            return ""

    text = str(raw).strip()
    if not text:
        return ""
    try:
        num = float(text)
    except ValueError:
        try:
            dt = datetime.fromisoformat(text.replace("Z", "+00:00"))
        except ValueError:
            return ""
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=timezone.utc)
        if not is_valid_timestamp_window(dt.timestamp(), now=now):
            return ""
        return dt.isoformat()

    if not math.isfinite(num) or num <= 0:
        return ""
    sec = num / 1000.0 if 1e12 <= num < 1e15 else num
    if not is_valid_timestamp_window(sec, now=now):
        return ""
    try:
        return datetime.fromtimestamp(sec, tz=timezone.utc).isoformat()
    except (OverflowError, OSError, ValueError):
        return ""


def _classify_kind(
    title: str,
    is_official: bool,
    fallback: Literal["official", "guide", "hot"],
) -> Literal["official", "guide", "hot"]:
    if is_official:
        return "official"
    if _GUIDE_TITLE_RE.search(title):
        return "guide"
    return fallback


MOCK_NEWS: list[NewsItem] = [
    NewsItem(
        id="mys-mock-1",
        title="【官方公告】《星布谷地》全平台公测前瞻汇总（Mock 预留数据）",
        summary="米游社接口暂时不可达，当前为预留适配器输出的模拟资讯：包含露卡树成长引导、星空街市联机上限与近期活动提示。",
        url="https://www.miyoushe.com/planet/",
        kind="official",
        origin="米游社 planet 版区（预留Mock）",
        published_at="2026-11-29T12:00:00+08:00",
        extracted_codes=["PETIT1204", "STARPLANET2026"],
        is_mock=True,
    ),
    NewsItem(
        id="mys-mock-2",
        title="【攻略汇总】友邻礼物偏好与星海旅行省电技巧整理（Mock 预留数据）",
        summary="前期切勿出售木材、树胶与基础矿石；云果升心可缩短作物生长时间，适合种植玩家优先培养。",
        url="https://www.miyoushe.com/planet/article/78277365",
        kind="guide",
        origin="米游社 planet 版区（预留Mock）",
        published_at="2026-11-28T18:30:00+08:00",
        is_mock=True,
    ),
    NewsItem(
        id="mys-mock-3",
        title="【热帖速递】蔬菜股市早晚轮次与跨星球高价囤货观察（Mock 预留数据）",
        summary="建议在菜价刷新前核对本轮溢价作物并及时跨星出手。",
        url="https://www.miyoushe.com/planet/",
        kind="hot",
        origin="米游社 planet 版区（预留Mock）",
        published_at="2026-11-27T20:10:00+08:00",
        is_mock=True,
    ),
]


class DefaultMockMiyousheClient(IMiyousheClient):
    async def fetch_news(self, limit: int = 5, options: NewsQueryOptions | None = None) -> list[NewsItem]:
        kind = (options.kind if options else "all") or "all"
        filtered = MOCK_NEWS if kind == "all" else [n for n in MOCK_NEWS if n.kind == kind]
        return list((filtered or MOCK_NEWS)[:limit])

    async def fetch_codes(self) -> list[RedeemCode]:
        return []

    async def fetch_gacha_records(self, uid: str) -> ReservedGachaSummary:
        return ReservedGachaSummary(
            uid=uid,
            available=False,
            reserved=True,
            is_mock=True,
            total_pulls=42,
            since_last_s=12,
            pity_limit=70,
            distribution={"典藏家具": 2, "精致部件": 11, "日常摆件": 29},
            note="米游社/官方抽卡导出接口暂未开放，当前为预留数据结构 Mock 演示。",
        )

    async def fetch_account_note(self, uid: str) -> ReservedAccountNote:
        return ReservedAccountNote(
            uid=uid,
            available=False,
            reserved=True,
            is_mock=True,
            stamina_current=125,
            stamina_max=160,
            recover_at="约 2 小时 55 分钟后回满",
            daily_commissions_done=3,
            daily_commissions_max=4,
            note="米游社星布谷地实时便签官方 API 暂未开放，当前为预留接口 Mock 演示。",
        )


class HygMiyousheClient(IMiyousheClient):
    """Public Miyoushe BBS client (gids=10, official=949, market=950) plus reserved endpoints."""

    def __init__(
        self,
        *,
        uid: str = "0",
        cookie: str = "",
        forum_id: int = HYG_BBS_FORUM_OFFICIAL,
        market_forum_id: int = HYG_BBS_FORUM_MARKET,
        gids: int = HYG_BBS_GIDS,
        bbs_base_url: str | None = None,
        enable_reserved_endpoints: bool = False,
        allow_mock_fallback: bool = False,
        http_client: AsyncHttpClient | None = None,
        fetcher: Any = None,
        timeout_ms: int = 8000,
    ) -> None:
        self.api = MysHygApi(
            uid,
            cookie,
            bbs_base_url=bbs_base_url,
            http_client=http_client,
            fetcher=fetcher,
            timeout_ms=timeout_ms,
        )
        self.forum_id = forum_id
        self.market_forum_id = market_forum_id
        self.gids = gids
        self.enable_reserved_endpoints = enable_reserved_endpoints
        self.allow_mock_fallback = bool(allow_mock_fallback)
        self._fallback = DefaultMockMiyousheClient()

    def _map_forum_post(
        self,
        item: dict[str, Any],
        idx: int,
        origin_label: str,
        default_kind: Literal["official", "guide", "hot"],
    ) -> NewsItem:
        post = item.get("post") if isinstance(item.get("post"), dict) else item
        post_id = str(post.get("post_id") or idx)
        title = str(post.get("subject") or "米游社动态").strip()
        user = item.get("user") if isinstance(item.get("user"), dict) else {}
        cert = user.get("certification") if isinstance(user.get("certification"), dict) else {}
        is_official = bool(
            item.get("is_official")
            or cert.get("type") == 1
            or int(post.get("f_forum_id") or 0) == HYG_BBS_FORUM_OFFICIAL
        )
        images = post.get("images") if isinstance(post.get("images"), list) else []
        cover = str(post.get("cover") or (images[0] if images else "") or "").strip()
        stat = item.get("stat") if isinstance(item.get("stat"), dict) else {}
        return NewsItem(
            id=f"mys-hyg-{post_id}",
            title=title,
            summary=_clean_summary(post.get("content") or post.get("describe")),
            url=f"https://www.miyoushe.com/planet/article/{post_id}",
            kind=_classify_kind(title, is_official, default_kind),
            origin=origin_label,
            published_at=_parse_ts_iso(post.get("created_at")),
            cover=cover,
            author=str(user.get("nickname") or ""),
            view_count=int(stat["view_num"]) if isinstance(stat.get("view_num"), (int, float)) else None,
            like_count=int(stat["like_num"]) if isinstance(stat.get("like_num"), (int, float)) else None,
            reply_count=int(stat["reply_num"]) if isinstance(stat.get("reply_num"), (int, float)) else None,
            is_mock=False,
        )

    async def _fetch_forum_posts(
        self,
        forum_id: int,
        *,
        is_good: bool = False,
        is_hot: bool = False,
        page_size: int = 10,
        origin_label: str,
        default_kind: Literal["official", "guide", "hot"],
    ) -> list[NewsItem]:
        res = await self.api.get_data(
            "bbsForumPosts",
            {
                "query": {
                    "forum_id": forum_id,
                    "gids": self.gids,
                    "is_good": is_good,
                    "is_hot": is_hot,
                    "page_size": page_size,
                    "sort_type": 1,
                }
            },
        )
        rows = (res.get("data") or {}).get("list") or []
        return [
            self._map_forum_post(item, idx, origin_label, default_kind)
            for idx, item in enumerate(rows)
            if isinstance(item, dict)
        ]

    async def _fetch_home_official(self) -> list[NewsItem]:
        res = await self.api.get_data(
            "bbsHomeNew",
            {
                "query": {
                    "gids": self.gids,
                    "parts": "1,3,4",
                    "device": "OnePlus IN2025",
                    "cpu": "placeholder",
                    "version": "3",
                }
            },
        )
        official_list = ((res.get("data") or {}).get("official") or {}).get("data") or []
        out: list[NewsItem] = []
        for idx, item in enumerate(official_list):
            if not isinstance(item, dict):
                continue
            post_id = str(item.get("post_id") or idx)
            img_obj = item.get("image") if isinstance(item.get("image"), dict) else {}
            cover = str(item.get("image_url") or img_obj.get("url") or "").strip()
            label = str(item.get("label") or "").strip()
            out.append(
                NewsItem(
                    id=f"mys-hyg-{post_id}",
                    title=str(item.get("title") or "星布谷地官方公告").strip(),
                    summary=f"米游社星布谷地官方{label}，点击原文查看完整内容" if label else "点击原文链接查看详细内容",
                    url=f"https://www.miyoushe.com/planet/article/{post_id}",
                    kind="official",
                    origin="米游社官方版区",
                    published_at=_parse_ts_iso(item.get("date")),
                    cover=cover,
                    label=label,
                    is_top=bool(item.get("is_top")),
                    author="星布谷地",
                    is_mock=False,
                )
            )
        return out

    async def fetch_news(self, limit: int = 10, options: NewsQueryOptions | None = None) -> list[NewsItem]:
        if not self.forum_id and not self.gids:
            if self.allow_mock_fallback:
                return await self._fallback.fetch_news(limit, options)
            return []

        kind = (options.kind if options else "all") or "all"
        if kind in ("hot", "guide"):
            items = await self._fetch_forum_posts(
                self.market_forum_id,
                is_hot=(kind == "hot"),
                is_good=(kind == "guide"),
                page_size=limit,
                origin_label="米游社星空街市",
                default_kind=kind,
            )
            return items[:limit]

        tasks = [
            self._fetch_forum_posts(
                self.forum_id,
                page_size=limit,
                origin_label="米游社官方版区",
                default_kind="official",
            ),
            self._fetch_home_official(),
        ]
        if kind == "all" and self.market_forum_id:
            tasks.append(
                self._fetch_forum_posts(
                    self.market_forum_id,
                    is_hot=True,
                    page_size=max(4, math.ceil(limit / 2)),
                    origin_label="米游社星空街市",
                    default_kind="hot",
                )
            )

        settled = await asyncio.gather(*tasks, return_exceptions=True)
        if all(isinstance(r, BaseException) for r in settled):
            first_err = settled[0]
            assert isinstance(first_err, BaseException)
            raise first_err

        forum_official = settled[0] if isinstance(settled[0], list) else []
        home_official = settled[1] if isinstance(settled[1], list) else []
        market_hot = settled[2] if len(settled) > 2 and isinstance(settled[2], list) else []

        merged: dict[str, NewsItem] = {item.id: item for item in forum_official}
        for item in home_official:
            existing = merged.get(item.id)
            if existing:
                existing.label = item.label or existing.label
                existing.is_top = existing.is_top or item.is_top
                existing.cover = existing.cover or item.cover
                if not existing.published_at and item.published_at:
                    existing.published_at = item.published_at
            else:
                merged[item.id] = item
        for item in market_hot:
            merged.setdefault(item.id, item)

        def _sort_key(n: NewsItem) -> tuple[int, int, float]:
            try:
                ts = datetime.fromisoformat(n.published_at.replace("Z", "+00:00")).timestamp()
            except ValueError:
                ts = 0.0
            official_rank = 1 if (kind == "all" and n.kind == "official") else 0
            return (1 if n.is_top else 0, official_rank, ts)

        ordered = sorted(merged.values(), key=_sort_key, reverse=True)
        return ordered[:limit]

    async def fetch_gacha_records(self, uid: str) -> ReservedGachaSummary | None:
        if not self.enable_reserved_endpoints:
            if self.allow_mock_fallback:
                return await self._fallback.fetch_gacha_records(uid)
            return None
        api = (
            self.api
            if uid == self.api.uid
            else MysHygApi(
                uid,
                self.api.cookie,
                server=self.api.server,
                game_biz=self.api.game_biz,
                http_client=self.api._http_client,
                fetcher=self.api._fetcher,
            )
        )
        res = await api.get_data("hygGachaRecord", {"gachaType": 1, "endId": 0})
        rows = (res.get("data") or {}).get("list") or []
        return ReservedGachaSummary(
            uid=uid,
            available=False,
            reserved=True,
            is_mock=False,
            total_pulls=len(rows),
            note="已通过 hyg_cn 预留接口拉取原始响应（数据结构待按星布谷地正式接口适配）。",
        )

    async def fetch_account_note(self, uid: str) -> ReservedAccountNote | None:
        if not self.enable_reserved_endpoints:
            if self.allow_mock_fallback:
                return await self._fallback.fetch_account_note(uid)
            return None
        api = (
            self.api
            if uid == self.api.uid
            else MysHygApi(
                uid,
                self.api.cookie,
                server=self.api.server,
                game_biz=self.api.game_biz,
                http_client=self.api._http_client,
                fetcher=self.api._fetcher,
            )
        )
        res = await api.get_data("hygNote")
        d = res.get("data") or {}
        return ReservedAccountNote(
            uid=uid,
            available=False,
            reserved=True,
            is_mock=False,
            stamina_current=int(d.get("current_stamina") or d.get("stamina") or 0),
            stamina_max=int(d.get("max_stamina") or 160),
            daily_commissions_done=int(d.get("daily_done") or 0),
            daily_commissions_max=int(d.get("daily_max") or 4),
            note="已通过 hyg_cn 预留便签接口拉取原始响应（字段映射待按星布谷地正式接口适配）。",
        )


class MiyousheAdapter(SourceAdapter):
    """Public Miyoushe BBS adapter with polite throttling, exponential backoff, and cache fallback."""

    id = "miyoushe"
    writable = False

    def __init__(
        self,
        client: IMiyousheClient | None = None,
        *,
        base_cooldown_ms: int = 30 * 60 * 1000,
        max_cooldown_ms: int = 4 * 60 * 60 * 1000,
        allow_mock_fallback: bool = False,
    ) -> None:
        self.allow_mock_fallback = bool(allow_mock_fallback)
        self.client: IMiyousheClient = client or HygMiyousheClient(allow_mock_fallback=self.allow_mock_fallback)
        self.backoff = BackoffTracker(base_cooldown_ms, max_cooldown_ms)
        self._news_cache: dict[str, list[NewsItem]] = {}

    def set_client(self, client: IMiyousheClient) -> None:
        self.client = client
        self.backoff.reset()
        self._news_cache.clear()

    def reset_client_to_mock(self) -> None:
        self.client = DefaultMockMiyousheClient()
        self.backoff.reset()
        self._news_cache.clear()

    async def get_news(
        self, ctx: SourceQueryContext, options: NewsQueryOptions | None = None
    ) -> list[NewsItem] | None:
        opts = options or NewsQueryOptions()
        is_mock_client = isinstance(self.client, DefaultMockMiyousheClient)
        cache_key = opts.kind or "all"
        cached = self._news_cache.get(cache_key) or []

        if not is_mock_client:
            allowed, _ = self.backoff.can_run()
            if not allowed and cached:
                return list(cached[: opts.limit])

        try:
            items = await self.client.fetch_news(opts.limit, opts)
            if not is_mock_client:
                self.backoff.record_success()
            if items:
                self._news_cache[cache_key] = list(items)
            return items
        except Exception:
            if not is_mock_client:
                self.backoff.record_failure()
            if cached:
                return list(cached[: opts.limit])
            if ctx.config.reserved and self.allow_mock_fallback:
                return await DefaultMockMiyousheClient().fetch_news(opts.limit, opts)
            raise

    async def get_codes(self, ctx: SourceQueryContext) -> list[RedeemCode] | None:
        return None

    async def get_gacha_summary(self, uid: str, ctx: SourceQueryContext) -> ReservedGachaSummary | None:
        return await self.client.fetch_gacha_records(uid)

    async def get_account_note(self, uid: str, ctx: SourceQueryContext) -> ReservedAccountNote | None:
        return await self.client.fetch_account_note(uid)
