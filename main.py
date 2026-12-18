"""Native AstrBot v4 plugin entrypoint for astrbot_plugin_planet (星布谷地助手)."""

from __future__ import annotations

import re
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal, NamedTuple, TypeVar

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import At, AtAll, Image, Plain, Reply
from astrbot.api.provider import ProviderRequest
from astrbot.api.star import Context, Star
from astrbot.core.agent.tool import ToolSet
from astrbot.core.platform.message_type import MessageType
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.filter.command_group import CommandGroupFilter
from astrbot.core.utils.astrbot_path import get_astrbot_plugin_data_path
from mcp.types import CallToolResult

from .planet import __version__
from .planet.config import PluginConfig
from .planet.data.loader import PlanetDataLoader
from .planet.handlers.router import PlanetRouter
from .planet.http_client import AsyncHttpClient
from .planet.models.types import CommandContext, HandlerResult, PluginMessage
from .planet.render.renderer import PlanetRenderer
from .planet.safety import build_credential_check_views, contains_sensitive_credential
from .planet.scope import (
    is_group_event_session_matching,
    normalize_group_push_umo,
    normalize_platform_name,
    parse_umo,
)
from .planet.services.account import AccountService
from .planet.services.catalog import (
    CatalogService,
    format_recipe_ingredients,
    grade_name,
)
from .planet.services.community import (
    CommunityService,
    build_snapshot_scope_key,
    format_short_time,
)
from .planet.services.mys_account import MysAccountService
from .planet.services.reminder import ReminderService
from .planet.sources.manager import DataSourceManager
from .planet.sources.site_api import SiteApiClient
from .planet.storage import JsonStore, redact_secrets

_URL_RE = re.compile(r"^https?://", re.I)
_CQ_AT_QQ_RE = re.compile(r"\[CQ:at,(?:[^\]]*?,)?qq=([^,\]]+)(?:,[^\]]*)?\]", re.I)

PLANET_LLM_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "planet_search_codex",
        "planet_list_codex",
        "planet_search_recipe",
        "planet_search_flower",
        "planet_search_neighbor",
        "planet_search_island",
        "planet_query_guide",
        "planet_query_veg_price",
        "planet_query_shop",
        "planet_query_trade",
        "planet_query_community",
        "planet_query_codes",
        "planet_query_news",
    }
)

_CODEX_LIST_CATEGORY_MAP: dict[str, str] = {
    "海洋生物": "海洋生物",
    "水生生物": "海洋生物",
    "海洋": "海洋生物",
    "鱼": "海洋生物",
    "鱼类": "海洋生物",
    "海岸生物": "海岸生物",
    "海岸": "海岸生物",
    "赶海": "海岸生物",
    "海鲜": "海岸生物",
    "陆地生物": "陆地生物",
    "陆地": "陆地生物",
    "昆虫": "陆地生物",
    "虫": "陆地生物",
    "虫类": "陆地生物",
    "花卉": "花卉",
    "花": "花卉",
    "花朵": "花卉",
    "花卉杂交": "花卉",
    "花朵杂交": "花卉",
    "杂交": "花卉",
    "友邻": "友邻",
    "邻居": "友邻",
    "好感": "友邻",
    "npc": "友邻",
    "角色": "友邻",
    "菜谱": "菜谱",
    "食谱": "菜谱",
    "料理": "菜谱",
    "烹饪": "菜谱",
    "家具": "家具",
    "家居": "家具",
    "摆件": "家具",
    "服饰": "服饰",
    "服装": "服饰",
    "衣服": "服饰",
    "时装": "服饰",
    "穿搭": "服饰",
    "星屿": "星屿",
    "星海": "星屿",
    "星海地图": "星屿",
    "岛屿": "星屿",
    "岛": "星屿",
}

_TRADE_KIND_MAP: dict[str, Literal["寄售", "求购"]] = {
    "寄售": "寄售",
    "consignment": "寄售",
    "sell": "寄售",
    "出售": "寄售",
    "卖": "寄售",
    "求购": "求购",
    "wanted": "求购",
    "buy": "求购",
    "收购": "求购",
    "买": "求购",
    "收": "求购",
}

_COMMUNITY_TOPIC_MAP: dict[str, str] = {
    "team": "team",
    "组队": "team",
    "联机": "team",
    "联机组队": "team",
    "ranking": "ranking",
    "rank": "ranking",
    "排行": "ranking",
    "排行榜": "ranking",
    "巨物": "ranking",
    "巨物排行": "ranking",
    "巨物排行榜": "ranking",
    "activity": "activity",
    "activities": "activity",
    "event": "activity",
    "events": "activity",
    "活动": "activity",
    "社区活动": "activity",
    "workshop": "workshop",
    "share": "workshop",
    "工坊": "workshop",
    "谷地工坊": "workshop",
    "星球分享": "workshop",
    "invites": "invites",
    "invite": "invites",
    "邀请码": "invites",
    "邀请码互助": "invites",
    "qa": "qa",
    "问答": "qa",
    "智能问答": "qa",
}

_FLOWER_MODE_MAP: dict[str, Literal["hybrid", "seed"]] = {
    "hybrid": "hybrid",
    "detail": "hybrid",
    "杂交": "hybrid",
    "花卉杂交": "hybrid",
    "花朵杂交": "hybrid",
    "seed": "seed",
    "seeds": "seed",
    "种子": "seed",
    "花卉种子": "seed",
    "特色花卉种子": "seed",
}

_ISLAND_MODE_MAP: dict[str, Literal["auto", "island", "specialty", "list"]] = {
    "auto": "auto",
    "自动": "auto",
    "island": "island",
    "detail": "island",
    "单岛": "island",
    "星屿": "island",
    "specialty": "specialty",
    "special": "specialty",
    "特产": "specialty",
    "星屿特产": "specialty",
    "材料": "specialty",
    "list": "list",
    "all": "list",
    "列表": "list",
    "星屿列表": "list",
    "星海地图": "list",
}

_SHOP_MODE_MAP: dict[str, Literal["dedup", "detail", "habitat"]] = {
    "dedup": "dedup",
    "default": "dedup",
    "去重": "dedup",
    "看板": "dedup",
    "detail": "detail",
    "raw": "detail",
    "full": "detail",
    "详细": "detail",
    "未去重": "detail",
    "habitat": "habitat",
    "小栖地": "habitat",
    "小栖地相关": "habitat",
    "小栖息地": "habitat",
}

_NEWS_KIND_MAP: dict[str, Literal["all", "official", "hot", "guide"]] = {
    "all": "all",
    "综合": "all",
    "全部": "all",
    "official": "official",
    "公告": "official",
    "官方公告": "official",
    "hot": "hot",
    "热帖": "hot",
    "社区热帖": "hot",
    "guide": "guide",
    "攻略": "guide",
    "精品攻略": "guide",
    "攻略帖": "guide",
}


_EnumT = TypeVar("_EnumT")


class _DeliveryOutcome(NamedTuple):
    sent_image: bool = False
    sent_caption: bool = False
    sent_text: bool = False


def _validate_str_arg(
    raw: Any,
    param_name: str,
) -> tuple[str | None, str | None]:
    """Validate a string tool argument; reject explicit None and non-string types without raising."""
    if not isinstance(raw, str):
        return None, f"参数 {param_name} 格式无效：需要字符串文本，请提供合法的文本参数。"
    return raw.strip(), None


def _validate_enum_arg(
    raw: Any,
    param_name: str,
    mapping: Mapping[str, _EnumT],
    *,
    label: str,
    options_hint: str,
) -> tuple[_EnumT | None, str | None]:
    """Strictly validate an enum string argument (rejects None, non-strings, blanks, and unknown values)."""
    val, err = _validate_str_arg(raw, param_name)
    if err is not None:
        return None, err
    assert val is not None
    if not val:
        return None, f"不支持空白的{label}（参数 {param_name} 不能为空）。{options_hint}"
    norm = mapping.get(val)
    if norm is None:
        norm = mapping.get(val.lower())
    if norm is None:
        return None, f"不支持的{label}「{val}」。{options_hint}"
    return norm, None


def _coerce_page(raw: Any, default: int = 1) -> int:
    if isinstance(raw, bool) or raw is None:
        return default
    try:
        val = int(float(raw)) if isinstance(raw, (int, float, str)) else default
    except (TypeError, ValueError, OverflowError):
        return default
    return val if val >= 1 else default


def _normalize_id_token(raw: Any) -> str:
    if raw is None or isinstance(raw, bool):
        return ""
    s = str(raw).strip()
    if not s or s == "0":
        return ""
    return s


