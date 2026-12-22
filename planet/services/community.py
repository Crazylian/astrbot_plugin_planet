"""Community services: veg prices, Glenn shop, consignment/wanted, team-up, invites, ranking, activities, workshop, AI QA & public Miyoushe BBS news."""

from __future__ import annotations

import inspect
import json
import random
import re
from collections import OrderedDict
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Literal

from ..config import PluginConfig
from ..data.loader import PlanetDataLoader
from ..fuzzy import fuzzy_filter
from ..models.types import (
    BindAccount,
    NewsItem,
    RankingEntry,
    SourceResult,
    TradeItem,
)
from ..safety import (
    contains_sensitive_credential_in_views,
    is_official_planet_url,
    moderate_text,
    validate_share_code,
)
from ..scope import parse_umo
from ..sources.adapters.xbgd import BJ_TZ, compute_veg_countdown
from ..sources.base import NewsQueryOptions
from ..sources.manager import DataSourceManager
from ..sources.site_api import SiteApiClient
from ..storage import CooldownTracker, JsonStore, redact_secrets
from .catalog import CatalogService

TEAM_GAMES = ("啊咪啦牌", "飞行棋", "街市转盘")
TRADE_COMPLIANCE_TIP = "交易请在游戏内完成，谨防私下交易受骗"
ACTIVITY_DISCLAIMER = (
    "免责声明：社区活动由主办方自行组织，本插件仅转达公开信息，不参与报名与奖励发放。"
    "请勿向任何人转账、代充、提供账号密码或验证码；奖励以主办方公告为准，谨防冒充主办方的诈骗。"
)
PETITMAKER_URL = "https://petitmaker.com.cn/"

_STAR_CODE_RE = re.compile(r"^[A-Za-z0-9]{4,20}$")
_SHARE_CODE_URL_RE = re.compile(r"(?:shareCode|m_code)=([A-Za-z0-9-]+)", re.I)
_TEAM_TIME_RE = re.compile(r"(?:(\d{2,4})[/-])?(\d{1,2})[/-](\d{1,2})\s+(\d{1,2}):(\d{2})")
_KV_PRICE_RE = re.compile(r"^(.+?)\s*[:：]\s*(-?\d+(?:\.\d+)?)\s*$")
MAX_SNAPSHOT_SCOPES = 256


def build_snapshot_scope_key(
    *,
    platform_id: str = "",
    platform_name: str = "",
    is_group: bool = False,
    group_id: str = "",
    user_id: str = "",
    umo: str = "",
    namespace: str = "",
) -> str:
    """Build a deterministic per-session snapshot isolation key (group-scoped or private-user-scoped)."""
    pid = (platform_id or "").strip()
    raw_umo = (umo or "").strip()
    if not pid and raw_umo:
        parsed = parse_umo(raw_umo)
        if parsed is not None:
            pid = parsed.platform_id
    if not pid:
        pid = (platform_name or "").strip() or "default"

    gid = (group_id or "").strip()
    uid = (user_id or "").strip()
    if is_group and gid:
        core = f"{pid}:group:{gid}"
    elif not is_group and uid:
        core = f"{pid}:private:{uid}"
    elif raw_umo:
        core = f"umo:{raw_umo}"
    else:
        core = "__default__"

    ns = (namespace or "").strip()
    return f"{ns}:{core}" if ns else core


def extract_ticket_prices(ticket: dict[str, Any]) -> list[tuple[str, float]]:
    """Parse crop price entries from a Xingguang vegetable_price ticket (handles related_name & cropsData)."""
    out: list[tuple[str, float]] = []

    def _push(crop: Any, price: Any) -> None:
        c = str(crop or "").strip()
        if not c:
            return
        try:
            p = float(price)
        except (TypeError, ValueError):
            return
        out.append((c, p))

    if ticket.get("cropName") and ticket.get("price") is not None:
        _push(ticket["cropName"], ticket["price"])

    cd = ticket.get("cropsData")
    if isinstance(cd, str):
        try:
            cd = json.loads(cd)
        except json.JSONDecodeError:
            for seg in re.split(r"[|,;，；\n]+", cd):
                m = _KV_PRICE_RE.match(seg.strip())
                if m:
                    _push(m.group(1), m.group(2))
            cd = None
    if isinstance(cd, list):
        for entry in cd:
            if isinstance(entry, dict):
                _push(entry.get("crop") or entry.get("name"), entry.get("price", entry.get("value")))
    elif isinstance(cd, dict):
        crops = cd.get("crops")
        prices = cd.get("prices")
        if isinstance(crops, list) and isinstance(prices, list):
            for c, p in zip(crops, prices, strict=False):
                _push(c, p)
    return out


