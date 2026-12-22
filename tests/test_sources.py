"""DataSourceManager scheduling, fallback, merge, cache, and adapter parsing tests."""

from __future__ import annotations

import asyncio
import json
from datetime import datetime
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from planet.config import PluginConfig
from planet.models.types import (
    NewsItem,
    RankingEntry,
    RedeemCode,
    ReservedAccountNote,
    ReservedGachaSummary,
    SourceConfig,
    TeamPost,
    TradeItem,
)
from planet.sources.adapters import (
    BugubookAdapter,
    BuyanAdapter,
    HolyfoxAdapter,
    LocalAdapter,
    MiyousheAdapter,
    MockAdapter,
    XbgdAdapter,
    compute_veg_countdown,
    normalize_holyfox_codes,
)
from planet.sources.adapters.xbgd import BJ_TZ, _fetch_paged_items
from planet.sources.base import IMiyousheClient, NewsQueryOptions, SourceAdapter
from planet.sources.manager import DataSourceManager
from tests.support import fail_response, json_response, make_source_ctx


class _FakeAdapter(SourceAdapter):
    def __init__(self, adapter_id: str, *, writable: bool = False) -> None:
        self.id = adapter_id
        self.writable = writable
        self.calls = 0

    async def get_veg_prices(self, ctx: Any) -> Any:
        self.calls += 1
        return None

    async def get_codes(self, ctx: Any) -> Any:
        self.calls += 1
        return None


def _expire_cache(store: Any, source_id: str, key: str) -> None:
    path = store.resolve(f"cache/{source_id}/{key}.json")
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["cachedAt"] = 0
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")


def test_default_sources_priorities_sorting_and_mock_default_off(config: PluginConfig, loader: Any, store: Any, make_http: Any) -> None:
    client, _ = make_http(lambda req: fail_response("offline"))
    manager = DataSourceManager(config, loader, store, client)
    sources = manager.list_sources()
    assert [s.id for s in sources] == ["xbgd", "holyfox", "bugubook", "miyoushe", "local", "buyan", "mock"]
    assert [s.priority for s in sources] == [85, 82, 80, 75, 70, 60, 20]
    assert all(sources[i - 1].priority >= sources[i].priority for i in range(1, len(sources)))
    mock = next(s for s in sources if s.id == "mock")
    assert mock.enabled is False
    assert mock.is_mock is True

    veg_sources = manager.list_sources("vegPrices")
    assert [s.id for s in veg_sources] == ["xbgd", "bugubook", "local", "mock"]
    assert all("vegPrices" in s.domains for s in veg_sources)

    assert PluginConfig().mock_enabled is False
    clamped = PluginConfig.from_mapping(
        {"xbgd_priority": 180, "local_priority": -10, "mock_priority": "abc", "mock_enabled": "true"}
    )
    assert clamped.xbgd_priority == 100
    assert clamped.local_priority == 0
    assert clamped.mock_priority == 20
    assert clamped.mock_enabled is True


def test_set_source_priority_clamps_strictly_to_0_100_and_resorts(config: PluginConfig, loader: Any, store: Any, make_http: Any) -> None:
    client, _ = make_http(lambda req: fail_response("offline"))
    manager = DataSourceManager(config, loader, store, client)
    assert manager.set_source_priority("mock", 180)[:2] == (True, 100)
    assert manager.set_source_priority("mock", -25)[:2] == (True, 0)
    assert manager.set_source_priority("mock", "67.6")[:2] == (True, 68)
    ok, priority, message = manager.set_source_priority("nope", 50)
    assert (ok, priority) == (False, 0)
    assert "未找到数据源" in message
    listed = manager.list_sources("vegPrices")
    assert all(listed[i - 1].priority >= listed[i].priority for i in range(1, len(listed)))
    mock_cfg = manager.sources["mock"]
    assert mock_cfg.priority == 68


def test_mock_disabled_by_default_never_returns_mock(config: PluginConfig, loader: Any, store: Any, make_http: Any) -> None:
    client, transport = make_http(lambda req: fail_response("offline"))
    manager = DataSourceManager(config, loader, store, client)
    res = asyncio.run(manager.query_first("vegPrices", lambda adapter, ctx: adapter.get_veg_prices(ctx)))
    assert res.ok is False
    assert res.data is None
    assert "星光小站" in res.error
    assert all("mock" not in req.url for req in transport.calls)


def test_query_first_falls_back_from_failing_high_priority_to_mock(make_config: Any, loader: Any, store: Any, make_http: Any) -> None:
    client, _ = make_http(lambda req: fail_response("offline"))
    manager = DataSourceManager(make_config(mock_enabled=True), loader, store, client)
    manager.set_source_priority("xbgd", 95)
    manager.set_source_priority("mock", 40)

    class OutageAdapter(_FakeAdapter):
        async def get_veg_prices(self, ctx: Any) -> Any:
            self.calls += 1
            raise RuntimeError("simulated xbgd outage")

    outage = OutageAdapter("xbgd")
    manager.register_adapter(outage)
    res = asyncio.run(manager.query_first("vegPrices", lambda adapter, ctx: adapter.get_veg_prices(ctx)))
    assert res.ok is True
    assert res.meta.source_id == "mock"
    assert res.meta.is_mock is True
    assert res.data.items
    assert outage.calls == 1


def test_query_first_redacts_errors_from_failing_adapters(loader: Any, store: Any, make_http: Any) -> None:
    client, _ = make_http(lambda req: fail_response("offline"))
    manager = DataSourceManager(PluginConfig(), loader, store, client)

    class SecretFailingAdapter(_FakeAdapter):
        async def get_veg_prices(self, ctx: Any) -> Any:
            raise RuntimeError("cookie_token=supersecret failed")

    manager.register_adapter(SecretFailingAdapter("xbgd"))
    res = asyncio.run(manager.query_first("vegPrices", lambda adapter, ctx: adapter.get_veg_prices(ctx)))
    assert res.ok is False
    assert "supersecret" not in res.error
    assert "cookie_token=[REDACTED]" in res.error


def test_disabling_adapter_skips_it_cleanly(make_config: Any, loader: Any, store: Any, make_http: Any) -> None:
    client, _ = make_http(lambda req: fail_response("offline"))
    manager = DataSourceManager(make_config(mock_enabled=True), loader, store, client)
    manager.set_source_priority("xbgd", 99)

    class WorkingAdapter(_FakeAdapter):
        async def get_veg_prices(self, ctx: Any) -> Any:
            self.calls += 1
            from planet.models.types import VegPriceItem, VegPriceRound

            return VegPriceRound(
                round_label="XBGD",
                next_refresh_at="",
                countdown_text="1h",
                items=[VegPriceItem(crop="TEST", price=1, prev_price=1)],
            )

    adapter = WorkingAdapter("xbgd")
    manager.register_adapter(adapter)
    ok, msg = manager.set_source_enabled("xbgd", False)
    assert ok is True and "已禁用" in msg
    res = asyncio.run(manager.query_first("vegPrices", lambda a, ctx: a.get_veg_prices(ctx)))
    assert res.ok is True
    assert res.meta.source_id != "xbgd"
    assert adapter.calls == 0

    ok, msg = manager.set_source_enabled("nope", False)
    assert ok is False and "未找到数据源" in msg

    manager.set_source_enabled("mock", True)
    assert manager.sources["mock"].enabled is True
    assert manager.miyoushe_adapter.allow_mock_fallback is True
    assert manager.miyoushe_adapter.client.allow_mock_fallback is True
    manager.set_source_enabled("mock", False)
    assert manager.miyoushe_adapter.allow_mock_fallback is False
    assert manager.miyoushe_adapter.client.allow_mock_fallback is False