def _extract_event_self_id(event: AstrMessageEvent) -> str:
    self_id = (
        _normalize_id_token(event.get_self_id())
        if callable(getattr(event, "get_self_id", None))
        else ""
    )
    if self_id:
        return self_id
    msg_obj = getattr(event, "message_obj", None)
    self_id = _normalize_id_token(getattr(msg_obj, "self_id", None))
    if self_id:
        return self_id
    raw_msg = getattr(msg_obj, "raw_message", None)
    if isinstance(raw_msg, dict):
        return _normalize_id_token(raw_msg.get("self_id"))
    if raw_msg is not None:
        return _normalize_id_token(getattr(raw_msg, "self_id", None))
    return ""


def _extract_reply_sender_id(comp: Any) -> str:
    """Extract referenced message author ID from a Reply component (sender_id preferred over legacy qq)."""
    for attr in ("sender_id", "qq"):
        sid = _normalize_id_token(getattr(comp, attr, None))
        if sid:
            return sid
    return ""


def _extract_raw_reply_sender_id(raw_msg: Any) -> str:
    """Extract referenced message author ID from structured raw_message metadata when available."""
    if not isinstance(raw_msg, dict):
        return ""
    raw_reply = raw_msg.get("reply")
    if isinstance(raw_reply, dict):
        for key in ("sender_id", "user_id", "qq"):
            sid = _normalize_id_token(raw_reply.get(key))
            if sid:
                return sid
        raw_sender = raw_reply.get("sender")
        if isinstance(raw_sender, dict):
            sid = _normalize_id_token(raw_sender.get("user_id") or raw_sender.get("sender_id"))
            if sid:
                return sid
    raw_segments = raw_msg.get("message")
    if isinstance(raw_segments, list):
        for seg in raw_segments:
            if not isinstance(seg, dict) or str(seg.get("type") or "").lower() != "reply":
                continue
            data = seg.get("data")
            if isinstance(data, dict):
                for key in ("sender_id", "user_id", "qq"):
                    sid = _normalize_id_token(data.get(key))
                    if sid:
                        return sid
    return ""


def _has_cq_at_target(text: str, self_id: str, plain_texts: list[str]) -> bool:
    for m in _CQ_AT_QQ_RE.finditer(text):
        qq = _normalize_id_token(m.group(1))
        if not qq or qq.lower() == "all" or qq != self_id:
            continue
        # Guard against unescaped plain-text "[CQ:at,qq=...]" spoofing.
        token = m.group(0)
        if any(token in pt for pt in plain_texts):
            continue
        return True
    return False


def _is_group_event_addressed_to_bot(event: AstrMessageEvent) -> bool:
    """Return True iff a group message explicitly @mentions the bot (not @all/@others) or replies to the bot."""
    self_id = _extract_event_self_id(event)
    if not self_id:
        return False

    has_resolved_reply_sender = False
    plain_texts: list[str] = []
    messages = (
        event.get_messages()
        if callable(getattr(event, "get_messages", None))
        else getattr(getattr(event, "message_obj", None), "message", None)
    ) or []
    for comp in messages:
        if isinstance(comp, AtAll):
            continue
        if isinstance(comp, At):
            qq = _normalize_id_token(getattr(comp, "qq", None))
            if qq and qq.lower() != "all" and qq == self_id:
                return True
        elif isinstance(comp, Reply):
            reply_sid = _extract_reply_sender_id(comp)
            if reply_sid:
                has_resolved_reply_sender = True
                if reply_sid == self_id:
                    return True
        elif isinstance(comp, Plain):
            txt = str(getattr(comp, "text", "") or "")
            if txt:
                plain_texts.append(txt)

    # Structured OneBot/adapter raw_message fallback:
    # Covers cases where a leading @bot segment was stripped from `message` (e.g. if aiocqhttp
    # `get_group_member_info` failed) or where Reply author metadata exists only in raw_message.
    msg_obj = getattr(event, "message_obj", None)
    ev_msg_str = (
        str(event.get_message_str() or "")
        if callable(getattr(event, "get_message_str", None))
        else ""
    )
    if ev_msg_str:
        plain_texts.append(ev_msg_str)
    obj_msg_str = str(getattr(msg_obj, "message_str", "") or "")
    if obj_msg_str:
        plain_texts.append(obj_msg_str)
    raw_msg = getattr(msg_obj, "raw_message", None)
    if isinstance(raw_msg, dict):
        raw_segments = raw_msg.get("message")
        if isinstance(raw_segments, list):
            for seg in raw_segments:
                if not isinstance(seg, dict):
                    continue
                if str(seg.get("type") or "").lower() == "at":
                    data = seg.get("data")
                    if isinstance(data, dict):
                        qq = _normalize_id_token(data.get("qq"))
                        if qq and qq.lower() != "all" and qq == self_id:
                            return True
        elif isinstance(raw_segments, str):
            if _has_cq_at_target(raw_segments, self_id, plain_texts):
                return True
        elif raw_segments is None and isinstance(raw_msg.get("raw_message"), str):
            if _has_cq_at_target(raw_msg["raw_message"], self_id, plain_texts):
                return True

        if not has_resolved_reply_sender:
            raw_reply_sid = _extract_raw_reply_sender_id(raw_msg)
            if raw_reply_sid and raw_reply_sid == self_id:
                return True

    return False


def _has_dropped_raw_at_bot(event: AstrMessageEvent) -> bool:
    """Detect adapter-dropped @bot segments: `At(qq=self_id)` missing from chain but present as top-level structured raw_message segment."""
    self_id = _extract_event_self_id(event)
    if not self_id:
        return False

    messages = (
        event.get_messages()
        if callable(getattr(event, "get_messages", None))
        else getattr(getattr(event, "message_obj", None), "message", None)
    ) or []
    for comp in messages:
        if isinstance(comp, AtAll):
            continue
        if isinstance(comp, At):
            qq = _normalize_id_token(getattr(comp, "qq", None))
            if qq and qq.lower() != "all" and qq == self_id:
                return False

    raw_msg = getattr(getattr(event, "message_obj", None), "raw_message", None)
    if not isinstance(raw_msg, dict):
        return False
    raw_segments = raw_msg.get("message")
    if not isinstance(raw_segments, list):
        return False
    for seg in raw_segments:
        if not isinstance(seg, dict):
            continue
        if str(seg.get("type") or "").lower() == "at":
            data = seg.get("data")
            if isinstance(data, dict):
                qq = _normalize_id_token(data.get("qq"))
                if qq and qq.lower() != "all" and qq == self_id:
                    return True
    return False


def _extract_component_text_segments(event: AstrMessageEvent) -> list[str]:
    """Extract individual Plain text segments from parsed message components."""
    messages = (
        event.get_messages()
        if callable(getattr(event, "get_messages", None))
        else getattr(getattr(event, "message_obj", None), "message", None)
    ) or []
    segs: list[str] = []
    for comp in messages:
        if isinstance(comp, Plain):
            txt = str(getattr(comp, "text", "") or "")
            if txt:
                segs.append(txt)
    return segs


def _extract_raw_message_text_segments(event: AstrMessageEvent) -> list[str]:
    """Extract individual structured text/markdown segments from raw_message['message'] when present."""
    raw_msg = getattr(getattr(event, "message_obj", None), "raw_message", None)
    if not isinstance(raw_msg, dict):
        return []
    raw_segments = raw_msg.get("message")
    if not isinstance(raw_segments, list):
        return []
    segs: list[str] = []
    for seg in raw_segments:
        if not isinstance(seg, dict):
            continue
        seg_type = str(seg.get("type") or "").lower()
        data = seg.get("data")
        if not isinstance(data, dict):
            continue
        if seg_type == "text":
            txt = str(data.get("text") or "")
            if txt:
                segs.append(txt)
        elif seg_type == "markdown":
            txt = str(data.get("markdown") or data.get("content") or "")
            if txt:
                segs.append(txt)
    return segs


def _extract_effective_message_texts(event: AstrMessageEvent, ctx: CommandContext) -> list[str]:
    """Collect multi-view text candidates (standalone segments, boundary-preserving joins,
    and empty-string concatenations) for pre-wake and QA credential checks."""
    return build_credential_check_views(
        ctx.raw_message,
        ctx.original_message,
        f"{ctx.consumed_wake_prefix}{ctx.raw_message}" if ctx.consumed_wake_prefix and ctx.raw_message else "",
        segment_groups=(
            _extract_component_text_segments(event),
            _extract_raw_message_text_segments(event),
            ctx.text_segments,
            ctx.raw_text_segments,
        ),
    )


def _event_snapshot_scope_key(event: AstrMessageEvent, *, namespace: str = "llm") -> str:
    """Resolve an isolated snapshot scope key for an AstrMessageEvent."""
    scope = _resolve_event_scope(event)
    user_id = (
        str(event.get_sender_id() or "").strip()
        if callable(getattr(event, "get_sender_id", None))
        else ""
    )
    raw_umo = str(getattr(event, "unified_msg_origin", "") or "").strip()
    return build_snapshot_scope_key(
        platform_id=scope.platform_id,
        platform_name=scope.platform_name,
        is_group=scope.is_group,
        group_id=scope.group_id,
        user_id=user_id,
        umo=raw_umo,
        namespace=namespace,
    )


