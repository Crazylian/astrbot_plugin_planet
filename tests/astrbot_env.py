"""Minimal offline AstrBot v4 host stubs used to import and exercise ``main.py``."""

from __future__ import annotations

import importlib
import sys
import types
from dataclasses import dataclass, field
from enum import Enum
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[1]
SYNTHETIC_PACKAGE = "astrbot_plugin_planet"


class MessageType(Enum):
    GROUP_MESSAGE = "GroupMessage"
    FRIEND_MESSAGE = "FriendMessage"
    OTHER_MESSAGE = "OtherMessage"


class AstrBotConfig(dict):
    pass


class _StubLogger:
    def _log(self, *args: Any, **kwargs: Any) -> None:
        return None

    def __getattr__(self, name: str) -> Any:
        return self._log


logger = _StubLogger()


class Plain:
    def __init__(self, text: str = "") -> None:
        self.text = text


class At:
    def __init__(self, qq: str | int = "") -> None:
        self.qq = str(qq)


class AtAll:
    pass


class Image:
    def __init__(self, url: str = "", file: str = "") -> None:
        self.url = url
        self.file = file

    @classmethod
    def fromURL(cls, url: str) -> Image:
        return cls(url=url)

    @classmethod
    def fromFileSystem(cls, path: str) -> Image:
        return cls(file=path)


class Reply:
    def __init__(
        self,
        id: str | None = None,
        sender_id: str | None = None,
        qq: str | None = None,
    ) -> None:
        self.id = id
        self.sender_id = sender_id
        self.qq = qq


class MessageChain(list):
    def __init__(self, chain: list[Any] | None = None) -> None:
        super().__init__(chain or [])


class AstrMessageEvent:
    async def send(self, chain: Any) -> None:
        raise NotImplementedError


class Context:
    def __init__(self) -> None:
        self.sent_messages: list[tuple[str, Any]] = []

    async def send_message(self, umo: str, chain: Any) -> bool:
        self.sent_messages.append((umo, chain))
        return True


class Star:
    def __init__(self, context: Any) -> None:
        self.context = context

    async def html_render(
        self,
        tmpl: str,
        data: dict[str, Any],
        **kwargs: Any,
    ) -> str:
        return ""


class ToolSet:
    def __init__(self, tools: list[Any] | None = None) -> None:
        self.tools = list(tools or [])


class ProviderRequest:
    def __init__(self, func_tool: ToolSet | None = None) -> None:
        self.func_tool = func_tool


class CommandFilter:
    pass


class CommandGroupFilter:
    pass


class _Filter:
    class EventMessageType:
        ALL = "ALL"

    def event_message_type(self, *args: Any, **kwargs: Any) -> Any:
        def decorator(fn: Any) -> Any:
            return fn

        return decorator

    def on_llm_request(self) -> Any:
        def decorator(fn: Any) -> Any:
            return fn

        return decorator

    def llm_tool(self, name: str | None = None) -> Any:
        def decorator(fn: Any) -> Any:
            fn.__llm_tool_name__ = name
            return fn

        return decorator


filter = _Filter()


@dataclass
class CallToolResult:
    content: list[Any] = field(default_factory=list)


class FakeSender:
    def __init__(
        self,
        user_id: str = "100001",
        nickname: str = "测试旅人",
        card: str | None = None,
        role: str = "member",
    ) -> None:
        self.user_id = str(user_id)
        self.nickname = nickname
        self.card = nickname if card is None else card
        self.role = role


class FakeMessageObj:
    def __init__(
        self,
        *,
        type: Any,
        group_id: str = "",
        message: list[Any] | None = None,
        raw_message: Any = None,
        message_str: str = "",
        sender: Any = None,
    ) -> None:
        self.type = type
        self.group_id = group_id
        self.message = list(message or [])
        self.raw_message = raw_message
        self.message_str = message_str
        self.sender = sender


class FakeSession:
    def __init__(self, platform_id: str, message_type: Any, session_id: str) -> None:
        self.platform_id = platform_id
        self.message_type = message_type
        self.session_id = session_id


