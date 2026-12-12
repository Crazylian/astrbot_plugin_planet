"""Offline fallback Mock adapter with explicit is_mock=True markers."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Any, Literal

from ...models.types import (
    NewsItem,
    RankingEntry,
    RedeemCode,
    ReservedAccountNote,
    ReservedGachaSummary,
    ShopReport,
    TeamPost,
    TradeItem,
    VegPriceItem,
    VegPriceRound,
)
from ..base import NewsQueryOptions, SourceAdapter, SourceQueryContext
from .xbgd import compute_veg_countdown


class MockAdapter(SourceAdapter):
    """Low-priority offline fallback source returning explicitly marked Mock records."""

    id = "mock"
    writable = False

    def __init__(self, *, refresh_hours: tuple[int, ...] = (12, 20)) -> None:
        self.refresh_hours = refresh_hours

    async def get_veg_prices(self, ctx: SourceQueryContext) -> VegPriceRound:
        now_iso = datetime.now(timezone.utc).isoformat()
        round_label, next_refresh, countdown = compute_veg_countdown(refresh_hours=self.refresh_hours)
        return VegPriceRound(
            round_label=round_label,
            next_refresh_at=next_refresh,
            countdown_text=countdown,
            presets=["番茄", "小麦", "卷心菜", "茄子", "辣椒", "南瓜"],
            items=[
                VegPriceItem(crop="番茄", price=186, prev_price=112, change_pct=66.1, trend="up", reporter="模拟行情员", updated_at=now_iso, history=[98, 112, 145, 186]),
                VegPriceItem(crop="小麦", price=94, prev_price=70, change_pct=34.3, trend="up", reporter="模拟行情员", updated_at=now_iso, history=[64, 70, 82, 94]),
                VegPriceItem(crop="辣椒", price=142, prev_price=125, change_pct=13.6, trend="up", reporter="模拟行情员", updated_at=now_iso, history=[120, 125, 130, 142]),
                VegPriceItem(crop="卷心菜", price=88, prev_price=95, change_pct=-7.4, trend="down", reporter="模拟行情员", updated_at=now_iso, history=[108, 95, 91, 88]),
                VegPriceItem(crop="茄子", price=76, prev_price=102, change_pct=-25.5, trend="down", reporter="模拟行情员", updated_at=now_iso, history=[115, 102, 85, 76]),
            ],
        )

    async def get_team_posts(self, ctx: SourceQueryContext) -> list[TeamPost]:
        return [
            TeamPost(
                id="mock_team_1",
                type="team",
                title="星空街市 12 人垂钓 & 菜价互助房",
                content="晚间 20:00 一起蹲高价番茄，欢迎刚入坑萌新来摸鱼",
                planet_code="XBGD8821",
                time_slot="20:00 - 23:00",
                author_qq="100001",
                author_name="云谷旅人（Mock）",
                status="open",
                source="Mock模拟源",
                is_mock=True,
            )
        ]

    async def get_invites(self, ctx: SourceQueryContext) -> list[dict[str, Any]]:
        return [
            {
                "id": "mock_inv_1",
                "code": "D96CUB8N",
                "activity": "star_gift",
                "url": "https://planet.mihoyo.com/?shareCode=D96CUB8N",
                "authorName": "测试星主（Mock）",
                "pinned": True,
                "isMock": True,
            }
        ]

    async def get_trades(
        self, trade_type: Literal["consignment", "wanted", "all"], ctx: SourceQueryContext
    ) -> list[TradeItem]:
        all_items = [
            TradeItem(
                id="mock_tr_1",
                type="consignment",
                item_name="竹笋",
                quantity=20,
                price_ref="交换银杏木或碎星币",
                note="晚间在线可发房间码交易",
                author_qq="100001",
                author_name="竹林小站（Mock）",
                status="open",
                source="Mock模拟源",
                is_mock=True,
            ),
            TradeItem(
                id="mock_tr_2",
                type="wanted",
                item_name="树胶",
                quantity=15,
                price_ref="可换紫色鱼类或蔬菜",
                note="友邻升级急需，游戏内互换",
                author_qq="100003",
                author_name="筑梦工匠（Mock）",
                status="open",
                source="Mock模拟源",
                is_mock=True,
            ),
        ]
        return all_items if trade_type == "all" else [x for x in all_items if x.type == trade_type]

    async def get_rankings(self, species: str | None, ctx: SourceQueryContext) -> list[RankingEntry]:
        all_entries = [
            RankingEntry(id="mock_rk_1", species="樱鳟", category="鱼类", size_cm=72.0, player_name="三测钓王（Mock）", player_qq="100001", source="Mock模拟源", is_mock=True),
            RankingEntry(id="mock_rk_2", species="草鱼", category="鱼类", size_cm=77.4, player_name="河流守望者（Mock）", player_qq="100002", source="Mock模拟源", is_mock=True),
            RankingEntry(id="mock_rk_3", species="眼斑龙虾", category="海岸生物", size_cm=48.5, player_name="赶海达人（Mock）", player_qq="100003", source="Mock模拟源", is_mock=True),
        ]
        if not species:
            return all_entries
        q = species.strip().lower()
        return [r for r in all_entries if q in r.species.lower()]

    async def get_shop_reports(self, ctx: SourceQueryContext) -> list[ShopReport]:
        return [
            ShopReport(
                id="mock_shop_1",
                shop_type="glenn",
                items=["星光露营灯", "原木餐桌", "碎花围裙"],
                note="今日格连商店部分上新参考（Mock）",
                author_name="小铺观察员（Mock）",
                source="Mock模拟源",
                is_mock=True,
            )
        ]

    async def get_planet_shares(self, ctx: SourceQueryContext) -> list[dict[str, Any]]:
        return [
            {
                "id": "mock_pl_1",
                "code": "76723",
                "title": "谷地工坊-迷宫76723",
                "description": "花园迷宫与露营区一体化设计（Mock）",
                "authorName": "迷宫设计师（Mock）",
                "workshopUrl": "https://petitmaker.com.cn/?id=76723",
                "source": "Mock模拟源",
                "isMock": True,
            }
        ]

    async def get_news(
        self, ctx: SourceQueryContext, options: NewsQueryOptions | None = None
    ) -> list[NewsItem]:
        return [
            NewsItem(
                id="mock_news_1",
                title="《星布谷地》开荒前瞻与兑换码提示（Mock）",
                summary="本地 Mock 兜底资讯：外部站点暂时不可达时显示，可使用 p开荒 查看 7 天指引。",
                url="https://planet.mihoyo.com/",
                kind="official",
                origin="Mock模拟源",
                published_at="2026-11-30T09:00:00+08:00",
                is_mock=True,
            )
        ]

    async def get_codes(self, ctx: SourceQueryContext) -> list[RedeemCode]:
        return []

    async def get_gacha_summary(self, uid: str, ctx: SourceQueryContext) -> ReservedGachaSummary:
        return ReservedGachaSummary(uid=uid, available=False, reserved=True, is_mock=True, note="抽卡记录导出接口暂未开放（Mock）。")

    async def get_account_note(self, uid: str, ctx: SourceQueryContext) -> ReservedAccountNote:
        return ReservedAccountNote(uid=uid, available=False, reserved=True, is_mock=True, note="官方账号体力接口暂未开放（Mock）。")