def _disallowed_tool_result() -> CallToolResult:
    """Return an empty MCP CallToolResult for disallowed fallback tool calls.

    Returning `None` from an AstrBot `@filter.llm_tool` causes `FunctionToolExecutor` to
    flush any `event.get_result()` chain and yield `None`, which makes `ToolLoopAgentRunner`
    transition to `AgentState.DONE` and prematurely terminate the agent loop. Returning an
    empty `CallToolResult(content=[])` avoids touching `event.get_result()`, keeps
    `runner.done()` False, and lets `prepare_tool_result()` supply a neutral tool response
    without injecting misleading user-facing error text.
    """
    return CallToolResult(content=[])


class _EventScope(NamedTuple):
    valid: bool
    is_group: bool
    group_id: str
    platform_id: str = ""
    platform_name: str = ""
    session_isolated: bool | None = None


def _parse_strict_message_type(raw: Any) -> MessageType | None:
    """Parse only explicit GROUP_MESSAGE / FRIEND_MESSAGE types; reject None/Other/unknown."""
    if isinstance(raw, MessageType):
        return raw if raw in (MessageType.GROUP_MESSAGE, MessageType.FRIEND_MESSAGE) else None
    if isinstance(raw, str):
        stripped = raw.strip()
        if not stripped:
            return None
        try:
            parsed = MessageType(stripped)
        except ValueError:
            return None
        return parsed if parsed in (MessageType.GROUP_MESSAGE, MessageType.FRIEND_MESSAGE) else None
    return None


def _extract_event_platform_id(event: AstrMessageEvent) -> tuple[bool, str]:
    """Extract event platform instance ID and verify get_platform_id() vs platform_meta.id agree."""
    has_getter = callable(getattr(event, "get_platform_id", None))
    ev_pid = str(event.get_platform_id() or "").strip() if has_getter else ""
    meta = getattr(event, "platform_meta", None)
    has_meta = meta is not None
    meta_pid = str(getattr(meta, "id", "") or "").strip() if has_meta else ""
    if has_getter and has_meta and ev_pid != meta_pid:
        return False, ""
    if has_getter or has_meta:
        pid = ev_pid or meta_pid
        if not pid or ":" in pid or any(ch.isspace() for ch in pid):
            return False, ""
        return True, pid
    return True, ""


def _extract_event_platform_name(event: AstrMessageEvent) -> tuple[bool, str]:
    """Extract event platform adapter type and verify get_platform_name() vs platform_meta.name agree."""
    has_getter = callable(getattr(event, "get_platform_name", None))
    ev_pname = normalize_platform_name(event.get_platform_name()) if has_getter else ""
    meta = getattr(event, "platform_meta", None)
    has_meta = meta is not None
    meta_pname = normalize_platform_name(getattr(meta, "name", "")) if has_meta else ""
    if has_getter and has_meta and ev_pname != meta_pname:
        return False, ""
    if has_getter or has_meta:
        pname = ev_pname or meta_pname
        if not pname:
            return False, ""
        return True, pname
    return True, ""


def _resolve_event_scope(event: AstrMessageEvent) -> _EventScope:
    """Strictly resolve chat scope from raw message_obj.type, platform metadata, UMO, session, and group_id.

    AstrBot's `AstrMessageEvent.__init__` falls back to `MessageType.FRIEND_MESSAGE` when
    `message_obj.type` is `None` or unparseable, which would make `event.is_private_chat()`
    return `True` even for malformed or group-tagged events. We therefore verify the raw
    `message_obj.type`, platform ID & adapter type, adapter-specific `unique_session` target
    matching (aligned with AstrBot `EventBus._apply_session_isolation()` and adapter
    `send_by_session()`), session fields, `is_private_chat()`, and `group_id` for strict
    mutual consistency and fail closed (`valid=False`) on any missing, unknown, or
    conflicting state.
    """
    msg_obj = getattr(event, "message_obj", None)
    if msg_obj is None:
        return _EventScope(valid=False, is_group=True, group_id="")

    raw_type = _parse_strict_message_type(getattr(msg_obj, "type", None))

    ev_gid = str(event.get_group_id() or "").strip() if callable(getattr(event, "get_group_id", None)) else ""
    obj_gid = str(getattr(msg_obj, "group_id", "") or "").strip()
    if not obj_gid:
        grp_obj = getattr(msg_obj, "group", None)
        obj_gid = str(getattr(grp_obj, "group_id", "") or "").strip() if grp_obj is not None else ""
    if ev_gid and obj_gid and ev_gid != obj_gid:
        return _EventScope(valid=False, is_group=True, group_id=ev_gid)
    group_id = ev_gid or obj_gid

    # Missing/unknown/OtherMessage raw type -> always fail closed.
    if raw_type is None:
        return _EventScope(valid=False, is_group=True, group_id=group_id)

    pid_ok, event_platform_id = _extract_event_platform_id(event)
    if not pid_ok:
        return _EventScope(valid=False, is_group=True, group_id=group_id)

    pname_ok, event_platform_name = _extract_event_platform_name(event)
    if not pname_ok:
        return _EventScope(valid=False, is_group=True, group_id=group_id, platform_id=event_platform_id)

    sender_id = (
        str(event.get_sender_id() or "").strip()
        if callable(getattr(event, "get_sender_id", None))
        else ""
    )
    raw_isolated = (
        event.get_extra("_session_isolated", None)
        if callable(getattr(event, "get_extra", None))
        else None
    )
    session_isolated = raw_isolated if isinstance(raw_isolated, bool) else None

    umo = str(getattr(event, "unified_msg_origin", "") or "").strip()
    parsed_umo = None
    if umo:
        parsed_umo = parse_umo(umo)
        if parsed_umo is None:
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )
        umo_type = _parse_strict_message_type(parsed_umo.message_type)
        if umo_type is None or umo_type != raw_type:
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )
        if event_platform_id and parsed_umo.platform_id != event_platform_id:
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )

    session = getattr(event, "session", None)
    session_sid = ""
    if session is not None:
        session_type_raw = getattr(session, "message_type", None)
        if session_type_raw is not None:
            session_type = _parse_strict_message_type(session_type_raw)
            if session_type is None or session_type != raw_type:
                return _EventScope(
                    valid=False,
                    is_group=True,
                    group_id=group_id,
                    platform_id=event_platform_id,
                    platform_name=event_platform_name,
                    session_isolated=session_isolated,
                )
        session_pid = str(
            getattr(session, "platform_id", "") or getattr(session, "platform_name", "") or ""
        ).strip()
        if not session_pid:
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )
        if event_platform_id and session_pid != event_platform_id:
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )
        if parsed_umo is not None and session_pid != parsed_umo.platform_id:
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )
        session_sid = str(getattr(session, "session_id", "") or "").strip()
        if not session_sid:
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )
        if parsed_umo is not None and session_sid != parsed_umo.session_id:
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )

    ev_is_private = (
        bool(event.is_private_chat()) if callable(getattr(event, "is_private_chat", None)) else False
    )

    if raw_type == MessageType.GROUP_MESSAGE:
        if ev_is_private or not group_id:
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )
        if parsed_umo is not None and not is_group_event_session_matching(
            parsed_umo.session_id,
            group_id,
            platform_name=event_platform_name,
            sender_id=sender_id,
            session_isolated=session_isolated,
        ):
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )
        if session is not None and not is_group_event_session_matching(
            session_sid,
            group_id,
            platform_name=event_platform_name,
            sender_id=sender_id,
            session_isolated=session_isolated,
        ):
            return _EventScope(
                valid=False,
                is_group=True,
                group_id=group_id,
                platform_id=event_platform_id,
                platform_name=event_platform_name,
                session_isolated=session_isolated,
            )
        return _EventScope(
            valid=True,
            is_group=True,
            group_id=group_id,
            platform_id=event_platform_id,
            platform_name=event_platform_name,
            session_isolated=session_isolated,
        )

    # raw_type == MessageType.FRIEND_MESSAGE:
    # Any non-empty group_id or non-private flag conflicts with private chat -> fail closed.
    if group_id or not ev_is_private:
        return _EventScope(
            valid=False,
            is_group=True,
            group_id=group_id,
            platform_id=event_platform_id,
            platform_name=event_platform_name,
            session_isolated=session_isolated,
        )
    return _EventScope(
        valid=True,
        is_group=False,
        group_id="",
        platform_id=event_platform_id,
        platform_name=event_platform_name,
        session_isolated=session_isolated,
    )


