"""Phase 2 regression tests for SiteApiClient pagination/search and CommunityService shop/trade flows."""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from planet.config import PluginConfig
from planet.data.loader import PlanetDataLoader
from planet.fuzzy import resolve_alias
from planet.models.types import (
    BindAccount,
    SourceConfig,
    SourceMeta,
    SourceResult,
    TradeItem,
)
from planet.services.community import CommunityService
from planet.sources.base import SourceAdapter, SourceQueryContext
from planet.sources.site_api import SiteApiClient
from planet.storage import JsonStore
from tests.support import fail_response, json_response, make_http_client


def _query(req: Any) -> dict[str, str]:
    return dict(parse_qsl(urlsplit(req.url).query, keep_blank_values=True))


def test_site_api_get_shop_items_search_cursor_encoding_and_termination() -> None:
    calls: list[dict[str, str]] = []

    def responder(req: Any) -> Any:
        query = _query(req)
        calls.append(query)
        cursor = query.get("cursor", "")
        if not cursor:
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "s1",
                                "item_name": "竹笋",
                                "author_name": "云果",
                                "author_uid": "100001",
                                "star_code": "XBGD1234",
                                "likes": 3,
                                "created_at": "2026-12-04T08:00:00+08:00",
                                "status": "active",
                            }
                        ],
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
                        "items": [
                            {
                                "id": "s2",
                                "itemName": "树胶",
                                "authorName": "缇卡",
                                "starCode": "AB12CD34",
                            }
                        ],
                        "hasMore": True,
                        # Repeated cursor must terminate pagination instead of looping forever.
                        "nextCursor": "next+/=",
                    },
                }
            )
        raise AssertionError(f"unexpected cursor {cursor}")

    http, transport = make_http_client(responder)
    client = SiteApiClient(http, base_url="https://xbgd.test/api")
    items = asyncio.run(client.get_shop_items())
    assert items == [
        {
            "id": "s1",
            "itemName": "竹笋",
            "authorName": "云果",
            "authorUid": "100001",
            "starCode": "XBGD1234",
            "likes": 3,
            "createdAt": "2026-12-04T08:00:00+08:00",
            "status": "active",
        },
        {
            "id": "s2",
            "itemName": "树胶",
            "authorName": "缇卡",
            "authorUid": "",
            "starCode": "AB12CD34",
            "likes": 0,
            "createdAt": "",
            "status": "",
        },
    ]
    assert len(transport.calls) == 2
    assert calls[0]["limit"] == "100"
    assert "cursor" not in calls[0] and "search" not in calls[0]
    assert calls[1]["limit"] == "100"
    assert calls[1]["cursor"] == "next+/="
    assert "cursor=next%2B%2F%3D" in transport.calls[1].url
    assert urlsplit(transport.calls[0].url).path.endswith("/shop/shop/items")

    search_calls: list[dict[str, str]] = []

    def search_responder(req: Any) -> Any:
        search_calls.append(_query(req))
        return json_response(
            {
                "success": True,
                "data": {
                    "items": [{"id": "s3", "item_name": "番茄", "star_code": "XBGD1234"}],
                    "hasMore": False,
                    "nextCursor": "",
                },
            }
        )

    search_http, search_transport = make_http_client(search_responder)
    search_client = SiteApiClient(search_http, base_url="https://xbgd.test/api")
    search_items = asyncio.run(search_client.get_shop_items(search="  番茄 100%  "))
    assert [item["itemName"] for item in search_items] == ["番茄"]
    assert len(search_calls) == 1
    assert search_calls[0]["limit"] == "100"
    assert search_calls[0]["search"] == "番茄 100%"
    assert "search=%E7%95%AA%E8%8C%84%20100%25" in search_transport.calls[0].url

    trimmed_calls: list[dict[str, str]] = []

    def trimmed_responder(req: Any) -> Any:
        trimmed_calls.append(_query(req))
        return json_response({"success": True, "data": {"items": [], "hasMore": False, "nextCursor": ""}})

    trimmed_http, _ = make_http_client(trimmed_responder)
    trimmed_client = SiteApiClient(trimmed_http, base_url="https://xbgd.test/api")
    assert asyncio.run(trimmed_client.get_shop_items(search="   ")) == []
    assert "search" not in trimmed_calls[0]

    # Empty nextCursor with hasMore=True still terminates after the first page.
    def empty_cursor_responder(req: Any) -> Any:
        return json_response(
            {"success": True, "data": {"items": [{"id": "s1"}], "hasMore": True, "nextCursor": ""}}
        )

    empty_http, empty_transport = make_http_client(empty_cursor_responder)
    empty_client = SiteApiClient(empty_http, base_url="https://xbgd.test/api")
    assert len(asyncio.run(empty_client.get_shop_items())) == 1
    assert len(empty_transport.calls) == 1


