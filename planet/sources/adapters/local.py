"""Local bundled static data + local UGC fallback adapter."""

from __future__ import annotations

from typing import Any, Literal

from ...data.loader import PlanetDataLoader
from ...models.types import (
    RankingEntry,
    RedeemCode,
    ShopReport,
    TeamPost,
    TradeItem,
    VegPriceRound,
)
from ...storage import JsonStore
from ..base import SourceAdapter, SourceQueryContext
from .xbgd import _veg_round_from_dict


class LocalAdapter(SourceAdapter):
    """Serves bundled static knowledge base and acts as writable local UGC fallback."""

    id = "local"
    writable = True

    def __init__(self, loader: PlanetDataLoader, store: JsonStore) -> None:
        self.loader = loader
        self.store = store

    async def get_recipes(self, ctx: SourceQueryContext) -> list[dict[str, Any]]:
        return self.loader.get_static_recipes()

    async def get_items(self, ctx: SourceQueryContext) -> list[dict[str, Any]]:
        return self.loader.get_static_items()

    async def get_neighbors(self, ctx: SourceQueryContext) -> list[dict[str, Any]]:
        return self.loader.get_static_neighbors()

    async def get_islands(self, ctx: SourceQueryContext) -> list[dict[str, Any]]:
        return self.loader.get_static_islands()

    async def get_crossbreed(self, ctx: SourceQueryContext) -> list[dict[str, Any]]:
        return self.loader.get_static_crossbreed()

    async def get_guides(self, ctx: SourceQueryContext) -> list[dict[str, Any]]:
        return self.loader.get_static_guides()

    async def get_codes(self, ctx: SourceQueryContext) -> list[RedeemCode]:
        raw = self.loader.get_static_codes()
        out: list[RedeemCode] = []
        for item in raw:
            if not isinstance(item, dict) or not item.get("code"):
                continue
            out.append(
                RedeemCode(
                    id=str(item.get("id") or f"code-{str(item['code']).lower()}"),
                    name=str(item.get("name") or item["code"]),
                    code=str(item["code"]).strip(),
                    origin=str(item.get("origin") or "官方"),
                    valid_until=str(item.get("validUntil") or ""),
                    reward=str(item.get("reward") or "未知奖励"),
                    status=item.get("status") if item.get("status") in ("active", "expired", "pending") else "active",
                    server=str(item.get("server") or ""),
                    note=str(item.get("note") or ""),
                    source=str(item.get("source") or "本地静态库"),
                    verified=str(item.get("verified") or "community"),
                    updated_at=str(item.get("updatedAt") or ""),
                    aliases=list(item.get("aliases") or []),
                )
            )
        return out

    async def get_veg_prices(self, ctx: SourceQueryContext) -> VegPriceRound | None:
        raw = self.store.read_json("ugc/vegPrices.json", None)
        if not isinstance(raw, dict):
            return None
        return _veg_round_from_dict(raw)

    async def get_team_posts(self, ctx: SourceQueryContext) -> list[TeamPost] | None:
        rows = self.store.read_json("ugc/team.json", [])
        if not isinstance(rows, list) or not rows:
            return None
        return [TeamPost(**r) for r in rows if isinstance(r, dict)]

    async def create_team_post(self, post: TeamPost, ctx: SourceQueryContext) -> TeamPost:
        rows = self.store.read_json("ugc/team.json", [])
        if not isinstance(rows, list):
            rows = []
        rows.insert(0, post.__dict__)
        self.store.write_json("ugc/team.json", rows)
        return post

    async def close_team_post(
        self, post_id: str, actor_qq: str, is_admin: bool, ctx: SourceQueryContext
    ) -> tuple[bool, str]:
        rows = self.store.read_json("ugc/team.json", [])
        if not isinstance(rows, list):
            return False, f"未找到编号为 {post_id} 的组队/交友记录"
        for row in rows:
            if isinstance(row, dict) and row.get("id") == post_id:
                if not is_admin and str(row.get("author_qq")) != str(actor_qq):
                    return False, "仅发布者本人或管理员可关闭该条记录"
                row["status"] = "closed"
                self.store.write_json("ugc/team.json", rows)
                return True, ""
        return False, f"未找到编号为 {post_id} 的组队/交友记录"

    async def get_invites(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        rows = self.store.read_json("ugc/invites.json", [])
        return rows if isinstance(rows, list) and rows else None

    async def create_invite(self, invite: dict[str, Any], ctx: SourceQueryContext) -> dict[str, Any]:
        rows = self.store.read_json("ugc/invites.json", [])
        if not isinstance(rows, list):
            rows = []
        code = str(invite.get("code") or "").upper()
        deduped = [r for r in rows if not (isinstance(r, dict) and str(r.get("code") or "").upper() == code)]
        deduped.insert(0, invite)
        self.store.write_json("ugc/invites.json", deduped)
        return invite

    async def get_trades(
        self, trade_type: Literal["consignment", "wanted", "all"], ctx: SourceQueryContext
    ) -> list[TradeItem] | None:
        rows = self.store.read_json("ugc/trade.json", [])
        if not isinstance(rows, list):
            return None
        items = [TradeItem(**r) for r in rows if isinstance(r, dict)]
        if trade_type != "all":
            items = [i for i in items if i.type == trade_type]
        return items or None

    async def create_trade(self, trade: TradeItem, ctx: SourceQueryContext) -> TradeItem:
        rows = self.store.read_json("ugc/trade.json", [])
        if not isinstance(rows, list):
            rows = []
        rows.insert(0, trade.__dict__)
        self.store.write_json("ugc/trade.json", rows)
        return trade

    async def get_rankings(
        self, species: str | None, ctx: SourceQueryContext
    ) -> list[RankingEntry] | None:
        rows = self.store.read_json("ugc/ranking.json", [])
        if not isinstance(rows, list) or not rows:
            return None
        entries = [RankingEntry(**r) for r in rows if isinstance(r, dict)]
        if not species:
            return entries
        q = species.strip().lower()
        return [e for e in entries if q in e.species.lower()]

    async def submit_ranking(self, entry: RankingEntry, ctx: SourceQueryContext) -> RankingEntry:
        rows = self.store.read_json("ugc/ranking.json", [])
        if not isinstance(rows, list):
            rows = []
        for idx, row in enumerate(rows):
            if (
                isinstance(row, dict)
                and row.get("player_qq") == entry.player_qq
                and row.get("species") == entry.species
                and row.get("status") == entry.status
            ):
                if entry.size_cm > float(row.get("size_cm") or 0):
                    rows[idx] = entry.__dict__
                    self.store.write_json("ugc/ranking.json", rows)
                    return entry
                return RankingEntry(**row)
        rows.append(entry.__dict__)
        self.store.write_json("ugc/ranking.json", rows)
        return entry

    async def get_shop_reports(self, ctx: SourceQueryContext) -> list[ShopReport] | None:
        rows = self.store.read_json("ugc/shop.json", [])
        if not isinstance(rows, list) or not rows:
            return None
        return [ShopReport(**r) for r in rows if isinstance(r, dict)]

    async def create_shop_report(self, report: ShopReport, ctx: SourceQueryContext) -> ShopReport:
        rows = self.store.read_json("ugc/shop.json", [])
        if not isinstance(rows, list):
            rows = []
        rows.insert(0, report.__dict__)
        self.store.write_json("ugc/shop.json", rows)
        return report

    async def get_planet_shares(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        rows = self.store.read_json("ugc/planetShare.json", [])
        return rows if isinstance(rows, list) and rows else None

    async def create_planet_share(self, share: dict[str, Any], ctx: SourceQueryContext) -> dict[str, Any]:
        rows = self.store.read_json("ugc/planetShare.json", [])
        if not isinstance(rows, list):
            rows = []
        rows.insert(0, share)
        self.store.write_json("ugc/planetShare.json", rows)
        return share