class FakePlatformMeta:
    def __init__(self, platform_id: str, platform_name: str) -> None:
        self.id = platform_id
        self.name = platform_name


class FakeEvent(AstrMessageEvent):
    def __init__(
        self,
        *,
        msg: str = "",
        is_group: bool = True,
        group_id: str = "800001",
        user_id: str = "100001",
        self_id: str = "999000",
        sender_name: str = "测试旅人",
        card: str | None = None,
        components: list[Any] | None = None,
        raw_message: Any = None,
        message_str: str | None = None,
        is_at_or_wake_command: bool = False,
        is_admin: bool = False,
        platform_id: str = "aiocqhttp",
        platform_name: str = "aiocqhttp",
        umo: str | None = None,
        type: Any = None,
        session_id: str | None = None,
        session_platform_id: str | None = None,
        extra: dict[str, Any] | None = None,
        bot: Any = None,
        raw_obj_type_override: Any = None,
        send_fail_times: int = 0,
    ) -> None:
        message_type = type
        if message_type is None:
            message_type = MessageType.GROUP_MESSAGE if is_group else MessageType.FRIEND_MESSAGE
        self.msg = msg
        self.is_group = is_group
        self.group_id = str(group_id) if is_group else ""
        self.user_id = str(user_id)
        self.self_id = str(self_id)
        self.sender_name = sender_name
        self.is_admin_flag = is_admin
        self.platform_id = platform_id
        self.platform_name = platform_name
        self.is_at_or_wake_command = is_at_or_wake_command
        self.is_wake = False
        self.stopped = False
        self.extra = dict(extra or {})
        self.bot = bot
        self.sent: list[Any] = []
        self.send_fail_times = send_fail_times
        self.sent_llm_flags: list[bool] = []

        if components is None:
            components = [Plain(msg)] if msg else []
        self.components = list(components)
        resolved_message_type = raw_obj_type_override if raw_obj_type_override is not None else message_type
        self.message_obj = FakeMessageObj(
            type=resolved_message_type,
            group_id=self.group_id,
            message=self.components,
            raw_message=raw_message,
            message_str=self.msg if message_str is None else message_str,
            sender=FakeSender(self.user_id, sender_name, card),
        )
        if umo is None:
            type_value = message_type.value if isinstance(message_type, MessageType) else message_type
            umo = f"{platform_id}:{type_value}:{session_id or (self.group_id if is_group else self.user_id)}"
        self.unified_msg_origin = str(umo)
        self.session = FakeSession(
            platform_id or session_platform_id or "",
            message_type,
            session_id or (self.group_id if is_group else self.user_id),
        )
        self.platform_meta = FakePlatformMeta(platform_id, platform_name)

    def get_messages(self) -> list[Any]:
        return list(self.components)

    def get_message_str(self) -> str:
        return self.msg

    def get_self_id(self) -> str:
        return self.self_id

    def get_sender_id(self) -> str:
        return self.user_id

    def get_sender_name(self) -> str:
        return self.sender_name

    def get_group_id(self) -> str:
        return self.group_id

    def is_private_chat(self) -> bool:
        return not self.is_group

    def is_admin(self) -> bool:
        return self.is_admin_flag

    def get_platform_id(self) -> str:
        return self.platform_id

    def get_platform_name(self) -> str:
        return self.platform_name

    def get_extra(self, key: str, default: Any = None) -> Any:
        return self.extra.get(key, default)

    def stop_event(self) -> None:
        self.stopped = True

    def is_stopped(self) -> bool:
        return self.stopped

    def should_call_llm(self, flag: bool) -> None:
        self.sent_llm_flags.append(bool(flag))

    async def send(self, chain: Any) -> None:
        if self.send_fail_times > 0:
            self.send_fail_times -= 1
            raise RuntimeError("simulated send failure")
        self.sent.append(chain)


