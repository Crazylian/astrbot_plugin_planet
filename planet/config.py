"""Plugin configuration model and defaults."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from .models.types import SourceConfig

DEFAULT_PREFIXES = ("p", "pp", "planet", "#星布谷地", "#星布", "#杏鲍菇")
VALID_RENDER_BACKENDS = ("auto", "local_playwright", "astrbot")
DEFAULT_RISK_WORDS = (
    "买号",
    "卖号",
    "现金交易",
    "微信转账",
    "支付宝转账",
    "代练",
    "外挂",
    "脚本",
    "刷金",
)
DEFAULT_WHITELIST_WORDS = ("菜价", "组队", "寄售", "求购", "邀请码")


def clamp_priority(value: Any, default: int = 50) -> int:
    try:
        num = int(round(float(value)))
    except (TypeError, ValueError):
        return default
    return max(0, min(100, num))


def _parse_str_list(raw: Any, default: tuple[str, ...] = ()) -> list[str]:
    if raw is None:
        return list(default)
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.replace("，", ",").split(",")]
        return [p for p in parts if p]
    if isinstance(raw, (list, tuple, set)):
        out: list[str] = []
        for item in raw:
            s = str(item).strip()
            if s and s not in out:
                out.append(s)
        return out
    return list(default)


def _as_bool(raw: Any, default: bool) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, (int, float)):
        return bool(raw)
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("1", "true", "yes", "on"):
            return True
        if low in ("0", "false", "no", "off"):
            return False
    return default


def _as_int(raw: Any, default: int, minimum: int = 0, maximum: int = 86400) -> int:
    try:
        val = int(raw)
    except (TypeError, ValueError):
        return default
    return max(minimum, min(maximum, val))


def _parse_render_backend(raw: Any, default: str = "auto") -> str:
    if isinstance(raw, str):
        val = raw.strip().lower()
        if val in VALID_RENDER_BACKENDS:
            return val
    return default


@dataclass
class PluginConfig:
    enabled_groups: list[str] = field(default_factory=list)
    allow_private: bool = True
    llm_tools_require_at_in_group: bool = True
    llm_tools_send_card: bool = True
    command_prefixes: list[str] = field(default_factory=lambda: list(DEFAULT_PREFIXES))
    query_others: bool = True

    render_enabled: bool = True
    render_quality: int = 80
    render_inline_images: bool = True
    render_backend: str = "auto"
    render_timeout_sec: int = 10
    render_cache_ttl_sec: int = 600

    xbgd_base_url: str = "https://xbgd.sanha2333.cn/api"
    xbgd_token: str = ""
    xbgd_priority: int = 85
    xbgd_cache_ttl: int = 300

    holyfox_url: str = "https://petiti-planet.holyfox.net/api/codes"
    holyfox_priority: int = 82
    holyfox_cache_ttl: int = 300

    bugubook_priority: int = 80

    miyoushe_base_url: str = "https://bbs-api.miyoushe.com"
    miyoushe_priority: int = 75
    miyoushe_cache_ttl: int = 1800

    local_priority: int = 70
    buyan_priority: int = 60

    mock_enabled: bool = False
    mock_priority: int = 20

    http_timeout_seconds: int = 8
    ugc_cooldown_seconds: int = 15

    reminder_enabled: bool = True
    veg_reminder_enabled: bool = True
    activity_reminder_enabled: bool = True
    news_push_enabled: bool = True

    # Gate: local game account binding & write/publish community commands are disabled by default.
    enable_account_binding: bool = False

    # Hard gate: Miyoushe personal account commands are strictly disabled by default.
    enable_mys_account_commands: bool = False

    risk_words: list[str] = field(default_factory=lambda: list(DEFAULT_RISK_WORDS))
    whitelist_words: list[str] = field(default_factory=lambda: list(DEFAULT_WHITELIST_WORDS))
    veg_refresh_hours: tuple[int, ...] = (12, 20)
    veg_reminder_hours: tuple[int, ...] = (11, 19)

    @classmethod
    def from_mapping(cls, raw: Mapping[str, Any] | None) -> PluginConfig:
        cfg = dict(raw or {})
        prefixes = _parse_str_list(cfg.get("command_prefixes"), DEFAULT_PREFIXES)
        if not prefixes:
            prefixes = list(DEFAULT_PREFIXES)
        return cls(
            enabled_groups=_parse_str_list(cfg.get("enabled_groups"), ()),
            allow_private=_as_bool(cfg.get("allow_private"), True),
            llm_tools_require_at_in_group=_as_bool(cfg.get("llm_tools_require_at_in_group"), True),
            llm_tools_send_card=_as_bool(cfg.get("llm_tools_send_card"), True),
            command_prefixes=prefixes,
            query_others=_as_bool(cfg.get("query_others"), True),
            render_enabled=_as_bool(cfg.get("render_enabled"), True),
            render_quality=_as_int(cfg.get("render_quality"), 80, minimum=40, maximum=100),
            render_inline_images=_as_bool(cfg.get("render_inline_images"), True),
            render_backend=_parse_render_backend(cfg.get("render_backend"), "auto"),
            render_timeout_sec=_as_int(cfg.get("render_timeout_sec"), 10, minimum=3, maximum=60),
            render_cache_ttl_sec=_as_int(cfg.get("render_cache_ttl_sec"), 600, minimum=0, maximum=86400),
            xbgd_base_url=str(cfg.get("xbgd_base_url") or "https://xbgd.sanha2333.cn/api").strip().rstrip("/"),
            xbgd_token=str(cfg.get("xbgd_token") or "").strip(),
            xbgd_priority=clamp_priority(cfg.get("xbgd_priority"), 85),
            xbgd_cache_ttl=_as_int(cfg.get("xbgd_cache_ttl"), 300, minimum=0),
            holyfox_url=str(cfg.get("holyfox_url") or "https://petiti-planet.holyfox.net/api/codes").strip().rstrip("/"),
            holyfox_priority=clamp_priority(cfg.get("holyfox_priority"), 82),
            holyfox_cache_ttl=_as_int(cfg.get("holyfox_cache_ttl"), 300, minimum=0),
            bugubook_priority=clamp_priority(cfg.get("bugubook_priority"), 80),
            miyoushe_base_url=str(cfg.get("miyoushe_base_url") or "https://bbs-api.miyoushe.com").strip().rstrip("/"),
            miyoushe_priority=clamp_priority(cfg.get("miyoushe_priority"), 75),
            miyoushe_cache_ttl=_as_int(cfg.get("miyoushe_cache_ttl"), 1800, minimum=0),
            local_priority=clamp_priority(cfg.get("local_priority"), 70),
            buyan_priority=clamp_priority(cfg.get("buyan_priority"), 60),
            mock_enabled=_as_bool(cfg.get("mock_enabled"), False),
            mock_priority=clamp_priority(cfg.get("mock_priority"), 20),
            http_timeout_seconds=_as_int(cfg.get("http_timeout_seconds"), 8, minimum=1, maximum=60),
            ugc_cooldown_seconds=_as_int(cfg.get("ugc_cooldown_seconds"), 15, minimum=0, maximum=600),
            reminder_enabled=_as_bool(cfg.get("reminder_enabled"), True),
            veg_reminder_enabled=_as_bool(cfg.get("veg_reminder_enabled"), True),
            activity_reminder_enabled=_as_bool(cfg.get("activity_reminder_enabled"), True),
            news_push_enabled=_as_bool(cfg.get("news_push_enabled"), True),
            enable_account_binding=_as_bool(cfg.get("enable_account_binding"), False),
            enable_mys_account_commands=_as_bool(cfg.get("enable_mys_account_commands"), False),
        )

    def is_group_allowed(self, group_id: str | int | None) -> bool:
        """Check whether a group is permitted by the whitelist (empty = all non-empty groups)."""
        gid = str(group_id or "").strip()
        if not gid:
            return False
        if not self.enabled_groups:
            return True
        return gid in self.enabled_groups

    def is_scope_allowed(
        self,
        *,
        is_group: bool,
        group_id: str | int | None,
        scope_valid: bool = True,
    ) -> bool:
        if not scope_valid:
            return False
        gid = str(group_id or "").strip()
        if not is_group:
            # Fail closed if a supposedly private event carries a non-empty group_id.
            if gid:
                return False
            return self.allow_private
        return self.is_group_allowed(gid)

    def build_default_sources(self) -> dict[str, SourceConfig]:
        timeout_ms = self.http_timeout_seconds * 1000
        return {
            "xbgd": SourceConfig(
                id="xbgd",
                name="星光小站",
                enabled=True,
                priority=clamp_priority(self.xbgd_priority, 85),
                base_url=self.xbgd_base_url,
                token=self.xbgd_token,
                timeout_ms=timeout_ms,
                cache_ttl_sec=self.xbgd_cache_ttl,
                reserved=False,
                is_mock=False,
                domains=[
                    "vegPrices",
                    "team",
                    "invites",
                    "trade",
                    "ranking",
                    "shop",
                    "planetShare",
                    "items",
                ],
                description="星光小站公开社区接口与缓存兜底（P0/P1 主动态源）",
            ),
            "holyfox": SourceConfig(
                id="holyfox",
                name="Holyfox 兑换码库",
                enabled=True,
                priority=clamp_priority(self.holyfox_priority, 82),
                base_url=self.holyfox_url,
                timeout_ms=timeout_ms,
                cache_ttl_sec=self.holyfox_cache_ttl,
                reserved=False,
                is_mock=False,
                domains=["codes"],
                description="Petit Planet 社区兑换码聚合接口（petiti-planet.holyfox.net）",
            ),
            "bugubook": SourceConfig(
                id="bugubook",
                name="杏鲍菇手册",
                enabled=True,
                priority=clamp_priority(self.bugubook_priority, 80),
                base_url="https://www.bugubook.cn",
                timeout_ms=timeout_ms,
                cache_ttl_sec=1800,
                reserved=False,
                is_mock=False,
                domains=["recipes", "vegPrices"],
                description="杏鲍菇手册菜谱与行情参考源",
            ),
            "miyoushe": SourceConfig(
                id="miyoushe",
                name="米游社星布谷地版区",
                enabled=True,
                priority=clamp_priority(self.miyoushe_priority, 75),
                base_url=self.miyoushe_base_url,
                timeout_ms=timeout_ms,
                cache_ttl_sec=self.miyoushe_cache_ttl,
                reserved=False,
                is_mock=False,
                domains=["news", "codes", "gacha", "account"],
                description="米游社星布谷地（gids=10）官方公告与星空街市公开社区资讯",
            ),
            "local": SourceConfig(
                id="local",
                name="本地静态库与UGC兜底",
                enabled=True,
                priority=clamp_priority(self.local_priority, 70),
                cache_ttl_sec=0,
                reserved=False,
                is_mock=False,
                domains=[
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
                ],
                description="随插件分发的静态 JSON 知识库与本地 UGC 持久层",
            ),
            "buyan": SourceConfig(
                id="buyan",
                name="Petit Planet Cookbook (Buyan)",
                enabled=True,
                priority=clamp_priority(self.buyan_priority, 60),
                base_url="https://blog.buyan.me/tools/xingbugudi-recipes/recipes",
                timeout_ms=timeout_ms,
                cache_ttl_sec=3600,
                reserved=False,
                is_mock=False,
                domains=["recipes"],
                description="英文菜谱交叉校验与补集数据源",
            ),
            "mock": SourceConfig(
                id="mock",
                name="本地 Mock 模拟源",
                enabled=self.mock_enabled,
                priority=clamp_priority(self.mock_priority, 20),
                cache_ttl_sec=60,
                reserved=False,
                is_mock=True,
                domains=[
                    "vegPrices",
                    "team",
                    "invites",
                    "trade",
                    "ranking",
                    "shop",
                    "planetShare",
                    "news",
                    "codes",
                    "gacha",
                    "account",
                ],
                description="离线/站点不可达时的低优先级完整模拟数据源",
            ),
        }