def test_query_merged_runs_in_parallel_and_merges_union(loader: Any, store: Any, make_http: Any) -> None:
    client, _ = make_http(lambda req: fail_response("offline"))
    manager = DataSourceManager(PluginConfig(), loader, store, client)
    manager.set_source_priority("holyfox", 85)
    manager.set_source_priority("local", 70)
    manager.set_source_enabled("bugubook", False)
    manager.set_source_enabled("buyan", False)
    manager.set_source_enabled("mock", False)

    async def scenario() -> Any:
        gate = asyncio.Event()
        state = {"active": 0, "max": 0}

        class ParallelAdapter(_FakeAdapter):
            def __init__(self, adapter_id: str, payload: list[dict[str, Any]]) -> None:
                super().__init__(adapter_id)
                self.payload = payload

            async def get_codes(self, ctx: Any) -> Any:
                state["active"] += 1
                state["max"] = max(state["max"], state["active"])
                if state["active"] >= 2:
                    gate.set()
                await asyncio.wait_for(gate.wait(), timeout=1.0)
                state["active"] -= 1
                return self.payload

        manager.register_adapter(
            ParallelAdapter(
                "holyfox",
                [
                    {"code": "XBGD1204", "validUntil": "2027-01-03", "note": ""},
                    {"code": "HANVT5WDAL86", "validUntil": "", "note": ""},
                ],
            )
        )
        manager.register_adapter(
            ParallelAdapter(
                "local",
                [
                    {"code": "xbgd1204", "validUntil": "", "note": "官方前瞻兑换码"},
                    {"code": "LOCALONLY", "validUntil": "", "note": ""},
                ],
            )
        )

        def merge(existing: dict[str, Any], incoming: dict[str, Any]) -> dict[str, Any]:
            return {
                **existing,
                "validUntil": existing.get("validUntil") or incoming.get("validUntil"),
                "note": existing.get("note") or incoming.get("note"),
            }

        res = await manager.query_merged(
            "codes",
            lambda adapter, ctx: adapter.get_codes(ctx),
            lambda c: str(c["code"]).strip().upper(),
            merge,
        )
        assert state["max"] >= 2
        return res

    res = asyncio.run(scenario())
    assert res.ok is True
    assert len(res.data) == 3
    merged = next(c for c in res.data if c["code"].upper() == "XBGD1204")
    assert merged["validUntil"] == "2027-01-03"
    assert merged["note"] == "官方前瞻兑换码"
    codes = {c["code"] for c in res.data}
    assert codes == {"XBGD1204", "HANVT5WDAL86", "localonly".upper()}
    assert "合并源" in res.meta.note
    assert res.meta.source_id == "holyfox"


def test_query_merged_tolerates_adapter_errors_and_reports_all_empty(loader: Any, store: Any, make_http: Any) -> None:
    client, _ = make_http(lambda req: fail_response("offline"))
    manager = DataSourceManager(PluginConfig(), loader, store, client)

    class RaisingAdapter(_FakeAdapter):
        async def get_codes(self, ctx: Any) -> Any:
            raise RuntimeError("cookie_token=secret")

    class OkAdapter(_FakeAdapter):
        async def get_codes(self, ctx: Any) -> Any:
            return [{"code": "OK1"}]

    manager.register_adapter(RaisingAdapter("holyfox"))
    manager.register_adapter(OkAdapter("local"))
    res = asyncio.run(manager.query_merged("codes", lambda a, ctx: a.get_codes(ctx), lambda c: c["code"]))
    assert res.ok is True
    assert res.data == [{"code": "OK1"}]
    assert "secret" not in res.meta.note

    class EmptyAdapter(_FakeAdapter):
        async def get_codes(self, ctx: Any) -> Any:
            return []

    manager.register_adapter(EmptyAdapter("holyfox"))
    manager.register_adapter(RaisingAdapter("local"))
    empty = asyncio.run(manager.query_merged("codes", lambda a, ctx: a.get_codes(ctx), lambda c: c["code"]))
    assert empty.ok is False
    assert empty.data == []
    assert "cookie_token=[REDACTED]" in empty.error


def test_mutate_uses_highest_priority_writable_adapter(loader: Any, store: Any, make_http: Any) -> None:
    client, _ = make_http(lambda req: fail_response("offline"))
    manager = DataSourceManager(PluginConfig(), loader, store, client)
    calls: list[str] = []

    class WritableAdapter(_FakeAdapter):
        async def create_team_post(self, post: Any, ctx: Any) -> Any:
            calls.append(self.id)
            return post

    manager.register_adapter(WritableAdapter("xbgd", writable=True))
    manager.register_adapter(WritableAdapter("local", writable=True))
    post = TeamPost(id="p1", title="test")
    res = asyncio.run(manager.mutate("team", lambda a, ctx: a.create_team_post(post, ctx)))
    assert res.ok is True
    assert res.meta.source_id == "xbgd"
    assert calls == ["xbgd"]

    manager.set_source_enabled("xbgd", False)
    res2 = asyncio.run(manager.mutate("team", lambda a, ctx: a.create_team_post(post, ctx)))
    assert res2.meta.source_id == "local"
    assert calls == ["xbgd", "local"]

    manager.set_source_enabled("local", False)
    res3 = asyncio.run(manager.mutate("team", lambda a, ctx: a.create_team_post(post, ctx)))
    assert res3.ok is False
    assert "写入失败" in res3.error


def test_normalize_holyfox_codes_matches_upstream_scenarios() -> None:
    normalized = normalize_holyfox_codes(
        [
            {"code": "XBGD1204", "reward": "奇物海哨*10", "all_rewards": "", "expires_at": "2027-01-03 10:00"},
            {"code": "HANVT5WDAL86", "reward": "", "all_rewards": "碎钱*300 足迹*200", "expires_at": ""},
            {"code": "EXPIRED01", "reward": "过期奖励", "all_rewards": "", "expires_at": "2025-01-01 00:00"},
            {"code": "PENDING01", "status": "pending"},
            {"code": "", "reward": "skip"},
        ],
        "2026-12-07",
    )
    assert len(normalized) == 4
    first = normalized[0]
    assert first.code == "XBGD1204"
    assert first.valid_until == "2027-01-03"
    assert first.status == "active"
    assert first.reward == "奇物海哨*10"
    assert first.id == "holyfox-xbgd1204"
    assert first.source == "Holyfox 兑换码库"
    assert first.verified == "community"
    assert first.updated_at == "2026-12-07"
    assert normalized[1].reward == "碎钱*300 足迹*200"
    assert normalized[1].valid_until == ""
    assert normalized[2].status == "expired"
    assert normalized[3].status == "pending"
    assert normalized[3].reward == "未知奖励"