def test_site_api_get_shop_items_page_caps_50_without_search_and_200_with_search() -> None:
    def run_case(search: str, expected_pages: int) -> None:
        calls: list[dict[str, str]] = []

        def responder(req: Any) -> Any:
            query = _query(req)
            calls.append(query)
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [{"id": f"i{len(calls)}"}],
                        "hasMore": True,
                        "nextCursor": f"c{len(calls)}",
                    },
                }
            )

        http, _ = make_http_client(responder)
        client = SiteApiClient(http, base_url="https://xbgd.test/api")
        items = asyncio.run(client.get_shop_items(search=search))
        assert len(items) == expected_pages
        assert len(calls) == expected_pages
        assert all(query["limit"] == "100" for query in calls)
        if search:
            assert all(query["search"] == "番茄" for query in calls)
        else:
            assert all("search" not in query for query in calls)

    for search, expected_pages in (("", 50), ("番茄", 200)):
        run_case(search, expected_pages)


def test_site_api_get_shop_items_errors() -> None:
    http, _ = make_http_client(lambda req: fail_response("shop down"))
    with pytest.raises(RuntimeError, match="shop down"):
        asyncio.run(SiteApiClient(http, base_url="https://xbgd.test/api").get_shop_items())
    http2, _ = make_http_client(lambda req: json_response({"success": False, "message": "bad request"}))
    with pytest.raises(RuntimeError, match="bad request"):
        asyncio.run(SiteApiClient(http2, base_url="https://xbgd.test/api").get_shop_items())


def test_site_api_trade_cursor_pagination_search_mapping_and_errors() -> None:
    consignment_calls: list[dict[str, str]] = []

    def consignment_responder(req: Any) -> Any:
        query = _query(req)
        consignment_calls.append(query)
        cursor = query.get("cursor", "")
        if not cursor:
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "c1",
                                "item_name": "竹笋",
                                "price": 50,
                                "item_count": 10,
                                "author_name": "云果",
                                "star_code": "XBGD1234",
                                "created_at": "2026-12-04",
                            }
                        ],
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
                        "items": [
                            {
                                "id": "c2",
                                "itemName": "树胶",
                                "price": 20,
                                "count": 3,
                                "author_name": "缇卡",
                                "starCode": "AB12CD34",
                            }
                        ],
                        "hasMore": True,
                        # Repeated cursor terminates the loop after this page.
                        "nextCursor": "next+/=",
                    },
                }
            )
        raise AssertionError(f"unexpected cursor {cursor}")

    http, transport = make_http_client(consignment_responder)
    client = SiteApiClient(http, base_url="https://xbgd.test/api")
    rows = asyncio.run(client.get_consignment(search=" 竹 笋 "))
    assert rows == [
        {
            "id": "c1",
            "itemName": "竹笋",
            "price": 50,
            "count": 10,
            "authorName": "云果",
            "starCode": "XBGD1234",
            "createdAt": "2026-12-04",
        },
        {
            "id": "c2",
            "itemName": "树胶",
            "price": 20,
            "count": 3,
            "authorName": "缇卡",
            "starCode": "AB12CD34",
            "createdAt": "",
        },
    ]
    assert len(transport.calls) == 2
    assert consignment_calls[0]["limit"] == "100"
    assert consignment_calls[0]["search"] == "竹 笋"
    assert "cursor" not in consignment_calls[0]
    assert consignment_calls[1]["cursor"] == "next+/="
    assert "cursor=next%2B%2F%3D" in transport.calls[1].url
    assert all(urlsplit(req.url).path.endswith("/shop/consignment/items") for req in transport.calls)

    wanted_calls: list[dict[str, str]] = []

    def wanted_responder(req: Any) -> Any:
        wanted_calls.append(_query(req))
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
                            "star_code": "AB12CD34",
                            "description": "可换蔬菜",
                            "created_at": "2026-12-04",
                        }
                    ],
                    "hasMore": False,
                    "nextCursor": "",
                },
            }
        )

    wanted_http, wanted_transport = make_http_client(wanted_responder)
    wanted_client = SiteApiClient(wanted_http, base_url="https://xbgd.test/api")
    wanted = asyncio.run(wanted_client.get_wanted(search="树胶"))
    assert wanted == [
        {
            "id": "w1",
            "itemName": "树胶",
            "count": 5,
            "authorName": "缇卡",
            "starCode": "AB12CD34",
            "note": "可换蔬菜",
            "createdAt": "2026-12-04",
        }
    ]
    assert wanted_calls[0]["limit"] == "100"
    assert wanted_calls[0]["search"] == "树胶"
    assert urlsplit(wanted_transport.calls[0].url).path.endswith("/shop/wanted/items")

    # Empty nextCursor with hasMore=True terminates after one page.
    def empty_cursor_responder(req: Any) -> Any:
        return json_response(
            {"success": True, "data": {"items": [{"id": "w2", "item_name": "树胶"}], "hasMore": True, "nextCursor": ""}}
        )

    empty_http, empty_transport = make_http_client(empty_cursor_responder)
    empty_rows = asyncio.run(
        SiteApiClient(empty_http, base_url="https://xbgd.test/api").get_wanted()
    )
    assert [row["id"] for row in empty_rows] == ["w2"]
    assert len(empty_transport.calls) == 1

    http_fail, _ = make_http_client(lambda req: fail_response("trade down"))
    with pytest.raises(RuntimeError, match="trade down"):
        asyncio.run(SiteApiClient(http_fail, base_url="https://xbgd.test/api").get_consignment())
    with pytest.raises(RuntimeError, match="trade down"):
        asyncio.run(SiteApiClient(http_fail, base_url="https://xbgd.test/api").get_wanted())


