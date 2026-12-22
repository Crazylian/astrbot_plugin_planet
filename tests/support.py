"""Offline deterministic helpers shared by the test-suite."""

from __future__ import annotations

import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from planet.http_client import AsyncHttpClient, HttpResponse
from planet.models.types import CommandContext, SourceConfig
from planet.sources.base import SourceQueryContext

ROOT = Path(__file__).resolve().parents[1]


@dataclass
class RecordedRequest:
    method: str
    url: str
    headers: dict[str, str]
    body: Any
    timeout_ms: int


@dataclass
class FakeHttpTransport:
    """Injectable AsyncHttpClient transport that records calls and never touches the network."""

    responder: Callable[[RecordedRequest], Any]
    calls: list[RecordedRequest] = field(default_factory=list)

    async def __call__(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: Any,
        timeout_ms: int,
    ) -> HttpResponse:
        req = RecordedRequest(
            method=method.upper(),
            url=url,
            headers=dict(headers),
            body=body,
            timeout_ms=timeout_ms,
        )
        self.calls.append(req)
        result = self.responder(req)
        if inspect.isawaitable(result):
            result = await result
        if isinstance(result, HttpResponse):
            return result
        if isinstance(result, (dict, list)):
            return json_response(result)
        raise TypeError(f"unsupported fake responder result: {type(result)!r}")


def make_http_client(responder: Callable[[RecordedRequest], Any]) -> tuple[AsyncHttpClient, FakeHttpTransport]:
    transport = FakeHttpTransport(responder)
    return AsyncHttpClient(request_fn=transport), transport


def json_response(
    payload: Any,
    *,
    status: int = 200,
    headers: dict[str, str] | None = None,
) -> HttpResponse:
    return HttpResponse(
        ok=200 <= status < 300,
        status=status,
        data=payload,
        headers=headers or {},
    )


def fail_response(error: str = "network down", *, status: int = 0) -> HttpResponse:
    return HttpResponse(ok=False, status=status, error=error)


def make_source_ctx(cfg: SourceConfig) -> SourceQueryContext:
    return SourceQueryContext(config=cfg)


def make_ctx(**overrides: Any) -> CommandContext:
    defaults: dict[str, Any] = {
        "user_id": "100001",
        "user_name": "测试旅人",
        "group_id": "800001",
        "is_group": True,
        "is_admin": False,
        "umo": "aiocqhttp:GroupMessage:800001",
        "platform_id": "aiocqhttp",
        "platform_name": "aiocqhttp",
        "push_umo": "aiocqhttp:GroupMessage:800001",
        "session_isolated": None,
        "at_user_ids": [],
        "image_urls": [],
        "raw_message": "",
        "original_message": "",
        "consumed_wake_prefix": "",
        "is_wake_stripped": False,
        "text_segments": [],
        "raw_text_segments": [],
    }
    defaults.update(overrides)
    if not defaults["is_group"]:
        defaults["group_id"] = overrides.get("group_id", "")
    if "umo" not in overrides:
        message_type = "GroupMessage" if defaults["is_group"] else "FriendMessage"
        session_id = defaults["group_id"] if defaults["is_group"] else defaults["user_id"]
        defaults["umo"] = f"{defaults['platform_id']}:{message_type}:{session_id}"
    if "push_umo" not in overrides:
        defaults["push_umo"] = defaults["umo"] if defaults["is_group"] else ""
    return CommandContext(**defaults)