def test_holyfox_adapter_cache_ttl_and_stale_fallback(store: Any, make_http: Any) -> None:
    payload = {
        "codes": [
            {"code": "XBGD1204", "reward": "奇物海哨*10", "expires_at": "2027-01-03 10:00"},
            {"code": "NEWCODE1", "reward": "碎钱*50", "expires_at": ""},
        ]
    }
    fail = {"value": False}

    def responder(req: Any) -> Any:
        if fail["value"]:
            return fail_response("holyfox down")
        return json_response(payload)

    client, transport = make_http(responder)
    adapter = HolyfoxAdapter(client, store)
    ctx = make_source_ctx(
        SourceConfig(
            id="holyfox",
            name="Holyfox",
            base_url="https://hf.test/api/codes",
            cache_ttl_sec=300,
            timeout_ms=4000,
            domains=["codes"],
        )
    )
    first = asyncio.run(adapter.get_codes(ctx))
    assert [c.code for c in first] == ["XBGD1204", "NEWCODE1"]
    assert len(transport.calls) == 1
    assert transport.calls[0].url == "https://hf.test/api/codes"
    assert transport.calls[0].timeout_ms == 4000
    assert store.resolve("cache/holyfox/codes.json").is_file()

    # Fresh cache hit avoids any HTTP call.
    fail["value"] = True
    second = asyncio.run(adapter.get_codes(ctx))
    assert [c.code for c in second] == ["XBGD1204", "NEWCODE1"]
    assert len(transport.calls) == 1

    # Expired cache triggers a fetch; failure falls back to stale cached data.
    _expire_cache(store, "holyfox", "codes")
    stale = asyncio.run(adapter.get_codes(ctx))
    assert [c.code for c in stale] == ["XBGD1204", "NEWCODE1"]
    assert len(transport.calls) == 2

    # Without any cache an unreachable source raises a display-safe error.
    empty_store = type(store)(store.base_dir / "empty")
    adapter2 = HolyfoxAdapter(client, empty_store)
    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(adapter2.get_codes(ctx))
    assert "holyfox down" in str(excinfo.value)


def test_compute_veg_countdown_deterministic_rounds() -> None:
    cases = [
        (datetime(2026, 12, 4, 10, 30, tzinfo=BJ_TZ), "夜间轮次（20:00-12:00）", "2026-12-04T12:00:00+08:00", "1小时30分钟"),
        (datetime(2026, 12, 4, 12, 0, tzinfo=BJ_TZ), "日间轮次（12:00-20:00）", "2026-12-04T20:00:00+08:00", "8小时0分钟"),
        (datetime(2026, 12, 4, 13, 5, tzinfo=BJ_TZ), "日间轮次（12:00-20:00）", "2026-12-04T20:00:00+08:00", "6小时55分钟"),
        (datetime(2026, 12, 4, 21, 0, tzinfo=BJ_TZ), "夜间轮次（20:00-12:00）", "2026-12-05T12:00:00+08:00", "15小时0分钟"),
    ]
    for now, label, next_refresh, countdown in cases:
        assert compute_veg_countdown(now, refresh_hours=(12, 20)) == (label, next_refresh, countdown)
    single = compute_veg_countdown(datetime(2026, 12, 4, 10, 0, tzinfo=BJ_TZ), refresh_hours=(12,))
    assert single[0] == "菜价轮次（下次 12:00 刷新）"
    assert single[1] == "2026-12-04T12:00:00+08:00"


def test_xbgd_adapter_parses_veg_prices_with_auth_cache_and_stale_fallback(store: Any, make_http: Any) -> None:
    state = {"fail": False}

    def responder(req: Any) -> Any:
        if state["fail"]:
            return fail_response("xbgd down")
        if "/tickets" in req.url:
            return json_response(
                {
                    "success": True,
                    "data": {
                        "tickets": [
                            {
                                "crop_name": "番茄",
                                "price": 120,
                                "prev_price": 100,
                                "author_name": "云果",
                                "star_code": "ABCD1234",
                                "created_at": "2026-12-04T08:00:00+08:00",
                            },
                            {
                                "crop_name": "卷心菜",
                                "price": 90,
                                "prev_price": 100,
                                "author_name": "缇卡",
                                "star_code": "WXYZ5678",
                                "created_at": "2026-12-04T08:05:00+08:00",
                            },
                        ]
                    },
                }
            )
        if "/admin/vegetable-preset/public" in req.url:
            return json_response({"success": True, "data": ["番茄", "土豆", "胡萝卜"]})
        return fail_response("unexpected url")

    client, transport = make_http(responder)
    adapter = XbgdAdapter(client, store)
    cfg = SourceConfig(
        id="xbgd",
        name="星光小站",
        base_url="https://xbgd.test/api",
        token="tok123",
        timeout_ms=5000,
        cache_ttl_sec=300,
        domains=["vegPrices"],
    )
    ctx = make_source_ctx(cfg)
    result = asyncio.run(adapter.get_veg_prices(ctx))
    assert result is not None
    assert result.presets == ["番茄", "土豆", "胡萝卜"]
    assert len(result.items) == 2
    tomato = result.items[0]
    assert tomato.crop == "番茄"
    assert tomato.price == 120
    assert tomato.prev_price == 100
    assert tomato.change_pct == 20.0
    assert tomato.trend == "up"
    assert tomato.reporter == "云果"
    assert tomato.star_code == "ABCD1234"
    assert result.items[1].trend == "down"
    assert result.items[1].change_pct == -10.0
    assert result.round_label
    assert result.next_refresh_at
    assert result.countdown_text
    assert len(transport.calls) == 2
    assert all(req.timeout_ms == 5000 for req in transport.calls)
    assert all(req.headers.get("Authorization") == "Bearer tok123" for req in transport.calls)
    assert all(req.headers.get("X-Service-Token") == "tok123" for req in transport.calls)
    assert any("/tickets?type=vegetable_price&limit=100" in req.url for req in transport.calls)

    # Fresh cache avoids network.
    state["fail"] = True
    cached = asyncio.run(adapter.get_veg_prices(ctx))
    assert cached is not None and len(cached.items) == 2
    assert len(transport.calls) == 2

    # Expired cache falls back to stale cache on outage.
    _expire_cache(store, "xbgd", "vegPrices")
    stale = asyncio.run(adapter.get_veg_prices(ctx))
    assert stale is not None and stale.items[0].crop == "番茄"
    assert len(transport.calls) == 4

    # No cache + outage raises with the upstream error.
    fresh_adapter = XbgdAdapter(client, type(store)(store.base_dir / "fresh"))
    with pytest.raises(RuntimeError) as excinfo:
        asyncio.run(fresh_adapter.get_veg_prices(ctx))
    assert "xbgd down" in str(excinfo.value)


