"""Native AstrBot v4 plugin entrypoint for astrbot_plugin_planet (星布谷地助手)."""

from __future__ import annotations

import re
import sys
from pathlib import Path
from typing import Any, NamedTuple

from astrbot.api import AstrBotConfig, logger
from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.message_components import At, Image, Plain, Reply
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
from .planet.scope import (
    is_group_event_session_matching,
    normalize_group_push_umo,
    normalize_platform_name,
    parse_umo,
)
from .planet.services.account import AccountService
from .planet.services.catalog import (
    CatalogService,
    calc_birthday_countdown,
    format_recipe_ingredients,
    grade_name,
)
from .planet.services.community import CommunityService, format_short_time
from .planet.services.mys_account import MysAccountService
from .planet.services.reminder import ReminderService
from .planet.sources.manager import DataSourceManager
from .planet.sources.site_api import SiteApiClient
from .planet.storage import JsonStore, redact_secrets

_URL_RE = re.compile(r"^https?://", re.I)

PLANET_LLM_TOOL_NAMES: frozenset[str] = frozenset(
    {
        "planet_search_codex",
        "planet_search_recipe",
        "planet_search_flower",
        "planet_search_neighbor",
        "planet_search_island",
        "planet_query_guide",
        "planet_query_veg_price",
        "planet_query_shop",
        "planet_query_codes",
        "planet_query_news",
    }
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
        logger.info(
            "astrbot_plugin_planet v%s initialized (groups=%s, render_backend=%s, account_binding=%s, mys_account_commands=%s, mock=%s)",
            __version__,
            self.plugin_config.enabled_groups or "ALL",
            self.plugin_config.render_backend,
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

    async def _deliver_message(self, event: AstrMessageEvent, msg: PluginMessage) -> None:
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
                        return
                    except Exception as exc:
                        logger.warning("Planet image send failed, falling back to text: %s", redact_secrets(str(exc)))
                else:
                    sent_ok, img_msg_id = await self._send_image_and_capture_message_id(event, img_comp)
                    if sent_ok:
                        if img_msg_id:
                            try:
                                await event.send(MessageChain([Reply(id=img_msg_id), Plain(caption)]))
                                return
                            except Exception as exc:
                                logger.warning(
                                    "Planet caption reply send failed, falling back to plain caption: %s",
                                    redact_secrets(str(exc)),
                                )
                        try:
                            await event.send(MessageChain([Plain(caption)]))
                        except Exception as exc:
                            logger.warning(
                                "Planet plain caption send failed after image sent: %s",
                                redact_secrets(str(exc)),
                            )
                        return

        chain: list[Any] = []
        for url in msg.image_urls:
            chain.append(Image.fromURL(url) if _URL_RE.match(url) else Image.fromFileSystem(url))
        if msg.text:
            chain.append(Plain(msg.text))
        if chain:
            await event.send(MessageChain(chain))

    async def _deliver_result(self, event: AstrMessageEvent, result: HandlerResult) -> None:
        for msg in result.messages:
            await self._deliver_message(event, msg)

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
            return

        event.stop_event()
        if callable(getattr(event, "should_call_llm", None)):
            event.should_call_llm(True)
        await self._deliver_result(event, result)

    # =========================================================================
    # Public LLM Tools (strictly read-only public game/community queries;
    # NO Miyoushe personal-account tools are registered here!)
    # =========================================================================

    @filter.on_llm_request()
    async def on_planet_llm_request(self, event: AstrMessageEvent, req: ProviderRequest) -> None:
        """Hide all planet_* LLM tools from the model when the current scope is not allowed."""
        if self._is_event_allowed(event) or req.func_tool is None:
            return
        remaining = [tool for tool in req.func_tool.tools if tool.name not in PLANET_LLM_TOOL_NAMES]
        if len(remaining) != len(req.func_tool.tools):
            req.func_tool = ToolSet(remaining)

    @filter.llm_tool(name="planet_search_codex")
    async def planet_search_codex(self, event: AstrMessageEvent, query: str) -> str | CallToolResult:
        """查询《星布谷地》图鉴信息（物品、生物、家具、服饰、作物、花卉或菜谱综合检索）。

        Args:
            query(string): 要查询的物品、生物、家具、服饰、作物或图鉴名称（支持模糊搜索与常见别名）。
        """
        if not self._is_event_allowed(event):
            return _disallowed_tool_result()
        return self.catalog.search_unified_summary(query)

    @filter.llm_tool(name="planet_search_recipe")
    async def planet_search_recipe(self, event: AstrMessageEvent, query: str) -> str | CallToolResult:
        """查询《星布谷地》菜谱详情，或根据食材反查可制作的菜谱（支持蔬菜类/水果类/鱼类等通用分类）。

        Args:
            query(string): 菜谱名称或食材名称（例如：清炖草鱼汤、竹笋、番茄）。
        """
        if not self._is_event_allowed(event):
            return _disallowed_tool_result()
        res = self.catalog.find_recipe_or_by_ingredient(query)
        if res["mode"] == "detail" and res["recipe"]:
            r = res["recipe"]
            ings = format_recipe_ingredients(r)
            buff = r.get("buff") or {}
            buff_txt = f"{buff.get('name', '')}{buff.get('tier', '')}" if isinstance(buff, dict) and buff.get("name") else "-"
            stamina_str = "-" if r.get("stamina") is None else str(r["stamina"])
            return (
                f"【菜谱 · {r['name']}】分类：{r.get('category') or '-'}｜厨具：{r.get('cooker') or '-'}｜"
                f"体力：{stamina_str}｜品质：{grade_name(r.get('quality'), 'SAB')}｜效果：{buff_txt}\n"
                f"所需食材：{ings}\n介绍：{r.get('description') or '-'}"
            )
        matches = res["matches"]
        if not matches:
            return f"未找到与「{query}」匹配的菜谱或食材。"
        lines = [f"【含「{query}」的菜谱（共 {len(matches)} 道）】"]
        for r in matches[:15]:
            stamina_str = "-" if r.get("stamina") is None else str(r["stamina"])
            ing_str = format_recipe_ingredients(r)
            lines.append(
                f"- {r['name']}（{r.get('category') or '-'} / {r.get('cooker') or '-'} / 体力{stamina_str}）｜配方：{ing_str}"
            )
        return "\n".join(lines)

    @filter.llm_tool(name="planet_search_flower")
    async def planet_search_flower(self, event: AstrMessageEvent, flower_name: str) -> str | CallToolResult:
        """查询《星布谷地》花卉图鉴属性与杂交培育路线。

        Args:
            flower_name(string): 花卉名称（例如：白冰凌花、红冰凌花、黄向日葵）。
        """
        if not self._is_event_allowed(event):
            return _disallowed_tool_result()
        hit, _ = self.catalog.find_flower_and_chart(flower_name)
        if not hit:
            return f"未找到花卉「{flower_name}」。"
        recipes = self.catalog.get_flower_recipes_text(hit.get("family") or "", hit.get("name"))
        lines = [
            f"【花卉 · {hit['name']}】花种：{hit.get('family', '-')}｜颜色：{'、'.join(hit.get('colors') or [])}｜品质：{grade_name(hit.get('grade'))}｜产地：{hit.get('area', '-')}",
        ]
        if recipes:
            lines.append("杂交路线：")
            lines.extend(recipes)
        return "\n".join(lines)

    @filter.llm_tool(name="planet_search_neighbor")
    async def planet_search_neighbor(self, event: AstrMessageEvent, name: str) -> str | CallToolResult:
        """查询《星布谷地》友邻好感档案、能力、生日倒计时与赠礼喜好攻略。

        Args:
            name(string): 友邻名字或昵称别名（例如：云果、缇卡、热贝尔）。
        """
        if not self._is_event_allowed(event):
            return _disallowed_tool_result()
        n = self.catalog.find_neighbor(name)
        if not n:
            return f"未找到友邻「{name}」。"
        _, bd_cd = calc_birthday_countdown(str(n.get("birthday") or ""))
        g = n.get("giftGuide") or {}
        return (
            f"【友邻 · {n['name']}】出身：{n.get('origin', '-')}｜职业：{n.get('job', '-')}｜生日：{n.get('birthday', '-')}（{bd_cd}）\n"
            f"能力：{n.get('intro_title', '-')}\n"
            f"送礼攻略：功能={g.get('功能', '-')}；喜爱={g.get('喜爱', '-')}；好感={g.get('好感', '-')}；反感={g.get('反感', '-')}"
        )

    @filter.llm_tool(name="planet_search_island")
    async def planet_search_island(self, event: AstrMessageEvent, query: str) -> str | CallToolResult:
        """查询《星布谷地》星屿单岛物种产出，或按材料/特产反查所在星屿。

        Args:
            query(string): 星屿名称或特产/材料名称（例如：夜栀之屿、竹音流水之屿、龙血木、竹子）。
        """
        if not self._is_event_allowed(event):
            return _disallowed_tool_result()
        single = self.catalog.find_island(query)
        if single:
            isl = single["island"]
            species = "、".join(s["name"] for s in single["species"])
            return (
                f"【{single['region_title']} · {isl['name']}】编号：{isl['no']}｜类型：{isl['type']}｜特产：{isl['specialty']}\n"
                f"产出物种：{species}"
            )
        by_sp = self.catalog.search_islands_by_specialty(query)
        if by_sp:
            return f"【星屿特产反查：{query}】\n" + "\n".join(by_sp)
        return f"未找到与「{query}」匹配的星屿或特产。"

    @filter.llm_tool(name="planet_query_guide")
    async def planet_query_guide(self, event: AstrMessageEvent, query: str = "") -> str | CallToolResult:
        """查询《星布谷地》公测前 7 天开荒攻略清单与避坑建议。

        Args:
            query(string): 天数或关键词（例如：第1天、露卡树、杂交；留空返回 7 天总览）。
        """
        if not self._is_event_allowed(event):
            return _disallowed_tool_result()
        guides = self.catalog.query_guides(query)
        if not guides:
            return f"未找到与「{query}」相关的开荒攻略。"
        lines = []
        for g in guides[:3]:
            tasks = "；".join(t.get("title", "") for t in (g.get("tasks") or []))
            pitfalls = "；".join(g.get("pitfalls") or [])
            lines.append(f"【{g['name']}】任务：{tasks}｜避坑：{pitfalls}")
        return "\n".join(lines)

    @filter.llm_tool(name="planet_query_veg_price")
    async def planet_query_veg_price(self, event: AstrMessageEvent, crop: str = "") -> str | CallToolResult:
        """查询《星布谷地》星光小站今日菜价排行与轮次刷新倒计时。

        Args:
            crop(string): 可选，按农作物名筛选（例如：番茄、小麦；留空返回全部前排作物）。
        """
        if not self._is_event_allowed(event):
            return _disallowed_tool_result()
        view = await self.community.get_veg_prices_view(crop)
        if not view["crops"]:
            return (
                "当前暂无菜价数据（上游接口暂不可用）。"
                if view.get("error")
                else "今日暂无菜价数据。"
            )
        lines = [f"【今日菜价】{view['round_label']}，距刷新 {view['countdown']}（来源：{view['source_name']}）"]
        for entry in view["crops"][:8]:
            top3 = " / ".join(f"{r['star']}:{int(r['price']) if float(r['price']).is_integer() else r['price']}" for r in entry["top5"][:3])
            lines.append(f"- {entry['crop']}：{top3}")
        return "\n".join(lines)

    @filter.llm_tool(name="planet_query_shop")
    async def planet_query_shop(self, event: AstrMessageEvent, keyword: str = "") -> str | CallToolResult:
        """查询《星布谷地》星光小站格连商店在售商品与星空码。

        Args:
            keyword(string): 可选，商品名关键词（留空返回去重后的前排在售汇总）。
        """
        if not self._is_event_allowed(event):
            return _disallowed_tool_result()
        try:
            groups, empty_msg = await self.community.get_shop_groups(keyword=keyword, dedup=True)
        except Exception as exc:
            return f"查询格连商店失败：{redact_secrets(str(exc))}"
        if not groups:
            return empty_msg
        lines = [f"【格连商店{f' · {keyword}' if keyword else ''}】"]
        for g in groups[:10]:
            lines.append(f"- {g['label']}（{g['count']}）：{'、'.join(it['name'] for it in g['items'][:12])}")
        return "\n".join(lines)

    @filter.llm_tool(name="planet_query_codes")
    async def planet_query_codes(self, event: AstrMessageEvent) -> str | CallToolResult:
        """查询《星布谷地》当前所有生效中的官方兑换码、奖励与有效期。"""
        if not self._is_event_allowed(event):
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
        """查询米游社《星布谷地》公开官方公告、社区热帖与攻略帖（免 Cookie 公开查询）。

        Args:
            kind(string): 资讯分类，支持 all（综合）、official（官方公告）、hot（社区热帖）、guide（精品攻略）。
        """
        if not self._is_event_allowed(event):
            return _disallowed_tool_result()
        normalized = kind if kind in ("all", "official", "hot", "guide") else "all"
        res = await self.community.query_public_news(kind=normalized, limit=3)  # type: ignore[arg-type]
        items = res.data or []
        if not items:
            return "当前暂无最新米游社资讯或上游接口暂不可用。"
        lines = [f"【米游社星布谷地资讯（{res.meta.source_name}）】"]
        for n in items:
            ts_txt = format_short_time(n.published_at)
            ts_part = f" ({ts_txt})" if ts_txt else ""
            lines.append(f"- [{n.kind}] {n.title}{ts_part}\n  {n.summary}\n  {n.url}")
        return "\n".join(lines)