def _extract_event_context(event: AstrMessageEvent) -> CommandContext:
    scope = _resolve_event_scope(event)
    is_group, group_id = scope.is_group, scope.group_id
    user_id = str(event.get_sender_id() or "").strip()
    user_name = str(event.get_sender_name() or "").strip()
    is_admin = bool(event.is_admin())

    # Also inspect OneBot/adapter group role when available (owner/admin).
    msg_obj = getattr(event, "message_obj", None)
    if not is_admin and is_group:
        sender = getattr(msg_obj, "sender", None)
        role = getattr(sender, "role", None) if sender is not None else None
        if isinstance(sender, dict):
            role = sender.get("role")
        if str(role or "").lower() in ("owner", "admin"):
            is_admin = True

    at_user_ids: list[str] = []
    image_urls: list[str] = []
    plain_parts: list[str] = []
    for comp in event.get_messages() or []:
        if isinstance(comp, At):
            qq = str(getattr(comp, "qq", "") or "").strip()
            if qq and qq != "all" and qq not in at_user_ids:
                at_user_ids.append(qq)
        elif isinstance(comp, Image):
            url = str(getattr(comp, "url", "") or getattr(comp, "file", "") or "").strip()
            if url and url not in image_urls:
                image_urls.append(url)
        elif isinstance(comp, Plain):
            txt = str(getattr(comp, "text", "") or "")
            if txt:
                plain_parts.append(txt)

    raw_message = str(event.get_message_str() or "").strip()
    original_message = str(getattr(msg_obj, "message_str", "") or "").strip()
    if not original_message and plain_parts:
        original_message = "".join(plain_parts).strip()
    consumed_wake_prefix = (
        str(event.get_extra("_consumed_wake_prefix", "") or "")
        if callable(getattr(event, "get_extra", None))
        else ""
    )
    is_wake_cmd = bool(getattr(event, "is_at_or_wake_command", False))
    is_wake_stripped = bool(
        is_wake_cmd or consumed_wake_prefix or (original_message and original_message != raw_message)
    )

    raw_umo = str(getattr(event, "unified_msg_origin", "") or "").strip()
    push_umo = (
        normalize_group_push_umo(
            raw_umo,
            group_id,
            platform_name=scope.platform_name,
            expected_platform_id=scope.platform_id,
            sender_id=user_id,
            session_isolated=scope.session_isolated,
        )
        if is_group and scope.valid and raw_umo and scope.platform_id
        else ""
    )

    raw_text_segments = _extract_raw_message_text_segments(event)

    return CommandContext(
        user_id=user_id,
        user_name=user_name,
        group_id=group_id,
        is_group=is_group,
        is_admin=is_admin,
        umo=raw_umo,
        platform_id=scope.platform_id,
        platform_name=scope.platform_name,
        push_umo=push_umo,
        session_isolated=scope.session_isolated,
        at_user_ids=at_user_ids,
        image_urls=image_urls,
        raw_message=raw_message,
        original_message=original_message,
        consumed_wake_prefix=consumed_wake_prefix,
        is_wake_stripped=is_wake_stripped,
        text_segments=plain_parts,
        raw_text_segments=raw_text_segments,
    )