def test_xbgd_adapter_parses_rankings_team_trades_shop_and_shares(store: Any, make_http: Any) -> None:
    state = {"fail": False}

    def responder(req: Any) -> Any:
        if state["fail"]:
            return fail_response("xbgd down")
        url = req.url
        if "/rankings/top" in url:
            return json_response(
                {
                    "success": True,
                    "data": {
                        "groups": [
                            {
                                "category": "鱼类",
                                "size": {
                                    "items": [
                                        {
                                            "id": "r1",
                                            "creature_name": "草鱼",
                                            "size": 65.5,
                                            "player_name": "云果",
                                            "capture_count": 3,
                                            "updated_at": "2026-12-04",
                                        }
                                    ]
                                },
                            }
                        ]
                    },
                }
            )
        if "/team-up" in url and req.method == "GET":
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "t1",
                                "type": "friend",
                                "title": "晚八点钓鱼",
                                "description": "一起钓鱼",
                                "game": "啊咪啦牌",
                                "starCode": "XBGD1234",
                                "authorName": "云果",
                                "authorUid": "100001",
                                "maxPlayers": 4,
                                "members": [{"displayName": "云果"}],
                                "startAt": "2026-12-04T12:00:00Z",
                                "status": "closed",
                            }
                        ]
                    },
                }
            )
        if "/shop/consignment/items" in url:
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "c1",
                                "item_name": "竹笋",
                                "item_count": 10,
                                "price": 50,
                                "star_code": "XBGD1234",
                                "author_name": "云果",
                                "created_at": "2026-12-04",
                            }
                        ]
                    },
                }
            )
        if "/shop/wanted/items" in url:
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "w1",
                                "item_name": "树胶",
                                "item_count": 5,
                                "author_name": "缇卡",
                            }
                        ]
                    },
                }
            )
        if "/shop/shop/items" in url:
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "s1",
                                "shop_type": "tv",
                                "items": ["月光桌", "竹笋"],
                                "note": "今日上新",
                                "author_name": "云果",
                                "created_at": "2026-12-04",
                            }
                        ]
                    },
                }
            )
        if "/planet-share" in url:
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "p1",
                                "title": "谷地工坊-迷宫76723",
                                "description": "花园迷宫",
                                "uploaderName": "建筑师",
                            }
                        ]
                    },
                }
            )
        return fail_response("unexpected url: " + url)

    client, transport = make_http(responder)
    adapter = XbgdAdapter(client, store)
    ctx = make_source_ctx(
        SourceConfig(
            id="xbgd",
            name="星光小站",
            base_url="https://xbgd.test/api",
            token="svc-token",
            timeout_ms=3000,
            cache_ttl_sec=300,
            domains=["ranking", "team", "trade", "shop", "planetShare"],
        )
    )

    entries = asyncio.run(adapter.get_rankings(None, ctx))
    assert entries and len(entries) == 1
    entry = entries[0]
    assert isinstance(entry, RankingEntry)
    assert (entry.id, entry.species, entry.category, entry.size_cm, entry.player_name, entry.catch_count) == (
        "r1",
        "草鱼",
        "鱼类",
        65.5,
        "云果",
        3,
    )
    assert asyncio.run(adapter.get_rankings("草", ctx)) == entries
    assert asyncio.run(adapter.get_rankings("不存在", ctx)) == []

    teams = asyncio.run(adapter.get_team_posts(ctx))
    assert teams and isinstance(teams[0], TeamPost)
    assert teams[0].type == "friend"
    assert teams[0].title == "晚八点钓鱼"
    assert teams[0].max_players == 4
    assert teams[0].member_count == 1
    assert teams[0].status == "closed"
    assert teams[0].planet_code == "XBGD1234"

    trades_all = asyncio.run(adapter.get_trades("all", ctx))
    assert trades_all is not None and {t.type for t in trades_all} == {"consignment", "wanted"}
    consignment = next(t for t in trades_all if t.type == "consignment")
    assert isinstance(consignment, TradeItem)
    assert consignment.item_name == "竹笋"
    assert consignment.quantity == 10
    assert consignment.price_ref == "50"
    wanted = next(t for t in trades_all if t.type == "wanted")
    assert wanted.item_name == "树胶"
    assert wanted.quantity == 5
    wanted_only = asyncio.run(adapter.get_trades("wanted", ctx))
    assert wanted_only is not None and [t.id for t in wanted_only] == ["w1"]

    reports = asyncio.run(adapter.get_shop_reports(ctx))
    assert reports and len(reports) == 1
    assert reports[0].shop_type == "tv"
    assert reports[0].items == ["月光桌", "竹笋"]
    assert reports[0].note == "今日上新"

    shares = asyncio.run(adapter.get_planet_shares(ctx))
    assert shares == [
        {
            "id": "p1",
            "code": "76723",
            "title": "谷地工坊-迷宫76723",
            "description": "花园迷宫",
            "authorName": "建筑师",
            "workshopUrl": "https://petitmaker.com.cn/?id=76723",
            "source": "星光小站",
        }
    ]

    # Expiring all caches while upstream is down returns stale copies for each domain.
    for key in ("ranking", "team", "trade_all", "trade_wanted", "shop", "planetShare"):
        _expire_cache(store, "xbgd", key)
    state["fail"] = True
    assert asyncio.run(adapter.get_rankings(None, ctx)) == entries
    assert [t.id for t in (asyncio.run(adapter.get_team_posts(ctx)) or [])] == ["t1"]
    assert [t.id for t in (asyncio.run(adapter.get_trades("all", ctx)) or [])] == ["c1", "w1"]
    assert [r.id for r in (asyncio.run(adapter.get_shop_reports(ctx)) or [])] == ["s1"]
    assert [p["id"] for p in (asyncio.run(adapter.get_planet_shares(ctx)) or [])] == ["p1"]
    assert all(req.headers.get("Authorization") == "Bearer svc-token" for req in transport.calls)
    assert all(req.headers.get("X-Service-Token") == "svc-token" for req in transport.calls)


def test_xbgd_create_team_post_requires_token_and_handles_errors(store: Any, make_http: Any) -> None:
    client, transport = make_http(lambda req: json_response({"success": True, "data": {"id": "created-1"}}))
    adapter = XbgdAdapter(client, store)
    no_token_ctx = make_source_ctx(SourceConfig(id="xbgd", name="星光小站", base_url="https://xbgd.test/api"))
    post = TeamPost(id="p1", title="晚八点钓鱼", content="一起钓鱼", planet_code="XBGD1234", time_slot="20:00")
    assert asyncio.run(adapter.create_team_post(post, no_token_ctx)) is None
    assert transport.calls == []

    ctx = make_source_ctx(
        SourceConfig(id="xbgd", name="星光小站", base_url="https://xbgd.test/api", token="tok", timeout_ms=4000)
    )
    created = asyncio.run(adapter.create_team_post(post, ctx))
    assert created is not None and created.id == "created-1" and created.source == "星光小站"
    assert transport.calls[0].method == "POST"
    assert transport.calls[0].url == "https://xbgd.test/api/team-up"
    assert transport.calls[0].body["title"] == "晚八点钓鱼"
    assert transport.calls[0].headers["Authorization"] == "Bearer tok"

    fail_client, _ = make_http(lambda req: fail_response("write denied"))
    fail_adapter = XbgdAdapter(fail_client, store)
    with pytest.raises(RuntimeError):
        asyncio.run(fail_adapter.create_team_post(post, ctx))


