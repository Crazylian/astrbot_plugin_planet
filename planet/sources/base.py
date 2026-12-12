"""Abstract protocols for pluggable data source adapters."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from ..models.types import (
    NewsItem,
    RankingEntry,
    RedeemCode,
    ReservedAccountNote,
    ReservedGachaSummary,
    ShopReport,
    SourceConfig,
    TeamPost,
    TradeItem,
    VegPriceRound,
)


@dataclass
class SourceQueryContext:
    config: SourceConfig


@dataclass
class NewsQueryOptions:
    kind: Literal["all", "official", "hot", "guide"] = "all"
    limit: int = 10


class IMiyousheClient:
    """Protocol/base for injectable Miyoushe clients (public BBS + reserved stubs)."""

    async def fetch_news(self, limit: int = 10, options: NewsQueryOptions | None = None) -> list[NewsItem]:
        raise NotImplementedError

    async def fetch_codes(self) -> list[RedeemCode]:
        return []

    async def fetch_gacha_records(self, uid: str) -> ReservedGachaSummary | None:
        raise NotImplementedError

    async def fetch_account_note(self, uid: str) -> ReservedAccountNote | None:
        raise NotImplementedError


class SourceAdapter:
    """Base interface for all data sources managed by DataSourceManager."""

    id: str = ""
    writable: bool = False

    async def get_recipes(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        return None

    async def get_items(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        return None

    async def get_neighbors(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        return None

    async def get_islands(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        return None

    async def get_crossbreed(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        return None

    async def get_guides(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        return None

    async def get_codes(self, ctx: SourceQueryContext) -> list[RedeemCode] | None:
        return None

    async def get_veg_prices(self, ctx: SourceQueryContext) -> VegPriceRound | None:
        return None

    async def get_team_posts(self, ctx: SourceQueryContext) -> list[TeamPost] | None:
        return None

    async def create_team_post(self, post: TeamPost, ctx: SourceQueryContext) -> TeamPost | None:
        return None

    async def close_team_post(
        self, post_id: str, actor_qq: str, is_admin: bool, ctx: SourceQueryContext
    ) -> tuple[bool, str]:
        return False, "当前数据源不支持关闭组队"

    async def get_invites(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        return None

    async def create_invite(self, invite: dict[str, Any], ctx: SourceQueryContext) -> dict[str, Any] | None:
        return None

    async def get_trades(
        self, trade_type: Literal["consignment", "wanted", "all"], ctx: SourceQueryContext
    ) -> list[TradeItem] | None:
        return None

    async def create_trade(self, trade: TradeItem, ctx: SourceQueryContext) -> TradeItem | None:
        return None

    async def get_rankings(
        self, species: str | None, ctx: SourceQueryContext
    ) -> list[RankingEntry] | None:
        return None

    async def submit_ranking(self, entry: RankingEntry, ctx: SourceQueryContext) -> RankingEntry | None:
        return None

    async def get_shop_reports(self, ctx: SourceQueryContext) -> list[ShopReport] | None:
        return None

    async def create_shop_report(self, report: ShopReport, ctx: SourceQueryContext) -> ShopReport | None:
        return None

    async def get_planet_shares(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        return None

    async def create_planet_share(self, share: dict[str, Any], ctx: SourceQueryContext) -> dict[str, Any] | None:
        return None

    async def get_news(
        self, ctx: SourceQueryContext, options: NewsQueryOptions | None = None
    ) -> list[NewsItem] | None:
        return None

    async def get_gacha_summary(self, uid: str, ctx: SourceQueryContext) -> ReservedGachaSummary | None:
        return None

    async def get_account_note(self, uid: str, ctx: SourceQueryContext) -> ReservedAccountNote | None:
        return None