class AstrBotEnv:
    """Installs stub AstrBot modules and imports the plugin's ``main`` module."""

    def __init__(self, data_path: Path) -> None:
        self.data_path_holder = {"path": str(data_path)}
        self.modules: dict[str, types.ModuleType] = {}
        self.main: Any = None
        self.types: Any = None
        self._saved: dict[str, Any] = {}
        self._saved_synthetic_package: Any = None
        self._build_modules()

    def _module(self, name: str, **attrs: Any) -> types.ModuleType:
        mod = types.ModuleType(name)
        for key, value in attrs.items():
            setattr(mod, key, value)
        if "." not in name:
            mod.__path__ = []  # type: ignore[attr-defined]
        self.modules[name] = mod
        return mod

    def _build_modules(self) -> None:
        def get_data_path() -> str:
            return self.data_path_holder["path"]

        self._module("astrbot")
        self._module("astrbot.api", AstrBotConfig=AstrBotConfig, logger=logger)
        self._module(
            "astrbot.api.event",
            AstrMessageEvent=AstrMessageEvent,
            MessageChain=MessageChain,
            filter=filter,
        )
        self._module(
            "astrbot.api.message_components",
            At=At,
            AtAll=AtAll,
            Image=Image,
            Plain=Plain,
            Reply=Reply,
        )
        self._module("astrbot.api.provider", ProviderRequest=ProviderRequest)
        self._module("astrbot.api.star", Context=Context, Star=Star)
        self._module("astrbot.core")
        self._module("astrbot.core.agent")
        self._module("astrbot.core.agent.tool", ToolSet=ToolSet)
        self._module("astrbot.core.platform")
        self._module("astrbot.core.platform.message_type", MessageType=MessageType)
        self._module("astrbot.core.star")
        self._module("astrbot.core.star.filter")
        self._module("astrbot.core.star.filter.command", CommandFilter=CommandFilter)
        self._module("astrbot.core.star.filter.command_group", CommandGroupFilter=CommandGroupFilter)
        self._module("astrbot.core.utils")
        self._module(
            "astrbot.core.utils.astrbot_path",
            get_astrbot_plugin_data_path=get_data_path,
        )
        self._module("mcp")
        self._module("mcp.types", CallToolResult=CallToolResult)

    def install(self) -> Any:
        if str(REPO_ROOT) not in sys.path:
            sys.path.insert(0, str(REPO_ROOT))
        self._saved = {name: sys.modules.get(name) for name in self.modules}
        self._saved_synthetic_package = sys.modules.get(SYNTHETIC_PACKAGE)
        package = types.ModuleType(SYNTHETIC_PACKAGE)
        package.__path__ = [str(REPO_ROOT)]  # type: ignore[attr-defined]
        sys.modules[SYNTHETIC_PACKAGE] = package
        sys.modules.update(self.modules)
        self.main = importlib.import_module(f"{SYNTHETIC_PACKAGE}.main")
        self.types = importlib.import_module(f"{SYNTHETIC_PACKAGE}.planet.models.types")
        return self.main

    def restore(self) -> None:
        sys.modules.pop(f"{SYNTHETIC_PACKAGE}.main", None)
        for name in list(sys.modules):
            if name.startswith(f"{SYNTHETIC_PACKAGE}."):
                sys.modules.pop(name, None)
        if self._saved_synthetic_package is None:
            sys.modules.pop(SYNTHETIC_PACKAGE, None)
        else:
            sys.modules[SYNTHETIC_PACKAGE] = self._saved_synthetic_package
        for name, original in self._saved.items():
            if original is None:
                sys.modules.pop(name, None)
            else:
                sys.modules[name] = original

    def make_event(self, msg: str = "", **kwargs: Any) -> FakeEvent:
        return FakeEvent(msg=msg, **kwargs)

    def make_planet_star(self, tmp_path: Path, config: dict[str, Any] | None = None) -> Any:
        data_dir = tmp_path / "astrbot_data"
        self.data_path_holder["path"] = str(data_dir)
        context = Context()
        star = self.main.PlanetStar(context, dict(config or {}))
        return star