class _FakeMiyousheClient(IMiyousheClient):
    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.news_calls = 0
        self.gacha_calls = 0
        self.note_calls = 0

    async def fetch_news(self, limit: int = 10, options: NewsQueryOptions | None = None) -> list[NewsItem]:
        self.news_calls += 1
        if self.fail:
            raise RuntimeError("bbs down")
        return [
            NewsItem(
                id="real-1",
                title="正式米游社公告",
                summary="注入真实客户端后返回",
                url="https://www.miyoushe.com/planet/",
                kind="official",
                origin="米游社官方",
                published_at="2026-12-04T10:00:00+08:00",
                is_mock=False,
            )
        ][:limit]

    async def fetch_codes(self) -> list[RedeemCode]:
        return []

    async def fetch_gacha_records(self, uid: str) -> ReservedGachaSummary | None:
        self.gacha_calls += 1
        return ReservedGachaSummary(uid=uid, is_mock=False, note="ok")

    async def fetch_account_note(self, uid: str) -> ReservedAccountNote | None:
        self.note_calls += 1
        return ReservedAccountNote(uid=uid, is_mock=False, note="ok")


def test_miyoushe_adapter_supports_default_mock_and_custom_client_injection() -> None:
    adapter = MiyousheAdapter()
    ctx = make_source_ctx(
        SourceConfig(id="miyoushe", name="米游社", domains=["news", "gacha", "account"], reserved=False)
    )
    adapter.reset_client_to_mock()
    mock_news = asyncio.run(adapter.get_news(ctx))
    assert mock_news
    assert mock_news[0].is_mock is True
    assert asyncio.run(adapter.get_codes(ctx)) is None
    assert asyncio.run(adapter.get_gacha_summary("100001", ctx)).is_mock is True
    assert asyncio.run(adapter.get_account_note("100001", ctx)).is_mock is True

    custom = _FakeMiyousheClient()
    adapter.set_client(custom)
    real_news = asyncio.run(adapter.get_news(ctx))
    assert real_news and real_news[0].title == "正式米游社公告"
    assert real_news[0].is_mock is False
    assert custom.news_calls == 1
    assert asyncio.run(adapter.get_gacha_summary("100001", ctx)).uid == "100001"
    assert asyncio.run(adapter.get_account_note("100001", ctx)).uid == "100001"
    assert custom.gacha_calls == 1 and custom.note_calls == 1
    adapter.reset_client_to_mock()


def test_miyoushe_adapter_cooldown_cache_and_reserved_mock_fallback() -> None:
    custom = _FakeMiyousheClient()
    adapter = MiyousheAdapter(client=custom, base_cooldown_ms=60_000, max_cooldown_ms=120_000)
    ctx = make_source_ctx(SourceConfig(id="miyoushe", name="米游社", domains=["news"], reserved=False))
    first = asyncio.run(adapter.get_news(ctx, NewsQueryOptions(kind="official", limit=3)))
    assert first and first[0].id == "real-1"
    assert custom.news_calls == 1

    # During cooldown, cached results are served without touching the client.
    custom.fail = True
    cached = asyncio.run(adapter.get_news(ctx, NewsQueryOptions(kind="official", limit=3)))
    assert cached and cached[0].id == "real-1"
    assert custom.news_calls == 1

    # After cooldown, a failure records backoff; reserved + mock fallback returns mock news.
    adapter.backoff.reset()
    reserved_adapter = MiyousheAdapter(
        client=_FakeMiyousheClient(fail=True),
        base_cooldown_ms=1000,
        max_cooldown_ms=2000,
        allow_mock_fallback=True,
    )
    reserved_ctx = make_source_ctx(
        SourceConfig(id="miyoushe", name="米游社", domains=["news"], reserved=True)
    )
    fallback = asyncio.run(reserved_adapter.get_news(reserved_ctx))
    assert fallback and fallback[0].is_mock is True
    assert reserved_adapter.backoff.failure_count == 1
    assert isinstance(reserved_adapter.client, _FakeMiyousheClient)

    # Failure with no cache and no fallback propagates.
    plain_adapter = MiyousheAdapter(client=_FakeMiyousheClient(fail=True), base_cooldown_ms=1000)
    with pytest.raises(RuntimeError):
        asyncio.run(plain_adapter.get_news(ctx))


def test_manager_mock_enabled_news_fallback_and_disabled(make_config: Any, loader: Any, store: Any, make_http: Any) -> None:
    client, _ = make_http(lambda req: fail_response("all external sources down"))
    disabled = DataSourceManager(make_config(mock_enabled=False), loader, store, client)
    res_disabled = asyncio.run(
        disabled.query_first("news", lambda adapter, ctx: adapter.get_news(ctx, NewsQueryOptions(kind="official", limit=3)))
    )
    assert res_disabled.ok is False

    enabled = DataSourceManager(make_config(mock_enabled=True), loader, store, client)
    enabled.miyoushe_adapter.reset_client_to_mock()
    res = asyncio.run(
        enabled.query_first("news", lambda adapter, ctx: adapter.get_news(ctx, NewsQueryOptions(kind="official", limit=3)))
    )
    assert res.ok is True
    assert res.meta.source_id == "miyoushe"
    assert res.data and res.data[0].is_mock is True

    enabled.miyoushe_adapter.set_client(_FakeMiyousheClient(fail=True))
    res_mock = asyncio.run(
        enabled.query_first("news", lambda adapter, ctx: adapter.get_news(ctx, NewsQueryOptions(kind="official", limit=3)))
    )
    assert res_mock.ok is True
    assert res_mock.meta.source_id == "mock"
    assert res_mock.data and res_mock.data[0].is_mock is True


def test_mock_adapter_returns_explicit_mock_records() -> None:
    adapter = MockAdapter()
    ctx = make_source_ctx(SourceConfig(id="mock", name="Mock", is_mock=True))
    veg = asyncio.run(adapter.get_veg_prices(ctx))
    assert veg.items and all(item.crop for item in veg.items)
    team = asyncio.run(adapter.get_team_posts(ctx))
    assert team and team[0].is_mock is True
    invites = asyncio.run(adapter.get_invites(ctx))
    assert invites and invites[0]["isMock"] is True
    trades = asyncio.run(adapter.get_trades("consignment", ctx))
    assert trades and all(t.type == "consignment" and t.is_mock for t in trades)
    rankings = asyncio.run(adapter.get_rankings("草鱼", ctx))
    assert rankings and all(r.is_mock for r in rankings)
    shop = asyncio.run(adapter.get_shop_reports(ctx))
    assert shop and shop[0].is_mock is True
    shares = asyncio.run(adapter.get_planet_shares(ctx))
    assert shares and shares[0]["isMock"] is True
    news = asyncio.run(adapter.get_news(ctx, NewsQueryOptions(kind="official", limit=3)))
    assert news and news[0].is_mock is True
    assert asyncio.run(adapter.get_codes(ctx)) == []
    assert asyncio.run(adapter.get_gacha_summary("100001", ctx)).is_mock is True
    assert asyncio.run(adapter.get_account_note("100001", ctx)).is_mock is True