class StubCatalog:
    def __init__(self, loader: PlanetDataLoader) -> None:
        self.loader = loader

    def resolve_alias(self, query: str) -> str:
        return resolve_alias(query, self.loader.get_alias_map())


class FakeSiteApi:
    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.shop_items: list[dict[str, Any]] = []
        self.consignment: list[dict[str, Any]] = []
        self.wanted: list[dict[str, Any]] = []
        self.published: list[tuple[str, str]] = []
        self.publish_errors: dict[str, Exception] = {}
        self.raise_get_shop = False
        self.raise_get_consignment = False
        self.raise_get_wanted = False

    async def get_shop_items(self, search: str = "") -> list[dict[str, Any]]:
        self.calls.append(("get_shop_items", search))
        if self.raise_get_shop:
            raise RuntimeError("shop api down")
        return list(self.shop_items)

    async def publish_shop(self, bind: BindAccount, name: str) -> Any:
        self.calls.append(("publish_shop", name))
        error = self.publish_errors.get(name)
        if error is not None:
            raise error
        self.published.append((bind.uid, name))
        return {"id": "created"}

    async def get_consignment(self, search: str = "") -> list[dict[str, Any]]:
        self.calls.append(("get_consignment", search))
        if self.raise_get_consignment:
            raise RuntimeError("consignment api down")
        return list(self.consignment)

    async def get_wanted(self, search: str = "") -> list[dict[str, Any]]:
        self.calls.append(("get_wanted", search))
        if self.raise_get_wanted:
            raise RuntimeError("wanted api down")
        return list(self.wanted)


class FakeSourceManager:
    def __init__(self, adapters: list[SourceAdapter] | None = None) -> None:
        self.adapters = list(adapters or [])
        self.domains: list[str] = []
        self.errors: list[str] = []

    async def query_first(self, domain: str, fn: Any) -> SourceResult[Any]:
        self.domains.append(domain)
        for adapter in self.adapters:
            ctx = SourceQueryContext(config=SourceConfig(id=adapter.id, name=adapter.id))
            try:
                data = await fn(adapter, ctx)
            except Exception as exc:  # noqa: BLE001 - mirrors DataSourceManager error collection
                self.errors.append(str(exc))
                continue
            if data:
                return SourceResult(
                    ok=True,
                    data=data,
                    meta=SourceMeta(source_id=adapter.id, source_name=adapter.id),
                )
        return SourceResult(
            ok=False,
            data=None,
            meta=SourceMeta(source_id="none", source_name="无可用数据源"),
            error="no source",
        )