class PlanetStar(Star):
    """Native AstrBot v4 plugin for Petit Planet (星布谷地)."""

    def __init__(self, context: Context, config: AstrBotConfig | dict[str, Any] | None = None):
        super().__init__(context)
        self.plugin_config = PluginConfig.from_mapping(config if isinstance(config, dict) else dict(config or {}))

        data_dir = Path(get_astrbot_plugin_data_path()) / "astrbot_plugin_planet"
        resources_dir = Path(__file__).resolve().parent / "resources"

        self.store = JsonStore(data_dir)
        self.loader = PlanetDataLoader(resources_dir)
        self.http_client = AsyncHttpClient(default_timeout_ms=self.plugin_config.http_timeout_seconds * 1000)
        self.source_manager = DataSourceManager(
            self.plugin_config, self.loader, self.store, self.http_client
        )
        self.site_api = SiteApiClient(
            self.http_client,
            base_url=self.plugin_config.xbgd_base_url,
            token=self.plugin_config.xbgd_token,
            timeout_ms=self.plugin_config.http_timeout_seconds * 1000,
        )
        self.accounts = AccountService(self.store)
        self.catalog = CatalogService(self.loader, self.source_manager)
        self.community = CommunityService(
            self.plugin_config,
            self.loader,
            self.store,
            self.source_manager,
            self.site_api,
            self.catalog,
        )
        self.mys_account = MysAccountService(
            self.accounts,
            self.catalog,
            self.source_manager,
            self.http_client,
            device_cfg=self.loader.get_device_config(),
        )
        self.reminder = ReminderService(
            self.plugin_config,
            self.store,
            self.community,
            sender=self._push_group_message,
        )
        self.renderer = PlanetRenderer(
            self.plugin_config,
            self.loader,
            cache_dir=data_dir / "render_cache",
            version=__version__,
        )
        self.router = PlanetRouter(
            self.plugin_config,
            self.loader,
            self.accounts,
            self.catalog,
            self.community,
            self.mys_account,
            self.reminder,
        )

    async def initialize(self) -> None:
        self.reminder.start()
        groups_summary: int | str = (
            len(self.plugin_config.enabled_groups) if self.plugin_config.enabled_groups else "ALL"
        )
        logger.info(
            "astrbot_plugin_planet v%s initialized (groups_count=%s, render_backend=%s, llm_require_at=%s, llm_send_card=%s, account_binding=%s, mys_account_commands=%s, mock=%s)",
            __version__,
            groups_summary,
            self.plugin_config.render_backend,
            self.plugin_config.llm_tools_require_at_in_group,
            self.plugin_config.llm_tools_send_card,
            self.plugin_config.enable_account_binding,
            self.plugin_config.enable_mys_account_commands,
            self.plugin_config.mock_enabled,
        )

    async def terminate(self) -> None:
        await self.reminder.stop()
        await self.renderer.close()
        await self.http_client.close()
        logger.info("astrbot_plugin_planet terminated cleanly.")

    def _is_event_allowed(self, event: AstrMessageEvent) -> bool:
        scope = _resolve_event_scope(event)
        return self.plugin_config.is_scope_allowed(
            is_group=scope.is_group,
            group_id=scope.group_id,
            scope_valid=scope.valid,
        )

    def _is_llm_tool_allowed(self, event: AstrMessageEvent) -> bool:
        scope = _resolve_event_scope(event)
        if not self.plugin_config.is_scope_allowed(
            is_group=scope.is_group,
            group_id=scope.group_id,
            scope_valid=scope.valid,
        ):
            return False
        if scope.is_group and self.plugin_config.llm_tools_require_at_in_group:
            return _is_group_event_addressed_to_bot(event)
        return True

    async def _push_group_message(self, umo: str, text: str, image_url: str | None = None) -> bool:
        chain_items: list[Any] = []
        if image_url:
            chain_items.append(
                Image.fromURL(image_url) if _URL_RE.match(image_url) else Image.fromFileSystem(image_url)
            )
        if text:
            chain_items.append(Plain(text))
        if not chain_items:
            return False
        return bool(await self.context.send_message(umo, MessageChain(chain_items)))

    async def _send_image_and_capture_message_id(
        self, event: AstrMessageEvent, img_comp: Image
    ) -> tuple[bool, str | None]:
        """Send an image message and capture OneBot v11 message_id when available."""
        img_chain = MessageChain([img_comp])
        bot = getattr(event, "bot", None)
        parse_onebot_json = getattr(event, "_parse_onebot_json", None)
        raw_group_id = (
            str(event.get_group_id() or "").strip()
            if callable(getattr(event, "get_group_id", None))
            else ""
        )
        is_group = bool(raw_group_id)
        target_id = (
            raw_group_id
            if is_group
            else (
                str(event.get_sender_id() or "").strip()
                if callable(getattr(event, "get_sender_id", None))
                else ""
            )
        )
        send_group_msg = getattr(bot, "send_group_msg", None) if bot is not None else None
        send_private_msg = getattr(bot, "send_private_msg", None) if bot is not None else None
        has_onebot_send = callable(send_group_msg) if is_group else callable(send_private_msg)

        if (
            bot is not None
            and has_onebot_send
            and callable(parse_onebot_json)
            and target_id
            and target_id.isascii()
            and target_id.isdigit()
        ):
            try:
                segs = await parse_onebot_json(img_chain)
                if not segs:
                    logger.warning(
                        "Planet OneBot image conversion produced empty segments, falling back to text."
                    )
                    return False, None
                routing_params: dict[str, Any] = {}
                raw_msg = getattr(getattr(event, "message_obj", None), "raw_message", None)
                if isinstance(raw_msg, dict) and raw_msg.get("self_id"):
                    routing_params["self_id"] = raw_msg["self_id"]
                if is_group:
                    resp = await send_group_msg(
                        group_id=int(target_id),
                        message=segs,
                        **routing_params,
                    )
                else:
                    resp = await send_private_msg(
                        user_id=int(target_id),
                        message=segs,
                        **routing_params,
                    )
            except Exception as exc:
                logger.warning(
                    "Planet image send failed, falling back to text: %s",
                    redact_secrets(str(exc)),
                )
                return False, None

            msg_id: str | None = None
            if isinstance(resp, dict) and resp.get("message_id") is not None:
                candidate = str(resp["message_id"]).strip()
                if candidate:
                    msg_id = candidate

            if isinstance(event, AstrMessageEvent):
                try:
                    await AstrMessageEvent.send(event, img_chain)
                except Exception as exc:
                    logger.debug(
                        "Planet base AstrMessageEvent.send trace/metric hook failed: %s",
                        redact_secrets(str(exc)),
                    )
            return True, msg_id

        try:
            await event.send(img_chain)
            return True, None
        except Exception as exc:
            logger.warning(
                "Planet image send failed, falling back to text: %s",
                redact_secrets(str(exc)),
            )
            return False, None

    async def _deliver_message(
        self,
        event: AstrMessageEvent,
        msg: PluginMessage,
        *,
        fallback_to_text: bool = True,
    ) -> _DeliveryOutcome:
        umo = str(getattr(event, "unified_msg_origin", "") or "") or None
        if msg.template and self.plugin_config.render_enabled:
            async def _call_html_render(tmpl: str, data: dict[str, Any], options: dict[str, Any] | None) -> str:
                return await self.html_render(tmpl, data, return_url=True, options=options, umo=umo)

            rendered = await self.renderer.render_to_image(msg.template, msg.template_data, _call_html_render)
            if rendered:
                img_comp = Image.fromURL(rendered) if _URL_RE.match(rendered) else Image.fromFileSystem(rendered)
                caption = (msg.caption or "").strip()
                if not caption:
                    try:
                        await event.send(MessageChain([img_comp]))
                        return _DeliveryOutcome(sent_image=True)
                    except Exception as exc:
                        logger.warning("Planet image send failed, falling back to text: %s", redact_secrets(str(exc)))
                else:
                    sent_ok, img_msg_id = await self._send_image_and_capture_message_id(event, img_comp)
                    if sent_ok:
                        if img_msg_id:
                            try:
                                await event.send(MessageChain([Reply(id=img_msg_id), Plain(caption)]))
                                return _DeliveryOutcome(sent_image=True, sent_caption=True)
                            except Exception as exc:
                                logger.warning(
                                    "Planet caption reply send failed, falling back to plain caption: %s",
                                    redact_secrets(str(exc)),
                                )
                        try:
                            await event.send(MessageChain([Plain(caption)]))
                            return _DeliveryOutcome(sent_image=True, sent_caption=True)
                        except Exception as exc:
                            logger.warning(
                                "Planet plain caption send failed after image sent: %s",
                                redact_secrets(str(exc)),
                            )
                            return _DeliveryOutcome(sent_image=True, sent_caption=False)

        if not fallback_to_text:
            return _DeliveryOutcome()

        chain: list[Any] = []
        for url in msg.image_urls:
            chain.append(Image.fromURL(url) if _URL_RE.match(url) else Image.fromFileSystem(url))
        if msg.text:
            chain.append(Plain(msg.text))
        if chain:
            await event.send(MessageChain(chain))
            return _DeliveryOutcome(sent_image=bool(msg.image_urls), sent_text=bool(msg.text))
        return _DeliveryOutcome()

    async def _deliver_result(self, event: AstrMessageEvent, result: HandlerResult) -> None:
        for msg in result.messages:
            await self._deliver_message(event, msg)

    async def _try_deliver_visual_result(
        self,
        event: AstrMessageEvent,
        result: HandlerResult,
        *,
        summary: str,
        summary_without_caption: str | None = None,
        fallback_text: str | None = None,
    ) -> str:
        """Send rendered card image(s) for visual LLM tools, or fall back cleanly to plain text."""
        resolved_fallback = (
            fallback_text
            if fallback_text is not None
            else "\n\n".join(m.text for m in result.messages if (m.text or "").strip())
        )
        template_msgs = [m for m in result.messages if m.template]
        if (
            not template_msgs
            or not self.plugin_config.llm_tools_send_card
            or not self.plugin_config.render_enabled
            or not callable(getattr(event, "send", None))
        ):
            return resolved_fallback

        sent_count = 0
        unsent_texts: list[str] = []
        unsent_captions: list[str] = []
        for msg in result.messages:
            if msg.template:
                outcome = await self._deliver_message(event, msg, fallback_to_text=False)
                if outcome.sent_image:
                    sent_count += 1
                    if (msg.caption or "").strip() and not outcome.sent_caption:
                        unsent_captions.append(msg.caption.strip())
                elif (msg.text or "").strip():
                    unsent_texts.append(msg.text.strip())
            elif (msg.text or "").strip():
                unsent_texts.append(msg.text.strip())

        if sent_count == 0:
            return resolved_fallback

        header = summary_without_caption if (unsent_captions and summary_without_caption) else summary
        parts = [header]
        if unsent_captions:
            parts.append("以下星空码未能单独附发，请在回复中一并提供给用户：\n" + "\n".join(unsent_captions))
        if unsent_texts:
            parts.append("另有部分内容未能发图，请简要补充：\n" + "\n\n".join(unsent_texts))
        return "\n\n".join(parts)

    async def _try_send_poster_images(self, event: AstrMessageEvent, image_urls: list[str]) -> bool:
        """Best-effort send remote http(s) poster images (e.g. community activity cover) without suppressing text."""
        if (
            not image_urls
            or not self.plugin_config.llm_tools_send_card
            or not self.plugin_config.render_enabled
            or not callable(getattr(event, "send", None))
        ):
            return False
        try:
            comps = [Image.fromURL(u.strip()) for u in image_urls if isinstance(u, str) and _URL_RE.match(u.strip())]
            if not comps:
                return False
            await event.send(MessageChain(comps))
            return True
        except Exception as exc:
            logger.warning("Planet poster image send failed: %s", redact_secrets(str(exc)))
            return False

    @filter.event_message_type(filter.EventMessageType.ALL, priority=sys.maxsize - 1)
    async def on_planet_message(self, event: AstrMessageEvent) -> None:
        if not self._is_event_allowed(event):
            return

        ctx = _extract_event_context(event)

        # Check whether another explicit AstrBot CommandFilter / CommandGroupFilter matched.
        has_command_conflict = any(
            any(isinstance(f, (CommandFilter, CommandGroupFilter)) for f in getattr(handler, "event_filters", []))
            for handler in (event.get_extra("activated_handlers", []) or [])
        )
        if has_command_conflict:
            # Credential security guard ALWAYS runs before CommandFilter conflict yield:
            # side-effect-free detection + stop_event() prevents credentials from leaking to the
            # LLM when a conflicting CommandFilter stays silent, while normal commands still yield.
            if self.router.match_credential_command(ctx) is not None:
                event.stop_event()
                if callable(getattr(event, "should_call_llm", None)):
                    event.should_call_llm(True)
                await self._deliver_result(event, self.router.build_credential_intercept_result(ctx))
                return
            return

        try:
            result = await self.router.route(ctx)
        except Exception as exc:
            logger.exception("Planet command failed: %s", redact_secrets(str(exc)))
            event.stop_event()
            if callable(getattr(event, "should_call_llm", None)):
                event.should_call_llm(True)
            await event.send(MessageChain([Plain(f"星布谷地指令处理出错：{redact_secrets(str(exc))}")]))
            return

        if result is None:
            # Recover host LLM wake state when adapter (e.g. aiocqhttp get_group_member_info
            # failure) dropped a genuine top-level @bot segment before WakingCheckStage ran.
            is_stopped_fn = getattr(event, "is_stopped", None)
            is_stopped = bool(is_stopped_fn()) if callable(is_stopped_fn) else bool(getattr(event, "stopped", False))
            if (
                ctx.is_group
                and not is_stopped
                and not getattr(event, "is_at_or_wake_command", False)
                and _has_dropped_raw_at_bot(event)
            ):
                if any(
                    contains_sensitive_credential(text)
                    for text in _extract_effective_message_texts(event, ctx)
                ):
                    event.stop_event()
                    if callable(getattr(event, "should_call_llm", None)):
                        event.should_call_llm(True)
                    await self._deliver_result(
                        event,
                        HandlerResult.plain(
                            "检测到消息中包含疑似 Cookie 或认证凭据，已拦截且未发往模型；"
                            "请勿在群聊中发送个人 Cookie/令牌，如已误发请尽快撤回并重置。"
                        ),
                    )
                    return
                event.is_at_or_wake_command = True
                event.is_wake = True
            return

        event.stop_event()
        if callable(getattr(event, "should_call_llm", None)):
            event.should_call_llm(True)
        await self._deliver_result(event, result)

    # =========================================================================
    # Public LLM Tools (strictly read-only public game/community queries;
    # NO account-binding, write/publish, or Miyoushe personal-account tools!)
    # =========================================================================

    @filter.on_llm_request()
    async def on_planet_llm_request(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        """Hide all planet_* LLM tools when the scope or group @bot/reply gate is not satisfied."""
        if self._is_llm_tool_allowed(event) or req.func_tool is None:
            return
        remaining = [tool for tool in req.func_tool.tools if tool.name not in PLANET_LLM_TOOL_NAMES]
        if len(remaining) != len(req.func_tool.tools):
            req.func_tool = ToolSet(remaining)

    @filter.llm_tool(name="planet_search_codex")
    async def planet_search_codex(self, event: AstrMessageEvent, query: str = "") -> str | CallToolResult:
        """查询《星布谷地》图鉴详情卡片（物品、生物、家具、服饰、作物、花卉或菜谱综合检索）。

        Args:
            query(string): 要查询的物品、生物、家具、服饰、作物或图鉴名称（支持模糊搜索与常见别名）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        q, err = _validate_str_arg(query, "query")
        if err is not None:
            return err
        assert q is not None
        if not q:
            return self.router.build_codex_detail_result("", cmd_alias="图鉴").messages[0].text
        card_res = self.router.build_codex_detail_result(q, cmd_alias="图鉴")
        fallback = self.catalog.search_unified_summary(q)
        if not any(m.template for m in card_res.messages):
            return fallback
        td = card_res.messages[0].template_data
        title = str(td.get("title") or q)
        subtitle = str(td.get("subtitle") or "").strip()
        sub_part = f"（{subtitle}）" if subtitle else ""
        summary = (
            f"已直接发送《星布谷地》图鉴卡片「{title}」{sub_part}，"
            "请只简短自然地回应一句即可，不要重复展开卡片中的全部属性。"
        )
        return await self._try_deliver_visual_result(
            event, card_res, summary=summary, fallback_text=fallback
        )

    @filter.llm_tool(name="planet_list_codex")
    async def planet_list_codex(
        self, event: AstrMessageEvent, category: str = "", page: int = 1
    ) -> str | CallToolResult:
        """查看《星布谷地》各类图鉴整表卡片（海洋生物、海岸生物、陆地生物、花卉杂交全流程、友邻、菜谱、家具、服饰、星屿星海地图）。

        Args:
            category(string): 图鉴分类名称，支持：海洋生物、海岸生物、陆地生物、花卉、友邻、菜谱、家具、服饰、星屿。
            page(number): 可选，页码（从 1 开始，默认 1；花卉全流程与星屿地图无需翻页）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        raw_cat, err = _validate_str_arg(category, "category")
        if err is not None:
            return err
        assert raw_cat is not None
        if not raw_cat:
            return (
                "请指定要查看的图鉴分类。"
                "可选分类：海洋生物、海岸生物、陆地生物、花卉、友邻、菜谱、家具、服饰、星屿。"
            )
        cleaned = raw_cat
        for suffix in ("列表", "图鉴"):
            if cleaned.endswith(suffix) and len(cleaned) > len(suffix):
                cleaned = cleaned[: -len(suffix)].strip()
        norm_cat = _CODEX_LIST_CATEGORY_MAP.get(cleaned) or _CODEX_LIST_CATEGORY_MAP.get(cleaned.lower())
        if not norm_cat:
            return (
                f"不支持的图鉴分类「{raw_cat}」。"
                "可选分类：海洋生物、海岸生物、陆地生物、花卉、友邻、菜谱、家具、服饰、星屿。"
            )
        page_no = _coerce_page(page, 1)
        card_res = self.router.build_codex_list_result(norm_cat, page_no)
        if not any(m.template for m in card_res.messages):
            return "\n\n".join(m.text for m in card_res.messages if m.text)
        if norm_cat == "星屿":
            summary = (
                f"已直接发送《星布谷地》星海地图卡片（共 {len(card_res.messages)} 个星区），"
                "请只简短自然地回应一句即可，不要重复展开全部岛屿列表。"
            )
        else:
            td = card_res.messages[0].template_data
            title = str(td.get("title") or f"{norm_cat}列表")
            subtitle = str(td.get("subtitle") or "").strip()
            sub_part = f"（{subtitle}）" if subtitle else ""
            summary = (
                f"已直接发送《星布谷地》{title}卡片{sub_part}，"
                "请只简短自然地回应一句即可，不要重复展开全部列表。"
            )
        return await self._try_deliver_visual_result(event, card_res, summary=summary)

    @filter.llm_tool(name="planet_search_recipe")
    async def planet_search_recipe(self, event: AstrMessageEvent, query: str = "") -> str | CallToolResult:
        """查询《星布谷地》菜谱详情卡片，或根据菜名关键词/食材反查带完整配方的菜谱候选卡片（支持蔬菜类/水果类/鱼类等通用分类）。

        Args:
            query(string): 菜谱名称或食材名称（例如：清炖草鱼汤、蛋糕、谷物粥、竹笋、番茄）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        q, err = _validate_str_arg(query, "query")
        if err is not None:
            return err
        assert q is not None
        res = self.catalog.find_recipe_or_by_ingredient(q)
        if res["mode"] == "empty":
            return self.router.build_recipe_result("").messages[0].text
        if res["mode"] == "detail" and res["recipe"]:
            r = res["recipe"]
            ings = format_recipe_ingredients(r)
            buff = r.get("buff") or {}
            buff_txt = (
                f"{buff.get('name', '')}{buff.get('tier', '')}"
                if isinstance(buff, dict) and buff.get("name")
                else "-"
            )
            stamina_str = "-" if r.get("stamina") is None else str(r["stamina"])
            fallback = (
                f"【菜谱 · {r['name']}】分类：{r.get('category') or '-'}｜厨具：{r.get('cooker') or '-'}｜"
                f"体力：{stamina_str}｜品质：{grade_name(r.get('quality'), 'SAB')}｜效果：{buff_txt}\n"
                f"所需食材：{ings}\n介绍：{r.get('description') or '-'}"
            )
            card_res = self.router.build_recipe_result(q)
            summary = (
                f"已直接发送《星布谷地》菜谱详情卡片「{r['name']}」，"
                "请只简短自然地回应一句即可，不要重复展开全部配方与属性。"
            )
            return await self._try_deliver_visual_result(
                event, card_res, summary=summary, fallback_text=fallback
            )
        matches = res["matches"]
        if not matches:
            return f"未找到与「{q}」匹配的菜谱或食材。"
        lines = [f"【含「{q}」的菜谱（共 {len(matches)} 道）】"]
        for r in matches[:15]:
            stamina_str = "-" if r.get("stamina") is None else str(r["stamina"])
            ing_str = format_recipe_ingredients(r)
            lines.append(
                f"- {r['name']}（{r.get('category') or '-'} / {r.get('cooker') or '-'} / 体力{stamina_str}）｜配方：{ing_str}"
            )
        fallback = "\n".join(lines)
        card_res = self.router.build_recipe_result(q)
        summary = (
            f"已直接发送《星布谷地》含「{q}」的菜谱候选卡片（共 {len(matches)} 道，已附完整配方），"
            "请只简短自然地回应一句即可，不要重复展开全部列表。"
        )
        return await self._try_deliver_visual_result(
            event, card_res, summary=summary, fallback_text=fallback
        )

    @filter.llm_tool(name="planet_search_flower")
    async def planet_search_flower(
        self, event: AstrMessageEvent, flower_name: str = "", mode: str = "hybrid"
    ) -> str | CallToolResult:
        """查询《星布谷地》花卉属性与聚焦杂交流程图，或查询星光小站特色花卉种子与星空码。

        Args:
            flower_name(string): 花卉名称（例如：白冰凌花、红冰凌花、黄向日葵；mode=seed 查特色花卉种子时可留空查看全部）。
            mode(string): 可选，查询模式：hybrid（默认，查询花卉属性并发送杂交流程图）或 seed（查询特色花卉种子纯文本星空码）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        q, err = _validate_str_arg(flower_name, "flower_name")
        if err is not None:
            return err
        norm_mode, err = _validate_enum_arg(
            mode,
            "mode",
            _FLOWER_MODE_MAP,
            label="花卉查询模式",
            options_hint="可选模式：hybrid（花卉属性与杂交流程图）、seed（特色花卉种子与星空码）。",
        )
        if err is not None:
            return err
        assert q is not None and norm_mode is not None
        if norm_mode == "seed":
            try:
                return await self.community.get_featured_flower_seeds(q)
            except Exception as exc:
                return f"读取花卉种子失败：{redact_secrets(str(exc))}"
        card_res = self.router.build_flower_detail_result(q)
        if not any(msg.template for msg in card_res.messages):
            return "\n\n".join(msg.text for msg in card_res.messages if msg.text)
        td = card_res.messages[0].template_data
        title = str(td.get("title") or f"花卉 · {q}")
        summary = (
            f"已直接发送《星布谷地》{title}杂交培育路线图，"
            "请只简短自然地回应一句即可，不要重复展开全部杂交步骤。"
        )
        return await self._try_deliver_visual_result(event, card_res, summary=summary)

    @filter.llm_tool(name="planet_search_neighbor")
    async def planet_search_neighbor(self, event: AstrMessageEvent, name: str = "") -> str | CallToolResult:
        """查询《星布谷地》友邻好感档案、能力、生日倒计时与赠礼喜好攻略卡片。

        Args:
            name(string): 友邻名字或昵称别名（例如：云果、缇卡、热贝尔）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        q, err = _validate_str_arg(name, "name")
        if err is not None:
            return err
        assert q is not None
        card_res = self.router.build_neighbor_result(q)
        if not any(msg.template for msg in card_res.messages):
            return "\n\n".join(msg.text for msg in card_res.messages if msg.text)
        title = str(card_res.messages[0].template_data.get("title") or q)
        summary = (
            f"已直接发送《星布谷地》友邻「{title}」好感档案与送礼攻略卡片，"
            "请只简短自然地回应一句即可，不要重复展开全部档案内容。"
        )
        return await self._try_deliver_visual_result(event, card_res, summary=summary)

    @filter.llm_tool(name="planet_search_island")
    async def planet_search_island(
        self, event: AstrMessageEvent, query: str = "", mode: str = "auto"
    ) -> str | CallToolResult:
        """查询《星布谷地》星屿单岛物种产出图鉴卡、按材料/特产反查所在星屿，或查看三区星海总图。

        Args:
            query(string): 星屿名称或特产/材料名称（例如：夜栀之屿、竹音流水之屿、龙血木、竹子；mode=list 时可留空）。
            mode(string): 可选，查询模式：auto（默认，先查单岛图鉴，未命中则按特产反查）、island（仅单岛图鉴）、specialty（仅按特产/物种反查）、list（三区星海地图）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        q, err = _validate_str_arg(query, "query")
        if err is not None:
            return err
        norm_mode, err = _validate_enum_arg(
            mode,
            "mode",
            _ISLAND_MODE_MAP,
            label="星屿查询模式",
            options_hint="可选模式：auto（自动识别单岛或特产）、island（单岛图鉴）、specialty（按特产/材料反查）、list（三区星海地图）。",
        )
        if err is not None:
            return err
        assert q is not None and norm_mode is not None
        if norm_mode == "list":
            card_res = self.router.build_island_list_result()
            summary = (
                f"已直接发送《星布谷地》星海地图卡片（共 {len(card_res.messages)} 个星区），"
                "请只简短自然地回应一句即可，不要重复展开全部岛屿列表。"
            )
            return await self._try_deliver_visual_result(event, card_res, summary=summary)
        if norm_mode == "specialty":
            return self.router.build_island_specialty_result(q).messages[0].text
        if norm_mode == "island":
            card_res = self.router.build_island_detail_result(q)
            if not any(msg.template for msg in card_res.messages):
                return "\n\n".join(msg.text for msg in card_res.messages if msg.text)
            title = str(card_res.messages[0].template_data.get("title") or q)
            summary = (
                f"已直接发送《星布谷地》{title}图鉴卡片，"
                "请只简短自然地回应一句即可，不要重复展开全部物种列表。"
            )
            return await self._try_deliver_visual_result(event, card_res, summary=summary)

        if not q:
            return self.router.build_island_detail_result("").messages[0].text
        card_res = self.router.build_island_detail_result(q)
        if any(msg.template for msg in card_res.messages):
            title = str(card_res.messages[0].template_data.get("title") or q)
            summary = (
                f"已直接发送《星布谷地》{title}图鉴卡片，"
                "请只简短自然地回应一句即可，不要重复展开全部物种列表。"
            )
            return await self._try_deliver_visual_result(event, card_res, summary=summary)
        by_sp = self.catalog.search_islands_by_specialty(q)
        if by_sp:
            return f"【星屿特产反查：{q}】\n" + "\n".join(by_sp)
        return f"未找到与「{q}」匹配的星屿或特产。"

    @filter.llm_tool(name="planet_query_guide")
    async def planet_query_guide(self, event: AstrMessageEvent, query: str = "") -> str | CallToolResult:
        """查询《星布谷地》公测前 7 天开荒攻略清单与避坑建议（纯文本口语回复）。

        Args:
            query(string): 天数或关键词（例如：第1天、露卡树、杂交；留空返回 7 天总览）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        q, err = _validate_str_arg(query, "query")
        if err is not None:
            return err
        assert q is not None
        guides = self.catalog.query_guides(q)
        if not guides:
            return f"未找到与「{q}」相关的开荒攻略。"
        selected = guides if not q else guides[:3]
        lines = []
        for g in selected:
            tasks = "；".join(t.get("title", "") for t in (g.get("tasks") or []))
            pitfalls = "；".join(g.get("pitfalls") or [])
            lines.append(f"【{g['name']}】任务：{tasks}｜避坑：{pitfalls}")
        return "\n".join(lines)

    @filter.llm_tool(name="planet_query_veg_price")
    async def planet_query_veg_price(
        self, event: AstrMessageEvent, crop: str = "", page: int = 1
    ) -> str | CallToolResult:
        """查询《星布谷地》星光小站今日菜价排行图与轮次刷新倒计时。

        Args:
            crop(string): 可选，按农作物名筛选（例如：番茄、小麦；留空返回全部前排作物）。
            page(number): 可选，页码（从 1 开始，默认 1）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        kw, err = _validate_str_arg(crop, "crop")
        if err is not None:
            return err
        assert kw is not None
        page_no = _coerce_page(page, 1)
        card_res = await self.router.build_veg_price_result(kw, image_mode=True, page_no=page_no)
        if not any(msg.template for msg in card_res.messages):
            return "\n\n".join(msg.text for msg in card_res.messages if msg.text)
        td = card_res.messages[0].template_data
        title = str(td.get("title") or "今日菜价")
        subtitle = str(td.get("subtitle") or "").strip()
        sub_part = f"（{subtitle}）" if subtitle else ""
        summary = (
            f"已直接发送《星布谷地》{title}排行图{sub_part}，"
            "请只简短自然地回应一句即可，不要重复展开全部列表。"
        )
        return await self._try_deliver_visual_result(event, card_res, summary=summary)

    @filter.llm_tool(name="planet_query_shop")
    async def planet_query_shop(
        self,
        event: AstrMessageEvent,
        keyword: str = "",
        mode: str = "dedup",
        page: int = 1,
    ) -> str | CallToolResult:
        """查询《星布谷地》星光小站格连商店在售商品看板截图与可复制星空码，或查询小栖地相关商品汇总。

        Args:
            keyword(string): 可选，商品名关键词（留空返回在售汇总）。
            mode(string): 可选，查询模式：dedup（默认，去重商店看板截图+星空码）、detail（未去重完整详细看板截图+星空码）、habitat（小栖地相关商品纯文本汇总）。
            page(number): 可选，页码（从 1 开始，默认 1，仅对 dedup/detail 模式生效）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        kw, err = _validate_str_arg(keyword, "keyword")
        if err is not None:
            return err
        norm_mode, err = _validate_enum_arg(
            mode,
            "mode",
            _SHOP_MODE_MAP,
            label="商店查询模式",
            options_hint="可选模式：dedup（去重商店看板截图+星空码）、detail（未去重完整详细看板截图+星空码）、habitat（小栖地相关商品汇总）。",
        )
        if err is not None:
            return err
        assert kw is not None and norm_mode is not None
        if norm_mode == "habitat":
            try:
                return await self.community.get_shop_habitat_summary()
            except Exception as exc:
                return f"读取小栖地商品失败：{redact_secrets(str(exc))}"
        dedup = norm_mode == "dedup"
        page_no = _coerce_page(page, 1)
        card_res = await self.router.build_shop_result(keyword=kw, page_no=page_no, dedup=dedup)
        if not any(msg.template for msg in card_res.messages):
            return "\n\n".join(msg.text for msg in card_res.messages if msg.text)
        msg = card_res.messages[0]
        td = msg.template_data
        title = str(td.get("title") or "格连商店")
        subtitle = str(td.get("subtitle") or "").strip()
        groups = td.get("groups") or []
        star_codes = {
            str(g.get("star_code") or "").strip().upper()
            for g in groups
            if isinstance(g, dict) and str(g.get("star_code") or "").strip()
        }
        plain_meta = f"{subtitle}，共 {len(groups)} 组" if subtitle else f"共 {len(groups)} 组"
        summary_no_cap = (
            f"已直接发送《星布谷地》{title}截图（{plain_meta}），"
            "请只简短自然地回应一句即可，不要重复展开全部列表。"
        )
        if (msg.caption or "").strip() and star_codes:
            meta_txt = f"{subtitle}，共 {len(star_codes)} 组" if subtitle else f"共 {len(star_codes)} 组"
            summary = (
                f"已直接发送《星布谷地》{title}截图与可复制星空码（{meta_txt}），"
                "请只简短自然地回应一句即可，不要重复展开全部列表。"
            )
        else:
            summary = summary_no_cap
        return await self._try_deliver_visual_result(
            event, card_res, summary=summary, summary_without_caption=summary_no_cap
        )

    @filter.llm_tool(name="planet_query_trade")
    async def planet_query_trade(
        self,
        event: AstrMessageEvent,
        kind: str = "寄售",
        keyword: str = "",
        page: int = 1,
    ) -> str | CallToolResult:
        """查询《星布谷地》星光小站寄售或求购市场卡片列表（只读）。

        Args:
            kind(string): 交易类型，支持 寄售（或 consignment）与 求购（或 wanted），默认 寄售。
            keyword(string): 可选，按物品名称筛选（留空返回全部）。
            page(number): 可选，页码（从 1 开始，默认 1）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        norm_kind, err = _validate_enum_arg(
            kind,
            "kind",
            _TRADE_KIND_MAP,
            label="交易类型",
            options_hint="请指定「寄售」（consignment）或「求购」（wanted）。",
        )
        if err is not None:
            return err
        kw, err = _validate_str_arg(keyword, "keyword")
        if err is not None:
            return err
        assert norm_kind is not None and kw is not None
        page_no = _coerce_page(page, 1)
        card_res = await self.router.build_trade_list_result(norm_kind, keyword=kw, page_no=page_no)
        if not any(msg.template for msg in card_res.messages):
            return "\n\n".join(msg.text for msg in card_res.messages if msg.text)
        td = card_res.messages[0].template_data
        title = str(td.get("title") or norm_kind)
        subtitle = str(td.get("subtitle") or "").strip()
        sub_part = f"（{subtitle}）" if subtitle else ""
        summary = (
            f"已直接发送《星布谷地》{title}列表卡片{sub_part}，"
            "请只简短自然地回应一句即可，不要重复展开全部列表。"
        )
        return await self._try_deliver_visual_result(event, card_res, summary=summary)

    @filter.llm_tool(name="planet_query_community")
    async def planet_query_community(
        self,
        event: AstrMessageEvent,
        topic: str = "",
        query: str = "",
    ) -> str | CallToolResult:
        """查询《星布谷地》星光小站公开社区信息（只读：联机组队、巨物排行榜、社区活动、谷地工坊、邀请码互助、知识问答）。

        Args:
            topic(string): 查询主题：team（联机组队）、ranking（巨物排行）、activity（社区活动）、workshop（谷地工坊）、invites（邀请码互助）、qa（星谷知识问答）。
            query(string): 可选筛选词：ranking 为物种名，activity 为活动编号或关键词，workshop 为筛选词，qa 为具体问题。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        raw_topic, err = _validate_str_arg(topic, "topic")
        if err is not None:
            return err
        q, err = _validate_str_arg(query, "query")
        if err is not None:
            return err
        assert raw_topic is not None and q is not None
        if not raw_topic:
            return (
                "请指定要查询的社区主题。"
                "可选主题：team（联机组队）、ranking（巨物排行）、activity（社区活动）、workshop（谷地工坊）、invites（邀请码）、qa（知识问答）。"
            )
        norm_topic = _COMMUNITY_TOPIC_MAP.get(raw_topic) or _COMMUNITY_TOPIC_MAP.get(raw_topic.lower())
        if not norm_topic:
            return (
                f"不支持的社区查询主题「{raw_topic}」。"
                "可选主题：team（联机组队）、ranking（巨物排行）、activity（社区活动）、workshop（谷地工坊）、invites（邀请码）、qa（知识问答）。"
            )

        if norm_topic == "invites":
            try:
                return await self.community.list_invites()
            except Exception as exc:
                return f"读取邀请码失败：{redact_secrets(str(exc))}"
        if norm_topic == "qa":
            qa_views = _extract_effective_message_texts(event, _extract_event_context(event))
            return await self.community.ask_ai_qa(q, extra_texts=qa_views)

        llm_scope_key = _event_snapshot_scope_key(event, namespace="llm")
        if norm_topic == "team":
            card_res = await self.router.build_team_list_result(
                scope_key=llm_scope_key,
                record_snapshot=False,
                from_llm=True,
            )
        elif norm_topic == "ranking":
            card_res = await self.router.build_ranking_result(q or None)
        elif norm_topic == "workshop":
            card_res = await self.router.build_workshop_result(q)
        else:  # activity
            num_candidate = q[1:].strip() if q.startswith("#") else q
            if (
                num_candidate
                and len(num_candidate) <= 6
                and num_candidate.isascii()
                and num_candidate.isdigit()
                and int(num_candidate) >= 1
            ):
                detail_res = await self.router.build_activity_detail_result(
                    int(num_candidate),
                    scope_key=llm_scope_key,
                    record_snapshot=True,
                    from_llm=True,
                )
                msg = detail_res.messages[0]
                if msg.image_urls and await self._try_send_poster_images(event, msg.image_urls):
                    return f"已附带发送社区活动海报图，以下为活动详情，请简明转述关键信息：\n{msg.text}"
                return msg.text
            card_res = (
                await self.router.build_activity_search_result(
                    q,
                    scope_key=llm_scope_key,
                    record_snapshot=False,
                )
                if q
                else await self.router.build_activity_list_result(
                    scope_key=llm_scope_key,
                    record_snapshot=True,
                    from_llm=True,
                )
            )

        if not any(msg.template for msg in card_res.messages):
            return "\n\n".join(msg.text for msg in card_res.messages if msg.text)
        td = card_res.messages[0].template_data
        title = str(td.get("title") or norm_topic)
        subtitle = str(td.get("subtitle") or "").strip()
        sub_part = f"（{subtitle}）" if subtitle else ""
        summary = (
            f"已直接发送《星布谷地》{title}卡片{sub_part}，"
            "请只简短自然地回应一句即可，不要重复展开全部列表。"
        )
        return await self._try_deliver_visual_result(event, card_res, summary=summary)

    @filter.llm_tool(name="planet_query_codes")
    async def planet_query_codes(self, event: AstrMessageEvent) -> str | CallToolResult:
        """查询《星布谷地》当前所有生效中的官方兑换码、奖励与有效期（纯文本口语回复）。"""
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        active, _ = await self.catalog.get_active_codes()
        if not active:
            return "当前暂无生效中的官方兑换码。"
        return "\n".join(
            [
                "【星布谷地有效兑换码】",
                *(
                    f"- {c.code}{f'【{c.server}】' if c.server else ''}：{c.reward}"
                    f"{f'（有效至 {c.valid_until}）' if c.valid_until else ''}"
                    for c in active
                ),
            ]
        )

    @filter.llm_tool(name="planet_query_news")
    async def planet_query_news(self, event: AstrMessageEvent, kind: str = "all") -> str | CallToolResult:
        """查询米游社《星布谷地》公开官方公告、社区热帖与攻略帖（免 Cookie 公开查询，纯文本口语回复）。

        Args:
            kind(string): 资讯分类，支持 all（综合）、official（官方公告）、hot（社区热帖）、guide（精品攻略）。
        """
        if not self._is_llm_tool_allowed(event):
            return _disallowed_tool_result()
        normalized, err = _validate_enum_arg(
            kind,
            "kind",
            _NEWS_KIND_MAP,
            label="资讯分类",
            options_hint="可选分类：all（综合）、official（官方公告）、hot（社区热帖）、guide（精品攻略）。",
        )
        if err is not None:
            return err
        assert normalized is not None
        res = await self.community.query_public_news(kind=normalized, limit=3)
        items = res.data or []
        if not items:
            return "当前暂无最新米游社资讯或上游接口暂不可用。"
        lines = [f"【米游社星布谷地资讯（{res.meta.source_name}）】"]
        for n in items:
            ts_txt = format_short_time(n.published_at)
            ts_part = f" ({ts_txt})" if ts_txt else ""
            lines.append(f"- [{n.kind}] {n.title}{ts_part}\n  {n.summary}\n  {n.url}")
        return "\n".join(lines)
