"""Priority-based multi-source scheduler with fallback, parallel merge, and write degradation."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable
from typing import Any, TypeVar

from ..config import PluginConfig, clamp_priority
from ..data.loader import PlanetDataLoader
from ..http_client import AsyncHttpClient
from ..models.types import SourceConfig, SourceMeta, SourceResult
from ..storage import JsonStore, redact_secrets
from .adapters import (
    BugubookAdapter,
    BuyanAdapter,
    HolyfoxAdapter,
    HygMiyousheClient,
    LocalAdapter,
    MiyousheAdapter,
    MockAdapter,
    XbgdAdapter,
)
from .base import SourceAdapter, SourceQueryContext

T = TypeVar("T")


def _default_is_valid(val: Any) -> bool:
    if val is None:
        return False
    if isinstance(val, (list, tuple, dict, set)):
        return len(val) > 0
    return True


class DataSourceManager:
    """Schedules multi-source queries by 0-100 descending priority with automatic fallback."""

    def __init__(
        self,
        config: PluginConfig,
        loader: PlanetDataLoader,
        store: JsonStore,
        http_client: AsyncHttpClient,
    ) -> None:
        self.config = config
        self.store = store
        self.sources: dict[str, SourceConfig] = config.build_default_sources()
        self._adapters: dict[str, SourceAdapter] = {}

        self.miyoushe_adapter = MiyousheAdapter(
            client=HygMiyousheClient(
                bbs_base_url=config.miyoushe_base_url,
                allow_mock_fallback=config.mock_enabled,
                http_client=http_client,
                timeout_ms=config.http_timeout_seconds * 1000,
            ),
            base_cooldown_ms=max(0, config.miyoushe_cache_ttl * 1000),
            allow_mock_fallback=config.mock_enabled,
        )
        self.register_adapter(XbgdAdapter(http_client, store, refresh_hours=config.veg_refresh_hours))
        self.register_adapter(HolyfoxAdapter(http_client, store))
        self.register_adapter(BugubookAdapter(loader))
        self.register_adapter(LocalAdapter(loader, store))
        self.register_adapter(BuyanAdapter(loader))
        self.register_adapter(self.miyoushe_adapter)
        self.register_adapter(MockAdapter(refresh_hours=config.veg_refresh_hours))

    def register_adapter(self, adapter: SourceAdapter) -> None:
        self._adapters[adapter.id] = adapter

    def get_adapter(self, source_id: str) -> SourceAdapter | None:
        return self._adapters.get(source_id)

    def list_sources(self, domain: str | None = None) -> list[SourceConfig]:
        items = [
            SourceConfig(
                id=cfg.id or key,
                name=cfg.name,
                enabled=bool(cfg.enabled),
                priority=clamp_priority(cfg.priority, 50),
                base_url=cfg.base_url,
                token=cfg.token,
                timeout_ms=cfg.timeout_ms,
                cache_ttl_sec=cfg.cache_ttl_sec,
                reserved=cfg.reserved,
                is_mock=cfg.is_mock,
                domains=list(cfg.domains),
                description=cfg.description,
            )
            for key, cfg in self.sources.items()
        ]
        if domain:
            items = [s for s in items if domain in s.domains]
        items.sort(key=lambda s: (-s.priority, s.id))
        return items

    def set_source_priority(self, source_id: str, priority: int | float) -> tuple[bool, int, str]:
        cfg = self.sources.get(source_id)
        if cfg is None:
            return False, 0, f"未找到数据源「{source_id}」"
        clamped = clamp_priority(priority)
        cfg.priority = clamped
        return True, clamped, f"已将数据源「{cfg.name}」优先级调整为 {clamped}（0-100，数值越大越优先）"

    def set_source_enabled(self, source_id: str, enabled: bool) -> tuple[bool, str]:
        cfg = self.sources.get(source_id)
        if cfg is None:
            return False, f"未找到数据源「{source_id}」"
        cfg.enabled = bool(enabled)
        if source_id == "mock":
            self.miyoushe_adapter.allow_mock_fallback = bool(enabled)
            if isinstance(self.miyoushe_adapter.client, HygMiyousheClient):
                self.miyoushe_adapter.client.allow_mock_fallback = bool(enabled)
        return True, f"已{'启用' if enabled else '禁用'}数据源「{cfg.name}」"

    async def query_first(
        self,
        domain: str,
        fn: Callable[[SourceAdapter, SourceQueryContext], Awaitable[T | None]],
        *,
        is_valid: Callable[[T], bool] = _default_is_valid,
    ) -> SourceResult[T]:
        candidates = [s for s in self.list_sources(domain) if s.enabled]
        errors: list[str] = []

        for cfg in candidates:
            adapter = self._adapters.get(cfg.id)
            if adapter is None:
                continue
            try:
                data = await fn(adapter, SourceQueryContext(config=cfg))
                if data is not None and is_valid(data):
                    return SourceResult(
                        ok=True,
                        data=data,
                        meta=SourceMeta(
                            source_id=cfg.id,
                            source_name=cfg.name,
                            priority=cfg.priority,
                            is_mock=cfg.is_mock,
                            reserved=cfg.reserved,
                        ),
                    )
            except Exception as exc:
                errors.append(f"{cfg.name}: {redact_secrets(str(exc) or '查询失败')}")

        return SourceResult(
            ok=False,
            meta=SourceMeta(source_id="none", source_name="无可用数据源", priority=0),
            error="；".join(errors) or f"领域 {domain} 暂无可用数据",
        )

    async def query_merged(
        self,
        domain: str,
        fn: Callable[[SourceAdapter, SourceQueryContext], Awaitable[list[T] | None]],
        key_fn: Callable[[T], str],
        merge_fn: Callable[[T, T], T] | None = None,
    ) -> SourceResult[list[T]]:
        candidates = [
            (cfg, self._adapters[cfg.id])
            for cfg in self.list_sources(domain)
            if cfg.enabled and cfg.id in self._adapters
        ]
        settled = await asyncio.gather(
            *(fn(adapter, SourceQueryContext(config=cfg)) for cfg, adapter in candidates),
            return_exceptions=True,
        )

        seen: dict[str, T] = {}
        used_sources: list[str] = []
        primary_meta: SourceMeta | None = None
        errors: list[str] = []

        for (cfg, _), result in zip(candidates, settled, strict=False):
            if isinstance(result, BaseException):
                errors.append(f"{cfg.name}: {redact_secrets(str(result) or '查询失败')}")
                continue
            if not isinstance(result, list) or not result:
                continue
            if primary_meta is None:
                primary_meta = SourceMeta(
                    source_id=cfg.id,
                    source_name=cfg.name,
                    priority=cfg.priority,
                    is_mock=cfg.is_mock,
                    reserved=cfg.reserved,
                )
            used_sources.append(f"{cfg.name}(P{cfg.priority})")
            for item in result:
                k = key_fn(item)
                if k not in seen:
                    seen[k] = item
                elif merge_fn is not None:
                    seen[k] = merge_fn(seen[k], item)

        merged = list(seen.values())
        if merged and primary_meta is not None:
            primary_meta.note = f"合并源: {' > '.join(used_sources)}"
            return SourceResult(ok=True, data=merged, meta=primary_meta)

        return SourceResult(
            ok=False,
            data=[],
            meta=SourceMeta(source_id="none", source_name="无可用数据源", priority=0),
            error="；".join(errors) or f"领域 {domain} 无合并结果",
        )

    async def mutate(
        self,
        domain: str,
        fn: Callable[[SourceAdapter, SourceQueryContext], Awaitable[T | None]],
    ) -> SourceResult[T]:
        candidates = [s for s in self.list_sources(domain) if s.enabled]
        errors: list[str] = []

        for cfg in candidates:
            adapter = self._adapters.get(cfg.id)
            if adapter is None or not adapter.writable:
                continue
            try:
                res = await fn(adapter, SourceQueryContext(config=cfg))
                if res is not None:
                    return SourceResult(
                        ok=True,
                        data=res,
                        meta=SourceMeta(
                            source_id=cfg.id,
                            source_name=cfg.name,
                            priority=cfg.priority,
                            is_mock=cfg.is_mock,
                        ),
                    )
            except Exception as exc:
                errors.append(f"{cfg.name}: {redact_secrets(str(exc) or '写入失败')}")

        return SourceResult(
            ok=False,
            meta=SourceMeta(source_id="none", source_name="无可用写入源", priority=0),
            error="；".join(errors) or f"领域 {domain} 写入失败，请稍后重试",
        )