class SearchTradeAdapter(SourceAdapter):
    id = "xbgd"

    def __init__(self, items: list[TradeItem]) -> None:
        self.items = list(items)
        self.calls: list[tuple[str, str]] = []

    async def get_trades(self, trade_type: Any, ctx: Any, search: str = "") -> list[TradeItem]:
        self.calls.append((trade_type, search))
        return list(self.items)


class LegacyTradeAdapter(SourceAdapter):
    id = "local"

    def __init__(self, items: list[TradeItem]) -> None:
        self.items = list(items)
        self.calls: list[tuple[str]] = []

    async def get_trades(self, trade_type: Any, ctx: Any) -> list[TradeItem]:
        self.calls.append((trade_type,))
        return list(self.items)


def _community(
    loader: PlanetDataLoader,
    store: JsonStore,
    site_api: Any,
    source_manager: Any = None,
    config: PluginConfig | None = None,
) -> CommunityService:
    return CommunityService(
        config or PluginConfig(),
        loader,
        store,
        source_manager or FakeSourceManager(),
        site_api,
        StubCatalog(loader),  # type: ignore[arg-type]
    )


def _bind() -> BindAccount:
    return BindAccount(
        game_name="云果",
        uid="1000001",
        star_code="AB12CD34",
        nickname="群名片",
    )


def test_community_get_shop_groups_search_alias_fuzzy_dedup_and_empty(
    loader: PlanetDataLoader, store: JsonStore
) -> None:
    site = FakeSiteApi()
    site.shop_items = [
        {
            "itemName": "竹笋",
            "starCode": "XBGD1234",
            "authorName": "云果",
            "createdAt": "2026-12-04T08:00:00+08:00",
        },
        {
            "itemName": "竹笋",
            "starCode": "XBGD1234",
            "authorName": "云果",
            "createdAt": "2026-12-04T08:01:00+08:00",
        },
        {
            "itemName": "月光桌",
            "starCode": "AB12CD34",
            "authorName": "缇卡",
            "createdAt": "2026-12-04T08:02:00+08:00",
        },
    ]
    community = _community(loader, store, site)

    groups, empty = asyncio.run(community.get_shop_groups())
    assert empty == ""
    assert site.calls[-1] == ("get_shop_items", "")
    assert [group["label"] for group in groups] == ["星空码 XBGD1234", "星空码 AB12CD34"]
    assert groups[0]["count"] == "1件"
    assert [item["name"] for item in groups[0]["items"]] == ["竹笋"]
    assert groups[1]["count"] == "1件"
    assert [item["name"] for item in groups[1]["items"]] == ["月光桌"]
    assert groups[0]["star_code"] == "XBGD1234"

    detail_groups, _ = asyncio.run(community.get_shop_groups(dedup=False))
    assert [group["label"] for group in detail_groups] == ["星空码 XBGD1234", "星空码 AB12CD34"]
    assert detail_groups[0]["count"] == "2件"
    assert [item["name"] for item in detail_groups[0]["items"]] == ["竹笋", "竹笋"]

    # Keyword is trimmed and forwarded as the server-side search parameter.
    filtered, empty = asyncio.run(community.get_shop_groups(keyword=" 竹笋 "))
    assert empty == ""
    assert site.calls[-1] == ("get_shop_items", "竹笋")
    assert [group["label"] for group in filtered] == ["星空码 XBGD1234"]
    assert [item["name"] for item in filtered[0]["items"]] == ["竹笋"]

    # Alias resolution finds 番茄 when querying 西红柿.
    site.shop_items = [
        {"itemName": "番茄", "starCode": "XBGD1234", "createdAt": "2026-12-04T08:00:00+08:00"}
    ]
    alias_groups, _ = asyncio.run(community.get_shop_groups(keyword="西红柿"))
    assert site.calls[-1] == ("get_shop_items", "西红柿")
    assert [item["name"] for item in alias_groups[0]["items"]] == ["番茄"]

    # Fuzzy fallback matches 月光桌 when the server search returned it for a typo query.
    site.shop_items = [
        {"itemName": "月光桌", "starCode": "AB12CD34", "createdAt": "2026-12-04T08:00:00+08:00"}
    ]
    fuzzy_groups, empty = asyncio.run(community.get_shop_groups(keyword="月光捉"))
    assert empty == ""
    assert site.calls[-1] == ("get_shop_items", "月光捉")
    assert [group["label"] for group in fuzzy_groups] == ["星空码 AB12CD34"]
    assert [item["name"] for item in fuzzy_groups[0]["items"]] == ["月光桌"]

    # Local filtering that yields no hits must return empty, not the full server result set.
    site.shop_items = [
        {"itemName": "竹笋", "starCode": "XBGD1234", "createdAt": "2026-12-04T08:00:00+08:00"},
        {"itemName": "树胶", "starCode": "AB12CD34", "createdAt": "2026-12-04T08:00:00+08:00"},
    ]
    no_hits, empty = asyncio.run(community.get_shop_groups(keyword="不存在的商品"))
    assert no_hits == []
    assert empty == "格连商店暂无「不存在的商品」相关商品。"
    assert site.calls[-1] == ("get_shop_items", "不存在的商品")

    site.shop_items = []
    empty_groups, empty = asyncio.run(community.get_shop_groups())
    assert empty_groups == [] and empty == "格连商店暂无已发布商品。"
    empty_groups, empty = asyncio.run(community.get_shop_groups(keyword="番茄"))
    assert empty_groups == [] and empty == "格连商店暂无「番茄」相关商品。"

    # Invalid star codes are skipped in global dedup mode, but kept for a keyword search.
    site.shop_items = [
        {"itemName": "竹笋", "starCode": "bad!", "authorUid": "100001", "createdAt": "2026-12-04"},
        {"itemName": "树胶", "starCode": "AB12CD34", "createdAt": "2026-12-05"},
    ]
    dedup_groups, _ = asyncio.run(community.get_shop_groups())
    assert [group["label"] for group in dedup_groups] == ["星空码 AB12CD34"]
    keyword_groups, _ = asyncio.run(community.get_shop_groups(keyword="竹笋"))
    assert [group["label"] for group in keyword_groups] == ["UID 100001"]