def test_local_and_recipe_adapter_behaviour(loader: Any, store: Any) -> None:
    local = LocalAdapter(loader, store)
    ctx = make_source_ctx(SourceConfig(id="local", name="本地"))
    assert len(asyncio.run(local.get_recipes(ctx))) == 12
    assert len(asyncio.run(local.get_items(ctx))) == 27
    assert len(asyncio.run(local.get_neighbors(ctx))) == 7
    assert len(asyncio.run(local.get_islands(ctx))) == 5
    assert len(asyncio.run(local.get_crossbreed(ctx))) == 6
    assert len(asyncio.run(local.get_guides(ctx))) == 7
    codes = asyncio.run(local.get_codes(ctx))
    assert len(codes) == 12 and any(c.code == "XBGD1204" for c in codes)

    # Empty UGC returns None before any local write.
    assert asyncio.run(local.get_team_posts(ctx)) is None
    assert asyncio.run(local.get_invites(ctx)) is None
    assert asyncio.run(local.get_trades("all", ctx)) is None
    assert asyncio.run(local.get_rankings(None, ctx)) is None
    assert asyncio.run(local.get_shop_reports(ctx)) is None
    assert asyncio.run(local.get_planet_shares(ctx)) is None
    assert asyncio.run(local.get_veg_prices(ctx)) is None

    post = TeamPost(id="ugc-1", title="本地组队", author_qq="100001")
    asyncio.run(local.create_team_post(post, ctx))
    posts = asyncio.run(local.get_team_posts(ctx))
    assert posts and posts[0].id == "ugc-1"
    ok, msg = asyncio.run(local.close_team_post("ugc-1", "999999", False, ctx))
    assert ok is False and "仅发布者本人或管理员" in msg
    ok, msg = asyncio.run(local.close_team_post("ugc-1", "999999", True, ctx))
    assert ok is True and msg == ""
    assert asyncio.run(local.get_team_posts(ctx))[0].status == "closed"
    ok, msg = asyncio.run(local.close_team_post("missing", "999999", True, ctx))
    assert ok is False and "未找到编号" in msg

    asyncio.run(local.create_invite({"code": "ab12cd34", "activity": "star_gift"}, ctx))
    asyncio.run(local.create_invite({"code": "AB12CD34", "activity": "star_gift", "pinned": True}, ctx))
    invites = asyncio.run(local.get_invites(ctx))
    assert invites and len(invites) == 1 and invites[0]["pinned"] is True

    trade = TradeItem(id="tr1", type="consignment", item_name="竹笋", quantity=3)
    asyncio.run(local.create_trade(trade, ctx))
    assert [t.id for t in (asyncio.run(local.get_trades("consignment", ctx)) or [])] == ["tr1"]
    assert asyncio.run(local.get_trades("wanted", ctx)) is None

    smaller = RankingEntry(id="rk1", species="草鱼", category="鱼类", size_cm=50.0, player_name="云果", player_qq="100001")
    bigger = RankingEntry(id="rk2", species="草鱼", category="鱼类", size_cm=70.0, player_name="云果", player_qq="100001")
    asyncio.run(local.submit_ranking(smaller, ctx))
    kept = asyncio.run(local.submit_ranking(bigger, ctx))
    assert kept.size_cm == 70.0
    regressed = asyncio.run(local.submit_ranking(smaller, ctx))
    assert regressed.size_cm == 70.0
    assert len(asyncio.run(local.get_rankings("草", ctx))) == 1

    from planet.models.types import ShopReport

    asyncio.run(local.create_shop_report(ShopReport(id="sh1", items=["竹笋"]), ctx))
    assert [r.id for r in (asyncio.run(local.get_shop_reports(ctx)) or [])] == ["sh1"]
    asyncio.run(local.create_planet_share({"id": "ps1", "title": "分享"}, ctx))
    assert asyncio.run(local.get_planet_shares(ctx)) == [{"id": "ps1", "title": "分享"}]
    store.write_json(
        "ugc/vegPrices.json",
        {
            "roundLabel": "本地轮次",
            "nextRefreshAt": "2026-12-04T12:00:00+08:00",
            "countdownText": "1小时",
            "presets": ["番茄"],
            "items": [{"crop": "番茄", "price": 100, "prevPrice": 90, "changePct": 11.1, "trend": "up"}],
        },
    )
    veg = asyncio.run(local.get_veg_prices(ctx))
    assert veg is not None and veg.round_label == "本地轮次" and veg.items[0].crop == "番茄"

    bugu = BugubookAdapter(loader)
    assert asyncio.run(bugu.get_recipes(ctx))
    buyan = BuyanAdapter(loader)
    assert asyncio.run(buyan.get_recipes(ctx))


def _query(req: Any) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(req.url).query, keep_blank_values=True))