def format_bj_short(iso: str) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        bj = dt.astimezone(BJ_TZ)
        return f"{bj.month}/{bj.day} {bj.hour:02d}:{bj.minute:02d}"
    except ValueError:
        return str(iso)


def format_short_time(iso: str) -> str:
    if not iso:
        return ""
    try:
        dt = datetime.fromisoformat(str(iso).replace("Z", "+00:00"))
        bj = dt.astimezone(BJ_TZ)
        return f"{bj.month:02d}-{bj.day:02d} {bj.hour:02d}:{bj.minute:02d}"
    except ValueError:
        return str(iso)


def parse_team_start_time(raw: str, *, now: datetime | None = None) -> datetime | None:
    m = _TEAM_TIME_RE.search(str(raw or ""))
    if not m:
        return None
    current_bj = (now or datetime.now(BJ_TZ)).astimezone(BJ_TZ)
    explicit_year: int | None = None
    if m.group(1):
        y_raw = int(m.group(1))
        explicit_year = 2000 + y_raw if len(m.group(1)) == 2 else y_raw
    month, day, hour, minute = int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))
    year = explicit_year or current_bj.year
    try:
        dt = datetime(year, month, day, hour, minute, tzinfo=BJ_TZ)
    except ValueError:
        return None
    if explicit_year is None and dt < current_bj - timedelta(minutes=1):
        try:
            dt = datetime(year + 1, month, day, hour, minute, tzinfo=BJ_TZ)
        except ValueError:
            return None
    return dt


def is_activity_ended(activity: dict[str, Any], *, now: datetime | None = None) -> bool:
    if not activity:
        return False
    if activity.get("phase") == "ended":
        return True
    end_at = activity.get("endAt")
    if end_at:
        try:
            dt = datetime.fromisoformat(str(end_at).replace("Z", "+00:00"))
            current = now or datetime.now(timezone.utc)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=BJ_TZ)
            return dt < current
        except ValueError:
            pass
    return False