def test_community_publish_shop_items_structured_results_moderation_and_cooldown(
    loader: PlanetDataLoader, store: JsonStore
) -> None:
    site = FakeSiteApi()
    community = _community(loader, store, site)
    bind = _bind()

    names = ["树胶", "草鱼", "和煦花果茶", "未知物品"]
    result = asyncio.run(
        community.publish_shop_items(bind, names, user_id="100001", group_id="800001")
    )
    assert result["ok"] is True
    assert result["blocked"] is False
    assert result["success_count"] == 4
    assert result["fail_count"] == 0
    assert result["ok_items"] == names
    assert result["fail_items"] == []
    assert result["title"] == "格连商店 · 发布结果（成功 4 件）"
    assert result["subtitle"] == "成功 4 件 · 失败 0 件"
    assert result["rows"] == [
        {"name": "树胶", "meta": "发布成功", "img_name": "树胶"},
        {"name": "草鱼", "meta": "发布成功", "img_name": "草鱼"},
        {"name": "和煦花果茶", "meta": "发布成功", "img_name": "和煦花果茶"},
        {"name": "未知物品", "meta": "发布成功", "img_name": ""},
    ]
    assert "格连商店发布完成：成功 4 件" in result["text"]
    assert "失败" not in result["text"]
    assert "使用星空码访问星球即可" in result["text"]
    assert "· 树胶" in result["text"]
    assert "（发布身份：云果 ｜ 星空码：AB12CD34）" in result["text"]
    assert "交易请在游戏内完成，谨防私下交易受骗" in result["text"]
    assert site.published == [
        ("1000001", "树胶"),
        ("1000001", "草鱼"),
        ("1000001", "和煦花果茶"),
        ("1000001", "未知物品"),
    ]
    audit = store.read_json("audit.log.json")
    assert audit[0]["action"] == "publish"
    assert audit[0]["domain"] == "shop"
    assert audit[0]["actorQq"] == "100001"
    assert audit[0]["groupId"] == "800001"
    assert audit[0]["detail"] == ",".join(names)

    # Cooldown returns a structured blocked result and does not call upstream or log again.
    blocked = asyncio.run(
        community.publish_shop_items(bind, ["树胶"], user_id="100001", group_id="800001")
    )
    assert blocked["ok"] is False
    assert blocked["blocked"] is True
    assert blocked["success_count"] == 0
    assert blocked["fail_count"] == 0
    assert blocked["rows"] == []
    assert blocked["title"] == "格连商店 · 发布结果（成功 0 件）"
    assert blocked["subtitle"] == ""
    assert blocked["text"].startswith("操作过于频繁，请 ")
    assert blocked["text"].endswith(" 秒后再试。")
    assert len(site.published) == 4
    assert len(store.read_json("audit.log.json")) == 1

    # Partial failures + moderation rejection are reported row-by-row with redacted reasons.
    site.publish_errors = {"失败物品": RuntimeError("审核拒绝 cookie_token=secret")}
    partial = asyncio.run(
        community.publish_shop_items(bind, ["树胶", "", "失败物品"], user_id="100002", group_id="800002")
    )
    assert partial["ok"] is True
    assert partial["blocked"] is False
    assert partial["success_count"] == 1
    assert partial["fail_count"] == 2
    assert partial["ok_items"] == ["树胶"]
    assert partial["fail_items"] == [
        "（内容不能为空）",
        "失败物品（审核拒绝 cookie_token=[REDACTED]）",
    ]
    assert partial["title"] == "格连商店 · 发布结果（成功 1 件 / 失败 2 件）"
    assert partial["subtitle"] == "成功 1 件 · 失败 2 件"
    assert partial["rows"] == [
        {"name": "树胶", "meta": "发布成功", "img_name": "树胶"},
        {"name": "", "meta": "发布失败：内容不能为空", "img_name": ""},
        {
            "name": "失败物品",
            "meta": "发布失败：审核拒绝 cookie_token=[REDACTED]",
            "img_name": "",
        },
    ]
    assert "格连商店发布完成：成功 1 件，失败 2 件" in partial["text"]
    assert "失败：\n· （内容不能为空）\n· 失败物品（审核拒绝 cookie_token=[REDACTED]）" in partial["text"]
    assert "secret" not in partial["text"]
    assert "secret" not in str(partial["rows"])
    audit2 = store.read_json("audit.log.json")
    assert audit2[0]["actorQq"] == "100002"
    assert audit2[0]["detail"] == "树胶"
    assert all("secret" not in str(entry) for entry in audit2)

    # All-failed publish does not touch cooldown, so a retry succeeds immediately.
    site.publish_errors = {"坏物品": RuntimeError("上游失败")}
    all_failed = asyncio.run(
        community.publish_shop_items(bind, ["坏物品"], user_id="100003", group_id="800003")
    )
    assert all_failed["ok"] is True
    assert all_failed["success_count"] == 0
    assert all_failed["fail_count"] == 1
    assert all_failed["title"] == "格连商店 · 发布结果（成功 0 件 / 失败 1 件）"
    assert all_failed["subtitle"] == "成功 0 件 · 失败 1 件"
    assert all_failed["rows"] == [
        {"name": "坏物品", "meta": "发布失败：上游失败", "img_name": ""}
    ]
    site.publish_errors = {}
    retry = asyncio.run(
        community.publish_shop_items(bind, ["树胶"], user_id="100003", group_id="800003")
    )
    assert retry["ok"] is True and retry["success_count"] == 1


