"""Strongly typed domain models aligned with Petitopia/Planet-Plugin."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Generic, Literal, TypeVar

T = TypeVar("T")

SourceDomain = Literal[
    "recipes",
    "items",
    "neighbors",
    "islands",
    "crossbreed",
    "guides",
    "codes",
    "shop",
    "vegPrices",
    "team",
    "invites",
    "trade",
    "ranking",
    "planetShare",
    "news",
    "gacha",
    "account",
]


def utc_now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class SourceConfig:
    id: str
    name: str
    enabled: bool = True
    priority: int = 50
    base_url: str = ""
    token: str = ""
    timeout_ms: int = 8000
    cache_ttl_sec: int = 300
    reserved: bool = False
    is_mock: bool = False
    domains: list[str] = field(default_factory=list)
    description: str = ""


@dataclass
class SourceMeta:
    source_id: str
    source_name: str
    priority: int = 0
    is_mock: bool = False
    from_cache: bool = False
    reserved: bool = False
    fetched_at: str = field(default_factory=utc_now_iso)
    note: str = ""


@dataclass
class SourceResult(Generic[T]):
    ok: bool
    meta: SourceMeta
    data: T | None = None
    error: str = ""


@dataclass
class BindAccount:
    game_name: str
    uid: str
    star_code: str = ""
    nickname: str = ""
    region: str = ""
    region_name: str = ""
    level: int = 0
    bound_at: str = field(default_factory=utc_now_iso)
    updated_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "gameName": self.game_name,
            "uid": self.uid,
            "starCode": self.star_code,
            "nickname": self.nickname,
            "region": self.region,
            "regionName": self.region_name,
            "level": self.level,
            "boundAt": self.bound_at,
            "updatedAt": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> BindAccount:
        return cls(
            game_name=str(raw.get("gameName") or raw.get("game_name") or raw.get("nickname") or ""),
            uid=str(raw.get("uid") or "").strip(),
            star_code=str(raw.get("starCode") or raw.get("star_code") or "").strip().upper(),
            nickname=str(raw.get("nickname") or ""),
            region=str(raw.get("region") or ""),
            region_name=str(raw.get("regionName") or raw.get("region_name") or ""),
            level=int(raw.get("level") or 0),
            bound_at=str(raw.get("boundAt") or raw.get("bound_at") or utc_now_iso()),
            updated_at=str(raw.get("updatedAt") or raw.get("updated_at") or utc_now_iso()),
        )


@dataclass
class MysBindData:
    cookie: str = ""
    mys_uid: str = ""
    region: str = ""
    level: int | None = None
    device_id: str = ""
    updated_at: str = field(default_factory=utc_now_iso)

    def to_dict(self) -> dict[str, Any]:
        return {
            "cookie": self.cookie,
            "mysUid": self.mys_uid,
            "region": self.region,
            "level": self.level,
            "deviceId": self.device_id,
            "updatedAt": self.updated_at,
        }

    @classmethod
    def from_dict(cls, raw: dict[str, Any]) -> MysBindData:
        lvl = raw.get("level")
        return cls(
            cookie=str(raw.get("cookie") or ""),
            mys_uid=str(raw.get("mysUid") or raw.get("mys_uid") or ""),
            region=str(raw.get("region") or ""),
            level=int(lvl) if lvl is not None and str(lvl).strip() != "" else None,
            device_id=str(raw.get("deviceId") or raw.get("device_id") or ""),
            updated_at=str(raw.get("updatedAt") or raw.get("updated_at") or utc_now_iso()),
        )


@dataclass
class VegPriceItem:
    crop: str
    price: float
    prev_price: float = 0.0
    change_pct: float = 0.0
    trend: Literal["up", "down", "flat"] = "flat"
    reporter: str = "社区玩家"
    star_code: str = ""
    updated_at: str = field(default_factory=utc_now_iso)
    history: list[float] = field(default_factory=list)


@dataclass
class VegPriceRound:
    round_label: str
    next_refresh_at: str
    countdown_text: str
    items: list[VegPriceItem] = field(default_factory=list)
    presets: list[str] = field(default_factory=list)


@dataclass
class TeamPost:
    id: str
    title: str
    content: str = ""
    type: Literal["team", "friend"] = "team"
    game: str = ""
    planet_code: str = ""
    time_slot: str = ""
    author_qq: str = ""
    author_uid: str = ""
    author_name: str = "星谷旅人"
    max_players: int = 4
    member_count: int = 1
    members: list[dict[str, Any]] = field(default_factory=list)
    start_at: str = ""
    status: Literal["open", "closed", "pending_review"] = "open"
    created_at: str = field(default_factory=utc_now_iso)
    source: str = ""
    is_mock: bool = False


@dataclass
class TradeItem:
    id: str
    type: Literal["consignment", "wanted"]
    item_name: str
    quantity: int = 1
    price_ref: str = ""
    note: str = ""
    star_code: str = ""
    item_id: str = ""
    author_qq: str = ""
    author_name: str = "星谷玩家"
    status: Literal["open", "closed", "pending_review"] = "open"
    created_at: str = field(default_factory=utc_now_iso)
    source: str = ""
    is_mock: bool = False


@dataclass
class RankingEntry:
    id: str
    species: str
    category: str
    size_cm: float
    player_name: str
    player_qq: str = ""
    catch_count: int = 1
    image_url: str = ""
    status: Literal["approved", "pending_review"] = "approved"
    updated_at: str = field(default_factory=utc_now_iso)
    source: str = ""
    is_mock: bool = False


@dataclass
class ShopReport:
    id: str
    shop_type: Literal["glenn", "tv"] = "glenn"
    items: list[str] = field(default_factory=list)
    note: str = ""
    author_qq: str = ""
    author_name: str = "星谷玩家"
    status: Literal["approved", "pending_review"] = "approved"
    reported_at: str = field(default_factory=utc_now_iso)
    source: str = ""
    is_mock: bool = False


@dataclass
class NewsItem:
    id: str
    title: str
    summary: str
    url: str
    kind: Literal["official", "guide", "hot"] = "official"
    origin: str = "米游社星布谷地版区"
    published_at: str = ""
    cover: str = ""
    author: str = ""
    label: str = ""
    is_top: bool = False
    view_count: int | None = None
    like_count: int | None = None
    reply_count: int | None = None
    extracted_codes: list[str] = field(default_factory=list)
    is_mock: bool = False


@dataclass
class RedeemCode:
    id: str
    name: str
    code: str
    origin: str = "官方"
    valid_until: str = ""
    reward: str = "未知奖励"
    status: Literal["active", "expired", "pending"] = "active"
    server: str = ""
    note: str = ""
    source: str = "本地静态库"
    verified: str = "community"
    updated_at: str = ""
    aliases: list[str] = field(default_factory=list)
    category: str = "兑换码"


@dataclass
class ReservedGachaSummary:
    uid: str
    available: bool = False
    reserved: bool = True
    is_mock: bool = True
    total_pulls: int = 0
    since_last_s: int = 0
    pity_limit: int = 70
    distribution: dict[str, int] = field(default_factory=dict)
    note: str = ""


@dataclass
class ReservedAccountNote:
    uid: str
    available: bool = False
    reserved: bool = True
    is_mock: bool = True
    stamina_current: int = 160
    stamina_max: int = 160
    recover_at: str = ""
    daily_commissions_done: int = 0
    daily_commissions_max: int = 4
    note: str = ""


@dataclass
class CollectProgress:
    qq: str
    collected_ids: list[str] = field(default_factory=list)
    updated_at: str = field(default_factory=utc_now_iso)


@dataclass
class CommandContext:
    """Platform-agnostic request context extracted from AstrMessageEvent."""

    user_id: str
    user_name: str
    group_id: str = ""
    is_group: bool = False
    is_admin: bool = False
    umo: str = ""
    platform_id: str = ""
    platform_name: str = ""
    push_umo: str = ""
    session_isolated: bool | None = None
    at_user_ids: list[str] = field(default_factory=list)
    image_urls: list[str] = field(default_factory=list)
    raw_message: str = ""
    original_message: str = ""
    consumed_wake_prefix: str = ""
    is_wake_stripped: bool = False
    text_segments: list[str] = field(default_factory=list)
    raw_text_segments: list[str] = field(default_factory=list)


@dataclass
class PluginMessage:
    """A single outgoing message (rendered HTML template with text fallback, or plain text / images)."""

    text: str = ""
    template: str | None = None
    template_data: dict[str, Any] = field(default_factory=dict)
    image_urls: list[str] = field(default_factory=list)
    caption: str = ""


@dataclass
class HandlerResult:
    """Result returned by command router; None means command not matched (do not intercept)."""

    messages: list[PluginMessage] = field(default_factory=list)
    handled: bool = True

    @classmethod
    def plain(cls, text: str) -> HandlerResult:
        return cls(messages=[PluginMessage(text=text)])

    @classmethod
    def render(
        cls,
        template: str,
        data: dict[str, Any],
        fallback_text: str,
        image_urls: list[str] | None = None,
        caption: str = "",
    ) -> HandlerResult:
        return cls(
            messages=[
                PluginMessage(
                    text=fallback_text,
                    template=template,
                    template_data=data,
                    image_urls=image_urls or [],
                    caption=caption,
                )
            ]
        )