class CommunityService:
    """Orchestrates Xingguang Station API, multi-source fallback, UGC cooldowns, and public Miyoushe BBS."""

    def __init__(
        self,
        config: PluginConfig,
        loader: PlanetDataLoader,
        store: JsonStore,
        source_manager: DataSourceManager,
        site_api: SiteApiClient,
        catalog: CatalogService,
        *,
        max_snapshot_scopes: int = MAX_SNAPSHOT_SCOPES,
    ) -> None:
        self.config = config
        self.loader = loader
        self.store = store
        self.source_manager = source_manager
        self.site_api = site_api
        self.catalog = catalog
        self.cooldowns = CooldownTracker()
        self._max_snapshot_scopes = max(1, int(max_snapshot_scopes))
        self._team_snapshots: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()
        self._activity_snapshots: OrderedDict[str, list[dict[str, Any]]] = OrderedDict()

    @staticmethod
    def _normalize_snapshot_scope(scope_key: str | None) -> str:
        s = (scope_key or "").strip()
        return s if s else "__default__"

    def _set_snapshot(
        self,
        store: OrderedDict[str, list[dict[str, Any]]],
        scope_key: str | None,
        items: list[dict[str, Any]],
    ) -> None:
        key = self._normalize_snapshot_scope(scope_key)
        store[key] = list(items)
        store.move_to_end(key)
        while len(store) > self._max_snapshot_scopes:
            store.popitem(last=False)

    def _get_snapshot(
        self,
        store: OrderedDict[str, list[dict[str, Any]]],
        scope_key: str | None,
    ) -> list[dict[str, Any]] | None:
        key = self._normalize_snapshot_scope(scope_key)
        snap = store.get(key)
        if snap is not None:
            store.move_to_end(key)
        return snap

    # ---------- Veg Prices ----------

    async def get_veg_prices_view(self, keyword: str = "") -> dict[str, Any]:
        """Fetch today's veg prices (Xingguang live tickets -> DataSourceManager fallback)."""
        round_label, _, countdown = compute_veg_countdown(refresh_hours=self.config.veg_refresh_hours)
        presets: list[str] = []
        try:
            presets = await self.site_api.get_veg_preset()
        except Exception:
            presets = []

        tickets: list[dict[str, Any]] = []
        source_name = "星光小站"
        is_mock = False
        live_error = ""
        try:
            tickets = await self.site_api.get_veg_tickets()
        except Exception as exc:
            live_error = redact_secrets(str(exc))

        if not tickets:
            # Fallback to DataSourceManager (cached xbgd -> local UGC -> mock)
            res = await self.source_manager.query_first("vegPrices", lambda a, ctx: a.get_veg_prices(ctx))
            if res.ok and res.data:
                source_name = res.meta.source_name
                is_mock = res.meta.is_mock
                presets = presets or list(res.data.presets)
                round_label = res.data.round_label or round_label
                countdown = res.data.countdown_text or countdown
                tickets = [
                    {
                        "cropName": item.crop,
                        "price": item.price,
                        "starCode": item.star_code or "-",
                        "authorName": item.reporter,
                        "title": item.crop,
                        "content": f"{item.crop}:{item.price}",
                    }
                    for item in res.data.items
                ]

        kw = (keyword or "").strip()
        if kw and tickets:
            canonical = self.catalog.resolve_alias(kw)
            direct = [
                t
                for t in tickets
                if kw in f"{t.get('title', '')} {t.get('content', '')} {t.get('cropName', '')}"
                or canonical in f"{t.get('title', '')} {t.get('content', '')} {t.get('cropName', '')}"
            ]
            tickets = direct or fuzzy_filter(
                tickets,
                kw,
                lambda t: str(t.get("cropName") or t.get("title") or ""),
                alias_map=self.loader.get_alias_map(),
            )

        crop_map: dict[str, list[dict[str, Any]]] = {}
        for t in tickets:
            for crop, price in extract_ticket_prices(t):
                crop_map.setdefault(crop, []).append(
                    {
                        "star": str(t.get("starCode") or "-"),
                        "price": price,
                        "author": str(t.get("authorName") or ""),
                    }
                )

        if kw and crop_map:
            canonical = self.catalog.resolve_alias(kw)
            matched_crops = {c: rows for c, rows in crop_map.items() if kw in c or canonical in c}
            if matched_crops:
                crop_map = matched_crops

        ranked_crops: list[dict[str, Any]] = []
        for crop, rows in crop_map.items():
            dedup: list[dict[str, Any]] = []
            seen: set[tuple[str, float]] = set()
            for r in sorted(rows, key=lambda x: x["price"], reverse=True):
                k = (r["star"], r["price"])
                if k in seen:
                    continue
                seen.add(k)
                dedup.append(r)
                if len(dedup) >= 5:
                    break
            max_price = max((x["price"] for x in dedup), default=0.0)
            ranked_crops.append({"crop": crop, "max_price": max_price, "top5": dedup})
        ranked_crops.sort(key=lambda x: x["max_price"], reverse=True)

        return {
            "crops": ranked_crops,
            "presets": presets,
            "round_label": round_label,
            "countdown": countdown,
            "source_name": source_name,
            "is_mock": is_mock,
            "error": live_error if not ranked_crops else "",
        }

    async def publish_veg_prices(
        self,
        bind: BindAccount,
        prices: list[str],
        *,
        user_id: str,
        group_id: str = "",
    ) -> tuple[bool, str]:
        ok_cd, wait = self.cooldowns.check("veg_publish", user_id, group_id, self.config.ugc_cooldown_seconds)
        if not ok_cd:
            return False, f"操作过于频繁，请 {wait} 秒后再试。"
        try:
            presets = await self.site_api.get_veg_preset()
        except Exception:
            presets = []
        if presets and len(presets) != len(prices):
            order_desc = "，".join(f"{i + 1}={c}" for i, c in enumerate(presets))
            return False, f"星光小站当前需填写 {len(presets)} 个菜价：{order_desc}"
        crops = presets if presets else [f"菜价{i + 1}" for i in range(len(prices))]
        for raw_p in prices:
            try:
                val = int(raw_p)
                if val < 0:
                    raise ValueError
            except ValueError:
                return False, f"无效菜价数值「{raw_p}」，请输入非负整数。"
        try:
            await self.site_api.publish_veg_price(bind, crops, prices)
        except Exception as exc:
            return False, f"发布失败：{redact_secrets(str(exc))}"
        self.cooldowns.touch("veg_publish", user_id, group_id)
        self.store.append_audit_log(
            action="publish",
            domain="vegPrices",
            actor_qq=user_id,
            group_id=group_id,
            detail=",".join(f"{c}={p}" for c, p in zip(crops, prices, strict=False)),
        )
        summary = "\n".join(f"菜价{i + 1}（{c}）= {p}" for i, (c, p) in enumerate(zip(crops, prices, strict=False)))
        return (
            True,
            f"使用星空码访问星球即可\n已发布今日菜价到星光小站：\n{summary}\n"
            f"（发布身份：{bind.game_name or bind.nickname} ｜ 星空码：{bind.star_code}）\n{TRADE_COMPLIANCE_TIP}",
        )

    # ---------- Glenn Shop & Featured Flowers ----------

    async def get_shop_groups(
        self, *, keyword: str = "", dedup: bool = True
    ) -> tuple[list[dict[str, Any]], str]:
        kw = (keyword or "").strip()
        items = await self.site_api.get_shop_items(search=kw)
        if kw and items:
            canonical = self.catalog.resolve_alias(kw)
            hits = [i for i in items if kw in str(i.get("itemName") or "") or canonical in str(i.get("itemName") or "")]
            if hits:
                items = hits
            else:
                filtered = fuzzy_filter(
                    items, kw, lambda i: str(i.get("itemName") or ""), alias_map=self.loader.get_alias_map()
                )
                if filtered:
                    items = filtered
        if not items:
            return [], (f"格连商店暂无「{kw}」相关商品。" if kw else "格连商店暂无已发布商品。")

        by_label: dict[str, list[dict[str, Any]]] = {}
        label_star: dict[str, str] = {}
        for item in items:
            name = str(item.get("itemName") or "").strip()
            star = str(item.get("starCode") or "").strip()
            valid_star = bool(_STAR_CODE_RE.match(star))
            if not name or (dedup and not kw and not valid_star):
                continue
            label = f"星空码 {star}" if valid_star else (f"UID {item['authorUid']}" if item.get("authorUid") else "未提供有效星空码")
            label_star.setdefault(label, star if valid_star else "")
            by_label.setdefault(label, []).append(
                {"name": name, "createdAt": str(item.get("createdAt") or ""), "img_name": name}
            )

        ranked: list[tuple[str, str, int, list[dict[str, Any]]]] = []
        for label, arr in by_label.items():
            arr.sort(key=lambda x: x["createdAt"])
            first_at = arr[0]["createdAt"] if arr else ""
            ranked.append((first_at, label, len(arr), arr))

        if dedup:
            ranked.sort(key=lambda t: (t[0], -t[2], t[1]))
            seen_names: set[str] = set()
            groups: list[dict[str, Any]] = []
            for _, label, _, arr in ranked:
                kept: list[dict[str, Any]] = []
                for it in arr:
                    if it["name"] in seen_names:
                        continue
                    seen_names.add(it["name"])
                    kept.append({"name": it["name"], "img_name": it["img_name"]})
                if kept:
                    groups.append(
                        {
                            "label": label,
                            "star_code": label_star.get(label, ""),
                            "count": f"{len(kept)}件",
                            "items": kept,
                        }
                    )
            return groups, ""

        ranked.sort(key=lambda t: (t[0], t[1]))
        groups = [
            {
                "label": label,
                "star_code": label_star.get(label, ""),
                "count": f"{len(arr)}件",
                "items": [{"name": it["name"], "img_name": it["img_name"]} for it in arr],
            }
            for _, label, _, arr in ranked
        ]
        return groups, ""

    async def get_shop_habitat_summary(self) -> str:
        items = await self.site_api.get_shop_habitat_items()
        now_bj = datetime.now(BJ_TZ)
        date_str = f"[{now_bj.month}月{now_bj.day}日]"
        order: list[str] = []
        codes: dict[str, list[str]] = {}
        for it in items:
            name = str(it.get("item_name") or it.get("itemName") or "").strip()
            if not name:
                continue
            code = str(it.get("star_code") or it.get("starCode") or "").strip()
            if name not in codes:
                codes[name] = []
                order.append(name)
            if code and code not in codes[name] and len(codes[name]) < 3:
                codes[name].append(code)
        lines = [f"{date_str}小栖息地商品汇总：", "直接使用星空码访问即可"]
        count = 0
        for name in order:
            cs = codes[name]
            if not cs:
                continue
            lines.append(f"{name}  {'  '.join(cs)}")
            count += 1
        if count == 0:
            return "小栖地商品当前暂无在售。"
        return "\n".join(lines)

    async def publish_shop_items(
        self, bind: BindAccount, names: list[str], *, user_id: str, group_id: str = ""
    ) -> dict[str, Any]:
        ok_cd, wait = self.cooldowns.check("shop_publish", user_id, group_id, self.config.ugc_cooldown_seconds)
        if not ok_cd:
            return {
                "ok": False,
                "blocked": True,
                "text": f"操作过于频繁，请 {wait} 秒后再试。",
                "title": "格连商店 · 发布结果（成功 0 件）",
                "subtitle": "",
                "rows": [],
                "success_count": 0,
                "fail_count": 0,
            }
        ok_list: list[str] = []
        fail_list: list[str] = []
        results: list[dict[str, Any]] = []
        for name in names:
            mod = moderate_text(name, risk_words=self.config.risk_words, whitelist_words=self.config.whitelist_words)
            if not mod.allowed:
                results.append({"name": name, "ok": False, "reason": mod.reason})
                fail_list.append(f"{name}（{mod.reason}）")
                continue
            try:
                await self.site_api.publish_shop(bind, name)
                ok_list.append(name)
                results.append({"name": name, "ok": True, "reason": ""})
            except Exception as exc:
                reason = redact_secrets(str(exc))
                results.append({"name": name, "ok": False, "reason": reason})
                fail_list.append(f"{name}（{reason}）")
        if ok_list:
            self.cooldowns.touch("shop_publish", user_id, group_id)
            self.store.append_audit_log(
                action="publish",
                domain="shop",
                actor_qq=user_id,
                group_id=group_id,
                detail=",".join(ok_list),
            )
        rows: list[dict[str, str]] = []
        for item in results:
            name = item["name"]
            img_name = self.loader.gameta_img(name)
            if not img_name and self.loader.resolve_img_path(name) is not None:
                img_name = name
            rows.append(
                {
                    "name": name,
                    "meta": "发布成功" if item["ok"] else f"发布失败：{item['reason']}",
                    "img_name": img_name or "",
                }
            )
        ok_count = len(ok_list)
        fail_count = len(fail_list)
        title = (
            f"格连商店 · 发布结果（成功 {ok_count} 件"
            f"{f' / 失败 {fail_count} 件' if fail_count else ''}）"
        )
        subtitle = f"成功 {ok_count} 件 · 失败 {fail_count} 件"
        lines = [
            "使用星空码访问星球即可",
            f"格连商店发布完成：成功 {len(ok_list)} 件{f'，失败 {len(fail_list)} 件' if fail_list else ''}",
        ]
        lines.extend(f"· {n}" for n in ok_list)
        if fail_list:
            lines.append("失败：")
            lines.extend(f"· {n}" for n in fail_list)
        lines.append(f"（发布身份：{bind.game_name or bind.nickname} ｜ 星空码：{bind.star_code}）")
        lines.append(TRADE_COMPLIANCE_TIP)
        return {
            "ok": True,
            "blocked": False,
            "text": "\n".join(lines),
            "title": title,
            "subtitle": subtitle,
            "rows": rows,
            "success_count": ok_count,
            "fail_count": fail_count,
            "ok_items": ok_list,
            "fail_items": fail_list,
        }

    async def get_featured_flower_seeds(self, keyword: str = "") -> str:
        items = await self.site_api.get_featured_flowers()
        kw = (keyword or "").strip()
        if kw:
            hits = [f for f in items if kw in str(f.get("flower") or "")]
            items = hits or fuzzy_filter(items, kw, lambda f: str(f.get("flower") or ""), alias_map=self.loader.get_alias_map())
        if not items:
            return f"暂无「{kw}」花卉种子数据。" if kw else "暂无特色花卉种子数据。"
        by_var: dict[str, list[str]] = {}
        for f in items:
            name = str(f.get("flower") or "花卉种子")
            star = str(f.get("starCode") or f.get("authorUid") or "-")
            by_var.setdefault(name, []).append(star)
        ordered = sorted(by_var.keys(), key=lambda v: (-len(by_var[v]), v))
        title = f"花卉种子 · {kw}" if kw else "特色花卉种子"
        lines = [f"【{title}】", "使用星空码访问星球即可"]
        for v in ordered:
            stars = by_var[v]
            body = "、".join(stars[:10])
            lines.append(f"▸ {v}（{len(stars)}个）：{body}")
        return "\n".join(lines)

    # ---------- Consignment / Wanted Trade ----------

    async def list_trades(
        self, kind: Literal["寄售", "求购"], *, keyword: str = ""
    ) -> tuple[list[dict[str, Any]], str]:
        trade_type: Literal["consignment", "wanted"] = "consignment" if kind == "寄售" else "wanted"
        kw = (keyword or "").strip()
        items: list[dict[str, Any]] = []
        site_failed = False
        try:
            items = await (
                self.site_api.get_consignment(search=kw)
                if kind == "寄售"
                else self.site_api.get_wanted(search=kw)
            )
        except Exception:
            site_failed = True
            async def _load_trades(adapter: Any, ctx: Any) -> Any:
                try:
                    if "search" in inspect.signature(adapter.get_trades).parameters:
                        return await adapter.get_trades(trade_type, ctx, search=kw)
                except (TypeError, ValueError):
                    pass
                return await adapter.get_trades(trade_type, ctx)

            res = await self.source_manager.query_first("trade", _load_trades)
            if res.ok and res.data:
                items = [
                    {
                        "itemName": x.item_name,
                        "count": x.quantity,
                        "price": x.price_ref,
                        "starCode": x.star_code,
                        "authorName": x.author_name,
                    }
                    for x in res.data
                ]
        if kw and items:
            canonical = self.catalog.resolve_alias(kw)
            hits = [i for i in items if kw in str(i.get("itemName") or "") or canonical in str(i.get("itemName") or "")]
            if hits:
                items = hits
            else:
                filtered = fuzzy_filter(
                    items, kw, lambda i: str(i.get("itemName") or ""), alias_map=self.loader.get_alias_map()
                )
                if filtered:
                    items = filtered
                elif site_failed:
                    items = []
        if not items:
            if site_failed:
                return [], f"当前{kind}上游接口暂不可用，请稍后再试。"
            return [], f"{kind}{f'「{kw}」' if kw else ''}暂无数据。"
        rows = []
        for i in items:
            cnt = i.get("count")
            meta_parts = [
                f"星空码 {i['starCode']}" if i.get("starCode") else "",
                str(i.get("authorName") or ""),
                f"参考价 {i['price']}" if i.get("price") else "",
            ]
            rows.append(
                {
                    "name": f"{i.get('itemName', '未知物品')}{f' ×{cnt}' if cnt else ''}",
                    "meta": " · ".join(p for p in meta_parts if p),
                    "img_name": str(i.get("itemName") or ""),
                }
            )
        return rows, ""

    async def publish_trade(
        self,
        bind: BindAccount,
        *,
        kind: Literal["寄售", "求购"],
        item_name: str,
        count: int = 1,
        price: str | None = None,
        user_id: str,
        group_id: str = "",
    ) -> str:
        ok_cd, wait = self.cooldowns.check("trade_publish", user_id, group_id, self.config.ugc_cooldown_seconds)
        if not ok_cd:
            return f"操作过于频繁，请 {wait} 秒后再试。"
        mod = moderate_text(
            f"{item_name} {price or ''}",
            risk_words=self.config.risk_words,
            whitelist_words=self.config.whitelist_words,
        )
        if not mod.allowed:
            return mod.reason
        if mod.review_required:
            # Save locally in pending_review instead of pushing risky content upstream
            trade = TradeItem(
                id=f"tr_{int(datetime.now().timestamp())}",
                type="consignment" if kind == "寄售" else "wanted",
                item_name=item_name,
                quantity=max(1, count),
                price_ref=str(price or ""),
                star_code=bind.star_code,
                author_qq=user_id,
                author_name=bind.game_name or bind.nickname,
                status="pending_review",
            )
            local = self.source_manager.get_adapter("local")
            if local:
                await local.create_trade(trade, None)  # type: ignore[arg-type]
            return f"{kind}已进入待审队列（{mod.reason}）。"

        try:
            if kind == "寄售":
                await self.site_api.publish_consignment(bind, item_name, count, price)
            else:
                await self.site_api.publish_wanted(bind, item_name, count)
        except Exception as exc:
            return f"发布失败：{redact_secrets(str(exc))}"
        self.cooldowns.touch("trade_publish", user_id, group_id)
        self.store.append_audit_log(
            action="publish",
            domain="trade",
            actor_qq=user_id,
            group_id=group_id,
            detail=f"{kind}:{item_name}x{count}",
        )
        price_str = f" 参考价 {price}" if price else ""
        return (
            f"使用星空码访问星球即可\n{kind}已发布到星光小站：{item_name} ×{count}{price_str}\n"
            f"（发布身份：{bind.game_name or bind.nickname} ｜ 星空码：{bind.star_code}）\n{TRADE_COMPLIANCE_TIP}"
        )

    # ---------- Team-up ----------

    async def list_teams(
        self,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = True,
    ) -> list[dict[str, Any]]:
        items = await self.site_api.get_team_posts()
        if record_snapshot:
            self._set_snapshot(self._team_snapshots, scope_key, items)
        return items

    async def join_team(
        self,
        index_no: int,
        bind: BindAccount,
        *,
        scope_key: str = "__default__",
    ) -> str:
        snap = self._get_snapshot(self._team_snapshots, scope_key)
        if not snap:
            return (
                "当前会话暂无可用的组队编号快照（可能尚未查询或已过期），"
                "请先重新发送「p组队」获取最新编号后再加入。"
            )
        if index_no < 1 or index_no > len(snap):
            return f"未找到编号 #{index_no}，请先发送「p组队」查看列表。"
        post = snap[index_no - 1]
        try:
            await self.site_api.join_team(post["id"], bind)
            return f"已加入 #{index_no}「{post.get('title', '')}」。"
        except Exception as exc:
            return f"加入失败：{redact_secrets(str(exc))}"

    async def publish_team(
        self,
        bind: BindAccount,
        *,
        game: str,
        title: str,
        max_players: int,
        time_str: str,
        user_id: str,
        group_id: str = "",
    ) -> str:
        if game not in TEAM_GAMES:
            return f"联机类型需为：{' / '.join(TEAM_GAMES)}"
        start_dt = parse_team_start_time(time_str)
        if not start_dt:
            return "时间格式：月/日 时:分，例 12/05 20:00"
        if start_dt < datetime.now(BJ_TZ) - timedelta(minutes=1):
            return "开始时间不能早于现在。"
        mod = moderate_text(title, risk_words=self.config.risk_words, whitelist_words=self.config.whitelist_words)
        if not mod.allowed:
            return mod.reason
        ok_cd, wait = self.cooldowns.check("team_publish", user_id, group_id, self.config.ugc_cooldown_seconds)
        if not ok_cd:
            return f"操作过于频繁，请 {wait} 秒后再试。"
        try:
            await self.site_api.publish_team(
                bind,
                title=title,
                game=game,
                max_players=max_players,
                start_at=start_dt.astimezone(timezone.utc).isoformat(),
            )
        except Exception as exc:
            return f"发布失败：{redact_secrets(str(exc))}"
        self.cooldowns.touch("team_publish", user_id, group_id)
        return (
            f"联机组队已发布：{title}｜{game}｜{max_players}人｜{format_bj_short(start_dt.isoformat())}\n"
            f"（发布身份：{bind.game_name or bind.nickname} ｜ UID {bind.uid} ｜ 星空码 {bind.star_code}）"
        )

    # ---------- Invites ----------

    async def list_invites(self, sample_per_activity: int = 5) -> str:
        data = await self.site_api.get_invites()
        items = data.get("items") or []
        if not items:
            return "暂无邀请码。"
        label_map = {
            a["key"]: a.get("label") or a.get("name") or a["key"]
            for a in (data.get("activities") or [])
            if isinstance(a, dict) and a.get("key")
        }
        grouped: dict[str, list[dict[str, Any]]] = {}
        for item in items:
            grouped.setdefault(str(item.get("activity") or "star_gift"), []).append(item)

        act_titles = "、".join(
            str(a.get("label") or a.get("key"))
            for a in (data.get("activities") or [])
            if isinstance(a, dict)
        )
        lines = [f"【邀请码互助{f'（{act_titles}）' if act_titles else ''}】"]
        for act, arr in grouped.items():
            label = label_map.get(act, act)
            pinned = [x for x in arr if x.get("pinned")]
            others = [x for x in arr if not x.get("pinned")]
            random.shuffle(others)
            picks = pinned + others[: max(0, sample_per_activity - len(pinned))]
            lines.append(f"\n▸ {label}（展示 {len(picks)} 个）")
            for p in picks:
                pin_tag = "（置顶）" if p.get("pinned") else ""
                url_part = f"  {p['url']}" if p.get("url") else ""
                lines.append(f"  · {p['code']}{pin_tag}{url_part}")
        return "\n".join(lines)

    async def share_invite(
        self, raw_arg: str, *, bind: BindAccount | None, user_id: str, group_id: str = ""
    ) -> str:
        s = (raw_arg or "").strip()
        if not s:
            return "用法：p邀请码 <邀请码或官方链接>"
        code = s
        url = s
        mc = _SHARE_CODE_URL_RE.search(s)
        if mc:
            code = mc.group(1)
            url = s
        elif not re.match(r"^https?:", s, re.I):
            url = f"https://planet.mihoyo.com/?shareCode={s}"

        ok_code, normalized, err = validate_share_code(code)
        if not ok_code:
            return err
        if not is_official_planet_url(url):
            return "邀请码链接域名不在米哈游官方白名单内，已拦截。"

        ok_cd, wait = self.cooldowns.check("invite_share", user_id, group_id, self.config.ugc_cooldown_seconds)
        if not ok_cd:
            return f"操作过于频繁，请 {wait} 秒后再试。"
        try:
            await self.site_api.publish_invite(normalized, activity="star_gift", url=url, bind=bind)
        except Exception as exc:
            return f"分享失败：{redact_secrets(str(exc))}"
        self.cooldowns.touch("invite_share", user_id, group_id)
        return f"邀请码已分享到星光小站：{normalized}\n{url}"

    # ---------- Giant Ranking ----------

    async def query_ranking(self, species: str | None = None) -> SourceResult[list[RankingEntry]]:
        canonical = self.catalog.resolve_alias(species) if species else None
        return await self.source_manager.query_first(
            "ranking", lambda a, ctx: a.get_rankings(canonical, ctx)
        )

    async def submit_ranking(
        self,
        bind: BindAccount,
        *,
        species: str,
        size_cm: float,
        catch_count: int,
        image_url: str,
        user_id: str,
        group_id: str = "",
    ) -> str:
        if size_cm <= 0:
            return "请输入有效的尺寸数值（单位：厘米），例：p排行 提交 草鱼 72.0 3"
        if catch_count < 1:
            return "捕获次数需为大于等于 1 的整数（例：p排行 提交 草鱼 65.5 3）"
        cre = next(
            (
                c
                for c in self.loader.get_creatures_full()
                if c.get("name") == species or species in str(c.get("name") or "")
            ),
            None,
        )
        cat_map = {"水生生物": "鱼类", "海岸生物": "海岸生物", "陆地生物": "昆虫"}
        category = cat_map.get(str(cre.get("subcategory") or ""), "鱼类") if cre else "鱼类"
        try:
            await self.site_api.submit_ranking(
                bind,
                species=species,
                size_cm=size_cm,
                catch_count=catch_count,
                image_url=image_url,
                category=category,
            )
        except Exception as exc:
            return f"提交失败：{redact_secrets(str(exc))}"
        self.store.append_audit_log(
            action="submit",
            domain="ranking",
            actor_qq=user_id,
            group_id=group_id,
            detail=f"{species}:{size_cm}cm x{catch_count}",
        )
        return f"已提交巨物排行：{species} {size_cm}cm（捕获 {catch_count} 次，已附截图），站点审核后上榜。"

    # ---------- Activities & Workshop ----------

    async def list_activities(
        self,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = True,
    ) -> list[dict[str, Any]]:
        acts = [a for a in await self.site_api.get_activities() if not is_activity_ended(a)]
        if record_snapshot:
            self._set_snapshot(self._activity_snapshots, scope_key, acts)
        return acts

    async def search_activities(
        self,
        query: str,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = False,
    ) -> list[dict[str, Any]]:
        acts = await self.list_activities(scope_key=scope_key, record_snapshot=record_snapshot)
        return fuzzy_filter(acts, query, lambda a: str(a.get("title") or ""), alias_map=self.loader.get_alias_map())

    async def get_activity_by_no(
        self,
        no: int,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = True,
    ) -> dict[str, Any] | None:
        snap = self._get_snapshot(self._activity_snapshots, scope_key)
        if not snap:
            try:
                snap = await self.list_activities(scope_key=scope_key, record_snapshot=record_snapshot)
            except Exception:
                return None
        if no < 1 or no > len(snap):
            return None
        return snap[no - 1]

    async def list_planet_shares(self, keyword: str = "") -> list[dict[str, Any]]:
        items = await self.site_api.get_planet_shares()
        kw = (keyword or "").strip()
        if not kw:
            return items
        kw_lower = kw.lower()
        return [
            p
            for p in items
            if kw_lower
            in " ".join(
                str(p.get(k) or "")
                for k in ("title", "desc", "description", "author", "authorName", "uploaderName")
            ).lower()
        ]

    # ---------- AI QA ----------

    @staticmethod
    def qa_credential_block_message() -> str:
        return (
            "检测到问题中包含疑似 Cookie 或认证凭据，出于安全考虑已拦截且未发送至外部问答接口；"
            "请勿在问答或群聊中提交个人 Cookie/令牌，如已误发请尽快撤回并重置。"
        )

    async def ask_ai_qa(
        self,
        question: str,
        *,
        extra_texts: Sequence[str] = (),
    ) -> str:
        q = (question or "").strip()
        if not q:
            return "用法：p智能问答 <你的问题>"
        if contains_sensitive_credential_in_views(q, *extra_texts):
            return self.qa_credential_block_message()
        try:
            ans = await self.site_api.ai_qa(q)
            if ans and ans.strip():
                return f"【星光小站 · 星谷互助问答】\n{ans.strip()}"
        except Exception:
            pass
        # Graceful fallback to local knowledge-base QA when site AI QA is unavailable
        _, local_ans = self.catalog.answer_local_qa(q)
        return local_ans

    # ---------- Public Miyoushe BBS News (No Cookie required) ----------

    async def query_public_news(
        self,
        *,
        kind: Literal["all", "official", "hot", "guide"] = "all",
        limit: int = 3,
    ) -> SourceResult[list[NewsItem]]:
        res = await self.source_manager.query_first(
            "news",
            lambda adapter, ctx: adapter.get_news(ctx, NewsQueryOptions(kind=kind, limit=limit)),
        )
        if not res.ok or not res.data:
            return res
        deduped: list[NewsItem] = []
        seen: set[str] = set()
        for item in res.data:
            key = item.id or item.url or item.title
            if key in seen:
                continue
            seen.add(key)
            deduped.append(item)
            if len(deduped) >= limit:
                break
        res.data = deduped
        return res