def test_fetch_paged_items_cursor_search_headers_and_error_termination(make_http: Any) -> None:
    calls: list[tuple[Any, dict[str, str]]] = []

    def responder(req: Any) -> Any:
        query = _query(req)
        calls.append((req, query))
        cursor = query.get("cursor", "")
        if not cursor:
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [{"id": "1"}, "not-a-dict"],
                        "hasMore": True,
                        "nextCursor": "next+/=",
                    },
                }
            )
        if cursor == "next+/=":
            return json_response(
                {
                    "success": True,
                    "data": {
                        "tickets": [{"id": "2"}],
                        "hasMore": True,
                        "nextCursor": "same",
                    },
                }
            )
        if cursor == "same":
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [{"id": "3"}],
                        "hasMore": True,
                        # Repeated cursor must terminate pagination.
                        "nextCursor": "same",
                    },
                }
            )
        raise AssertionError(f"unexpected cursor {cursor}")

    client, _ = make_http(responder)
    rows, ok, error = asyncio.run(
        _fetch_paged_items(
            client,
            "https://xbgd.test/api/tickets?type=vegetable_price",
            timeout_ms=4321,
            item_keys=("items", "tickets"),
            search="番茄 100%",
            max_pages=10,
            headers={"Authorization": "Bearer paged", "X-Service-Token": "paged"},
        )
    )
    assert [row["id"] for row in rows] == ["1", "2", "3"]
    assert ok is True and error == ""
    assert len(calls) == 3
    assert all(query["limit"] == "100" and query["search"] == "番茄 100%" for _, query in calls)
    assert "search=%E7%95%AA%E8%8C%84%20100%25" in calls[0][0].url
    assert "cursor" not in calls[0][1]
    assert calls[0][1]["type"] == "vegetable_price"
    assert calls[1][1]["cursor"] == "next+/="
    assert "cursor=next%2B%2F%3D" in calls[1][0].url
    assert calls[2][1]["cursor"] == "same"
    assert all(req.timeout_ms == 4321 for req, _ in calls)
    assert all(req.headers.get("Authorization") == "Bearer paged" for req, _ in calls)
    assert all(req.headers.get("X-Service-Token") == "paged" for req, _ in calls)

    fail_state = {"calls": 0}

    def fail_responder(req: Any) -> Any:
        fail_state["calls"] += 1
        if fail_state["calls"] == 1:
            return json_response(
                {
                    "success": True,
                    "data": {"items": [{"id": "ok"}], "hasMore": True, "nextCursor": "c1"},
                }
            )
        return fail_response("page 2 down")

    fail_client, fail_transport = make_http(fail_responder)
    rows, ok, error = asyncio.run(
        _fetch_paged_items(fail_client, "https://xbgd.test/api/items", timeout_ms=1000, max_pages=5)
    )
    assert rows == [{"id": "ok"}]
    assert ok is False and error == "page 2 down"
    assert len(fail_transport.calls) == 2

    loop_state = {"calls": 0}

    def loop_responder(req: Any) -> Any:
        loop_state["calls"] += 1
        return json_response(
            {
                "success": True,
                "data": {
                    "items": [{"id": str(loop_state["calls"])}],
                    "hasMore": True,
                    "nextCursor": f"c{loop_state['calls']}",
                },
            }
        )

    loop_client, loop_transport = make_http(loop_responder)
    rows, ok, error = asyncio.run(
        _fetch_paged_items(loop_client, "https://xbgd.test/api/items", timeout_ms=1000, max_pages=2)
    )
    assert [row["id"] for row in rows] == ["1", "2"]
    assert ok is True and error == ""
    assert len(loop_transport.calls) == 2

    # Empty nextCursor with hasMore=True terminates immediately.
    empty_client, empty_transport = make_http(
        lambda req: json_response(
            {"success": True, "data": {"items": [{"id": "1"}], "hasMore": True, "nextCursor": ""}}
        )
    )
    rows, ok, _ = asyncio.run(
        _fetch_paged_items(empty_client, "https://xbgd.test/api/items", timeout_ms=1000)
    )
    assert [row["id"] for row in rows] == ["1"] and ok is True
    assert len(empty_transport.calls) == 1

    # Non-dict payload is treated as an empty page without crashing.
    bad_client, bad_transport = make_http(
        lambda req: json_response({"success": True, "data": "not-a-dict"})
    )
    rows, ok, error = asyncio.run(
        _fetch_paged_items(bad_client, "https://xbgd.test/api/items", timeout_ms=1000)
    )
    assert rows == [] and ok is True and error == ""
    assert len(bad_transport.calls) == 1


def test_xbgd_paged_reads_forward_search_limit_headers_cache_and_stale(
    store: Any, make_http: Any
) -> None:
    state = {"fail": False}
    calls: list[tuple[Any, dict[str, str]]] = []

    def responder(req: Any) -> Any:
        query = _query(req)
        calls.append((req, query))
        if state["fail"]:
            return fail_response("xbgd paged down")
        path = urlsplit(req.url).path
        cursor = query.get("cursor", "")
        if path.endswith("/tickets"):
            if not cursor:
                return json_response(
                    {
                        "success": True,
                        "data": {
                            "tickets": [
                                {
                                    "crop_name": "番茄",
                                    "price": 120,
                                    "prev_price": 100,
                                    "author_name": "云果",
                                    "star_code": "ABCD1234",
                                }
                            ],
                            "hasMore": True,
                            "nextCursor": "next+/=",
                        },
                    }
                )
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [{"crop_name": "卷心菜", "price": 90, "prev_price": 100}],
                        "hasMore": False,
                    },
                }
            )
        if path.endswith("/admin/vegetable-preset/public"):
            return json_response({"success": True, "data": ["番茄", "土豆"]})
        if path.endswith("/shop/shop/items"):
            if not cursor:
                return json_response(
                    {
                        "success": True,
                        "data": {
                            "items": [
                                {
                                    "id": "s1",
                                    "shop_type": "tv",
                                    "items": ["月光桌"],
                                    "note": "今日上新",
                                    "author_name": "云果",
                                    "created_at": "2026-12-04",
                                }
                            ],
                            "hasMore": True,
                            "nextCursor": "shop-c1",
                        },
                    }
                )
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {"id": "s2", "shop_type": "glenn", "item_name": "竹笋", "note": "第二页"}
                        ],
                        "hasMore": False,
                    },
                }
            )
        if path.endswith("/shop/consignment/items"):
            if not cursor:
                return json_response(
                    {
                        "success": True,
                        "data": {
                            "items": [
                                {
                                    "id": "c1",
                                    "item_name": "竹笋",
                                    "item_count": 2,
                                    "price": 30,
                                }
                            ],
                            "hasMore": True,
                            "nextCursor": "trade-c1",
                        },
                    }
                )
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [{"id": "c2", "item_name": "树胶", "item_count": 1}],
                        "hasMore": False,
                    },
                }
            )
        if path.endswith("/shop/wanted/items"):
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {"id": "w1", "item_name": "树胶", "item_count": 5, "price": "20"}
                        ],
                        "hasMore": False,
                    },
                }
            )
        return fail_response(f"unexpected url {req.url}")

    client, transport = make_http(responder)
    adapter = XbgdAdapter(client, store)
    ctx = make_source_ctx(
        SourceConfig(
            id="xbgd",
            name="星光小站",
            base_url="https://xbgd.test/api",
            token="svc-token",
            timeout_ms=4200,
            cache_ttl_sec=300,
            domains=["vegPrices", "shop", "trade"],
        )
    )

    veg = asyncio.run(adapter.get_veg_prices(ctx, search="番茄 100%"))
    assert veg is not None
    assert veg.presets == ["番茄", "土豆"]
    assert [(item.crop, item.price, item.prev_price, item.trend) for item in veg.items] == [
        ("番茄", 120.0, 100.0, "up"),
        ("卷心菜", 90.0, 100.0, "down"),
    ]
    ticket_calls = [
        (req, query)
        for req, query in calls
        if urlsplit(req.url).path.endswith("/tickets")
    ]
    assert len(ticket_calls) == 2
    assert all(query["limit"] == "100" and query["search"] == "番茄 100%" for _, query in ticket_calls)
    assert "cursor" not in ticket_calls[0][1]
    assert ticket_calls[1][1]["cursor"] == "next+/="
    assert "cursor=next%2B%2F%3D" in ticket_calls[1][0].url
    preset_call = next(
        req for req, _ in calls if urlsplit(req.url).path.endswith("/admin/vegetable-preset/public")
    )
    assert preset_call.headers.get("Authorization") == "Bearer svc-token"

    # Fresh cache serves without any network request, even while upstream is down.
    state["fail"] = True
    calls_before = len(calls)
    cached = asyncio.run(adapter.get_veg_prices(ctx))
    assert cached is not None and len(cached.items) == 2
    assert len(calls) == calls_before

    # Expired cache falls back to stale cached data on outage.
    _expire_cache(store, "xbgd", "vegPrices")
    stale = asyncio.run(adapter.get_veg_prices(ctx))
    assert stale is not None and stale.items[0].crop == "番茄"
    assert len(calls) == calls_before + 2

    # Shop reports use limit=100 cursor pagination + search + token headers.
    state["fail"] = False
    shop = asyncio.run(adapter.get_shop_reports(ctx, search="竹笋"))
    assert shop is not None
    assert [report.id for report in shop] == ["s1", "s2"]
    assert shop[0].shop_type == "tv" and shop[0].items == ["月光桌"]
    assert shop[1].shop_type == "glenn" and shop[1].items == ["竹笋"]
    shop_calls = [
        (req, query)
        for req, query in calls
        if urlsplit(req.url).path.endswith("/shop/shop/items")
    ]
    assert len(shop_calls) == 2
    assert all(query["limit"] == "100" and query["search"] == "竹笋" for _, query in shop_calls)
    assert "cursor" not in shop_calls[0][1]
    assert shop_calls[1][1]["cursor"] == "shop-c1"

    state["fail"] = True
    calls_before = len(calls)
    stale_shop = asyncio.run(adapter.get_shop_reports(ctx))
    assert stale_shop is not None and [report.id for report in stale_shop] == ["s1", "s2"]
    assert len(calls) == calls_before + 1

    # Trade endpoints use limit=100 cursor pagination + search + token headers.
    state["fail"] = False
    trades = asyncio.run(adapter.get_trades("all", ctx, search="树胶"))
    assert trades is not None
    assert [(item.id, item.type, item.item_name, item.quantity) for item in trades] == [
        ("c1", "consignment", "竹笋", 2),
        ("c2", "consignment", "树胶", 1),
        ("w1", "wanted", "树胶", 5),
    ]
    trade_calls = [
        (req, query)
        for req, query in calls
        if "/shop/consignment/items" in urlsplit(req.url).path
        or "/shop/wanted/items" in urlsplit(req.url).path
    ]
    assert len(trade_calls) == 3
    assert all(query["limit"] == "100" and query["search"] == "树胶" for _, query in trade_calls)
    consignment_calls = [
        (req, query)
        for req, query in trade_calls
        if "/shop/consignment/items" in urlsplit(req.url).path
    ]
    assert len(consignment_calls) == 2
    assert consignment_calls[1][1]["cursor"] == "trade-c1"

    # Stale cache fallback for trades when both endpoints fail.
    state["fail"] = True
    calls_before = len(calls)
    stale_trades = asyncio.run(adapter.get_trades("all", ctx))
    assert stale_trades is not None
    assert [item.id for item in stale_trades] == ["c1", "c2", "w1"]
    assert len(calls) == calls_before + 2
    assert all(req.headers.get("Authorization") == "Bearer svc-token" for req, _ in calls)
    assert all(req.headers.get("X-Service-Token") == "svc-token" for req, _ in calls)

    # When no token is configured, read requests must not carry auth headers.
    no_token_calls: list[Any] = []

    def no_token_responder(req: Any) -> Any:
        no_token_calls.append(req)
        return json_response({"success": True, "data": {"items": [], "hasMore": False}})

    no_token_http, _ = make_http(no_token_responder)
    no_token_ctx = make_source_ctx(
        SourceConfig(
            id="xbgd",
            name="星光小站",
            base_url="https://xbgd.test/api",
            token="",
            timeout_ms=1000,
            cache_ttl_sec=0,
        )
    )
    no_token_adapter = XbgdAdapter(no_token_http, type(store)(store.base_dir / "notoken"))
    assert asyncio.run(no_token_adapter.get_shop_reports(no_token_ctx)) is None
    assert no_token_calls
    assert "Authorization" not in no_token_calls[0].headers
    assert "X-Service-Token" not in no_token_calls[0].headers
    assert "limit=100" in no_token_calls[0].url
    assert "search=" not in no_token_calls[0].url