def test_community_list_trades_keyword_search_fallback_and_local_filtering(
    loader: PlanetDataLoader, store: JsonStore
) -> None:
    site = FakeSiteApi()
    site.consignment = [
        {
            "itemName": "竹笋",
            "count": 2,
            "price": "30",
            "starCode": "XBGD1234",
            "authorName": "云果",
        },
        {
            "itemName": "树胶",
            "count": 1,
            "starCode": "AB12CD34",
            "authorName": "缇卡",
        },
    ]
    community = _community(loader, store, site)

    rows, empty = asyncio.run(community.list_trades("寄售", keyword=" 竹笋 "))
    assert empty == ""
    assert site.calls[-1] == ("get_consignment", "竹笋")
    assert rows == [
        {
            "name": "竹笋 ×2",
            "meta": "星空码 XBGD1234 · 云果 · 参考价 30",
            "img_name": "竹笋",
        }
    ]

    # A local filter with no hits must return empty even though the site returned full results.
    no_hits, empty = asyncio.run(community.list_trades("寄售", keyword="不存在"))
    assert no_hits == []
    assert empty == "寄售「不存在」暂无数据。"
    assert site.calls[-1] == ("get_consignment", "不存在")

    # Alias and fuzzy matching apply after the server-side search returns candidates.
    site.consignment = [
        {"itemName": "番茄", "count": 1, "starCode": "XBGD1234", "authorName": "云果"}
    ]
    alias_rows, empty = asyncio.run(community.list_trades("寄售", keyword="西红柿"))
    assert empty == ""
    assert site.calls[-1] == ("get_consignment", "西红柿")
    assert [row["name"] for row in alias_rows] == ["番茄 ×1"]

    site.wanted = [
        {"itemName": "月光桌", "count": 1, "starCode": "AB12CD34", "authorName": "缇卡"}
    ]
    fuzzy_rows, empty = asyncio.run(community.list_trades("求购", keyword="月光捉"))
    assert empty == ""
    assert site.calls[-1] == ("get_wanted", "月光捉")
    assert [row["name"] for row in fuzzy_rows] == ["月光桌 ×1"]

    site.wanted = [
        {"itemName": "树胶", "count": 5, "starCode": "AB12CD34", "authorName": "缇卡"}
    ]
    wanted_rows, empty = asyncio.run(community.list_trades("求购", keyword="树胶"))
    assert empty == ""
    assert site.calls[-1] == ("get_wanted", "树胶")
    assert wanted_rows == [
        {
            "name": "树胶 ×5",
            "meta": "星空码 AB12CD34 · 缇卡",
            "img_name": "树胶",
        }
    ]

    # Site failure + source_manager fallback: adapter supporting `search` receives the keyword.
    site.raise_get_consignment = True
    search_adapter = SearchTradeAdapter(
        [
            TradeItem(
                id="c1",
                type="consignment",
                item_name="竹笋",
                quantity=2,
                price_ref="30",
                star_code="XBGD1234",
                author_name="云果",
            ),
            TradeItem(
                id="c2",
                type="consignment",
                item_name="树胶",
                quantity=5,
                star_code="AB12CD34",
                author_name="缇卡",
            ),
        ]
    )
    source_manager = FakeSourceManager([search_adapter])
    fallback_community = _community(loader, store, site, source_manager)
    fallback_rows, empty = asyncio.run(
        fallback_community.list_trades("寄售", keyword="竹笋")
    )
    assert empty == ""
    assert site.calls[-1] == ("get_consignment", "竹笋")
    assert source_manager.domains == ["trade"]
    assert search_adapter.calls == [("consignment", "竹笋")]
    assert fallback_rows == [
        {
            "name": "竹笋 ×2",
            "meta": "星空码 XBGD1234 · 云果 · 参考价 30",
            "img_name": "竹笋",
        }
    ]

    # Legacy adapters without a `search` parameter are still called and filtered locally.
    legacy_adapter = LegacyTradeAdapter(
        [
            TradeItem(
                id="l1",
                type="consignment",
                item_name="树胶",
                quantity=5,
                star_code="AB12CD34",
                author_name="缇卡",
            )
        ]
    )
    legacy_manager = FakeSourceManager([legacy_adapter])
    legacy_community = _community(loader, store, site, legacy_manager)
    legacy_rows, empty = asyncio.run(
        legacy_community.list_trades("寄售", keyword="树胶")
    )
    assert empty == ""
    assert legacy_adapter.calls == [("consignment",)]
    assert legacy_rows == [
        {
            "name": "树胶 ×5",
            "meta": "星空码 AB12CD34 · 缇卡",
            "img_name": "树胶",
        }
    ]

    # Site failure with no fallback data reports the upstream outage.
    site.raise_get_consignment = True
    outage_community = _community(
        loader, store, site, FakeSourceManager([SearchTradeAdapter([])])
    )
    outage_rows, empty = asyncio.run(
        outage_community.list_trades("寄售", keyword="树胶")
    )
    assert outage_rows == []
    assert empty == "当前寄售上游接口暂不可用，请稍后再试。"

    site.raise_get_wanted = True
    wanted_outage_rows, empty = asyncio.run(
        outage_community.list_trades("求购")
    )
    assert wanted_outage_rows == []
    assert empty == "当前求购上游接口暂不可用，请稍后再试。"