def test_xbgd_paged_partial_failures_preset_only_and_trade_stale(
    store: Any, make_http: Any
) -> None:
    state = {
        "fail_tickets": True,
        "fail_preset": False,
        "fail_consignment": False,
        "fail_wanted": False,
        "fail_shop": False,
    }

    def responder(req: Any) -> Any:
        path = urlsplit(req.url).path
        if path.endswith("/tickets"):
            if state["fail_tickets"]:
                return fail_response("tickets down")
            return json_response({"success": True, "data": {"items": [], "hasMore": False}})
        if path.endswith("/admin/vegetable-preset/public"):
            if state["fail_preset"]:
                return fail_response("preset down")
            return json_response({"success": True, "data": ["番茄"]})
        if path.endswith("/shop/consignment/items"):
            if state["fail_consignment"]:
                return fail_response("consignment down")
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [{"id": "c1", "item_name": "竹笋", "item_count": 1}],
                        "hasMore": False,
                    },
                }
            )
        if path.endswith("/shop/wanted/items"):
            if state["fail_wanted"]:
                return fail_response("wanted down")
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [{"id": "w1", "item_name": "树胶", "item_count": 3}],
                        "hasMore": False,
                    },
                }
            )
        if path.endswith("/shop/shop/items"):
            if state["fail_shop"]:
                return fail_response("shop down")
            return json_response(
                {"success": True, "data": {"items": [], "hasMore": False}}
            )
        return fail_response("unexpected url")

    client, _ = make_http(responder)
    adapter = XbgdAdapter(client, store)
    ctx = make_source_ctx(
        SourceConfig(
            id="xbgd",
            name="星光小站",
            base_url="https://xbgd.test/api",
            token="tok",
            timeout_ms=1000,
            cache_ttl_sec=300,
        )
    )

    # Tickets fail but preset succeeds: no stale cache exists, so veg prices return None.
    assert asyncio.run(adapter.get_veg_prices(ctx)) is None

    # One trade endpoint failing still returns the successful endpoint's rows.
    state["fail_wanted"] = True
    partial = asyncio.run(adapter.get_trades("all", ctx))
    assert partial is not None
    assert [item.id for item in partial] == ["c1"]
    assert partial[0].type == "consignment"

    # Requesting only the failing endpoint raises when there is no stale cache.
    with pytest.raises(RuntimeError, match="wanted down"):
        asyncio.run(adapter.get_trades("wanted", ctx))

    # Fresh cache from the partial success is used when both endpoints later fail.
    state["fail_consignment"] = True
    _expire_cache(store, "xbgd", "trade_all")
    stale = asyncio.run(adapter.get_trades("all", ctx))
    assert stale is not None and [item.id for item in stale] == ["c1"]

    # Shop failure without cache raises; tickets + preset failing without cache raises from veg path.
    state["fail_shop"] = True
    with pytest.raises(RuntimeError, match="shop down"):
        asyncio.run(adapter.get_shop_reports(ctx))
    fresh_store = type(store)(store.base_dir / "fresh-fail")
    fresh_adapter = XbgdAdapter(client, fresh_store)
    state["fail_preset"] = True
    with pytest.raises(RuntimeError, match="tickets down"):
        asyncio.run(fresh_adapter.get_veg_prices(ctx))
