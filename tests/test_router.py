"""Router, renderer fallback, LLM tool gating, and main entrypoint tests."""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest

from planet.config import PluginConfig
from planet.data.loader import PlanetDataLoader
from planet.handlers.router import PlanetRouter
from planet.http_client import AsyncHttpClient, HttpResponse
from planet.render.local_browser import PlaywrightUnavailableError
from planet.render.renderer import PlanetRenderer
from planet.services.account import AccountService
from planet.services.catalog import CatalogService
from planet.services.community import CommunityService
from planet.services.mys_account import MysAccountService
from planet.services.reminder import ReminderService
from planet.sources.manager import DataSourceManager
from planet.sources.site_api import SiteApiClient
from planet.storage import JsonStore
from tests.astrbot_env import AstrBotEnv
from tests.support import (
    FakeHttpTransport,
    fail_response,
    json_response,
    make_ctx,
    make_http_client,
)


def make_site_responder() -> tuple[Any, dict[str, Any]]:
    """Create a deterministic offline responder covering Xingguang Station, Holyfox, and Miyoushe BBS."""
    state: dict[str, Any] = {
        "fail": False,
        "fail_bbs": False,
        "fail_ai_qa": False,
        "fail_shop_items": set(),
        "published_shop": [],
        "published_veg": [],
        "published_trade": [],
        "published_team": [],
        "published_invites": [],
        "joined": [],
        "ranking_uploads": 0,
        "ranking_tickets": [],
        "ai_qa_calls": 0,
        "requests": [],
    }
    shop_items = [
        {
            "id": "s1",
            "item_name": "竹笋",
            "star_code": "XBGD1234",
            "author_name": "云果",
            "author_uid": "100001",
            "created_at": "2026-12-04T08:00:00+08:00",
        },
        {
            "id": "s2",
            "item_name": "月光桌",
            "star_code": "XBGD1234",
            "author_name": "云果",
            "author_uid": "100001",
            "created_at": "2026-12-04T08:01:00+08:00",
        },
        {
            "id": "s3",
            "item_name": "树胶",
            "star_code": "AB12CD34",
            "author_name": "缇卡",
            "author_uid": "100002",
            "created_at": "2026-12-04T08:02:00+08:00",
        },
        {
            "id": "s4",
            "item_name": "竹笋",
            "star_code": "XBGD1234",
            "author_name": "云果",
            "author_uid": "100001",
            "created_at": "2026-12-04T08:03:00+08:00",
        },
    ]

    def responder(req: Any) -> HttpResponse:
        state["requests"].append(req)
        url = req.url
        method = req.method
        if "example.com/fish.png" in url:
            return HttpResponse(
                ok=True,
                status=200,
                data=b"\x89PNG\r\n\x1a\n",
                headers={"content-type": "image/png"},
            )
        if state["fail"]:
            return fail_response("site api down")
        if "holyfox.net/api/codes" in url:
            return json_response(
                {
                    "codes": [
                        {
                            "code": "XBGD1204",
                            "reward": "奇物海哨*10",
                            "expires_at": "2027-01-03 10:00",
                        },
                        {
                            "code": "HANVT5WDAL86",
                            "reward": "",
                            "all_rewards": "碎钱*300 足迹*200",
                            "expires_at": "",
                        },
                        {
                            "code": "EXPIRED_HOLYFOX",
                            "reward": "旧奖励",
                            "expires_at": "2020-01-01 00:00",
                        },
                    ]
                }
            )
        if "bbs-api.miyoushe.com" in url:
            if state["fail_bbs"]:
                return fail_response("bbs down")
            if "apihub/api/home/new" in url:
                return json_response(
                    {
                        "retcode": 0,
                        "message": "OK",
                        "data": {
                            "official": {
                                "data": [
                                    {
                                        "post_id": "79872954",
                                        "title": "星布谷地官方公告测试",
                                        "date": "1796086819",
                                        "label": "公告",
                                        "is_top": True,
                                        "image_url": "https://upload-bbs.miyoushe.com/top.png",
                                    }
                                ]
                            }
                        },
                    }
                )
            if "forum_id=950" in url:
                return json_response(
                    {
                        "retcode": 0,
                        "message": "OK",
                        "data": {
                            "list": [
                                {
                                    "post": {
                                        "post_id": "79881916",
                                        "f_forum_id": 950,
                                        "subject": "星空街市互助热帖",
                                        "content": "欢迎来互助",
                                        "created_at": 1796102589,
                                    },
                                    "user": {"nickname": "旅人A", "certification": {"type": 0}},
                                    "stat": {"view_num": 1200, "like_num": 45, "reply_num": 18},
                                }
                            ]
                        },
                    }
                )
            return json_response(
                {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "list": [
                            {
                                "post": {
                                    "post_id": "79872954",
                                    "f_forum_id": 949,
                                    "subject": "星布谷地官方公告测试",
                                    "content": "<p>公测FAQ内容摘要</p>",
                                    "created_at": 1796086819,
                                    "cover": "https://upload-bbs.miyoushe.com/cover.png",
                                },
                                "user": {"nickname": "星布谷地", "certification": {"type": 1}},
                                "stat": {"view_num": 99999, "like_num": 2000, "reply_num": 300},
                            }
                        ]
                    },
                }
            )

        path = url.split("?", 1)[0]
        if path.endswith("/tickets"):
            if method == "POST":
                body = json.loads(req.body) if isinstance(req.body, str) else req.body
                state["published_veg"].append(body)
                return json_response({"success": True, "data": {"id": "veg-created"}})
            return json_response(
                {
                    "success": True,
                    "data": {
                        "tickets": [
                            {
                                "cropName": "番茄",
                                "price": 120,
                                "starCode": "XBGD1234",
                                "authorName": "云果",
                            },
                            {
                                "cropName": "小麦",
                                "price": 90,
                                "starCode": "AB12CD34",
                                "authorName": "缇卡",
                            },
                        ]
                    },
                }
            )
        if path.endswith("/admin/vegetable-preset/public"):
            return json_response({"success": True, "data": ["番茄", "土豆", "胡萝卜"]})
        if path.endswith("/shop/shop/items"):
            if method == "POST":
                body = json.loads(req.body) if isinstance(req.body, str) else req.body
                state["published_shop"].append(body)
                name = body.get("itemName") if isinstance(body, dict) else ""
                if name in state["fail_shop_items"]:
                    return HttpResponse(
                        ok=False,
                        status=400,
                        data={"success": False, "message": "商品审核失败"},
                    )
                return json_response({"success": True, "data": {"id": "shop-created"}})
            if "habitat=1" in url:
                return json_response(
                    {
                        "success": True,
                        "data": {
                            "items": [{"item_name": "小栖地木桌", "star_code": "HAB12345"}],
                            "pagination": {"totalPages": 1},
                        },
                    }
                )
            return json_response({"success": True, "data": {"items": shop_items}})
        if path.endswith("/shop/consignment/items"):
            if method == "POST":
                body = json.loads(req.body) if isinstance(req.body, str) else req.body
                state["published_trade"].append(body)
                return json_response({"success": True, "data": {"id": "trade-created"}})
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "c1",
                                "item_name": "笋",
                                "price": 50,
                                "item_count": 10,
                                "author_name": "云果",
                                "star_code": "XBGD1234",
                                "created_at": "2026-12-04",
                            }
                        ]
                    },
                }
            )
        if path.endswith("/shop/wanted/items"):
            if method == "POST":
                body = json.loads(req.body) if isinstance(req.body, str) else req.body
                state["published_trade"].append(body)
                return json_response({"success": True, "data": {"id": "trade-created"}})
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
                            }
                        ]
                    },
                }
            )
        if path.endswith("/featured-flowers"):
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "f1",
                                "flower": "向日葵",
                                "star_code": "XBGD1234",
                                "author_uid": "100001",
                            }
                        ]
                    },
                }
            )
        if path.endswith("/team-up"):
            if method == "POST":
                body = json.loads(req.body) if isinstance(req.body, str) else req.body
                state["published_team"].append(body)
                return json_response({"success": True, "data": {"id": "team-created-1"}})
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "t1",
                                "title": "晚八点钓鱼",
                                "game": "啊咪啦牌",
                                "authorName": "云果",
                                "authorUid": "100001",
                                "starCode": "XBGD1234",
                                "maxPlayers": 4,
                                "memberCount": 1,
                                "members": [{"displayName": "云果"}],
                                "startAt": "2026-12-04T12:00:00+00:00",
                            }
                        ]
                    },
                }
            )
        if "/team-up/" in path and path.endswith("/join"):
            body = json.loads(req.body) if isinstance(req.body, str) else req.body
            state["joined"].append(body)
            return json_response({"success": True, "data": {"ok": True}})
        if path.endswith("/invites"):
            if method == "POST":
                body = json.loads(req.body) if isinstance(req.body, str) else req.body
                state["published_invites"].append(body)
                return json_response({"success": True, "data": {"id": "invite-created"}})
            return json_response(
                {
                    "success": True,
                    "data": {
                        "activities": [{"key": "star_gift", "label": "星礼互助"}],
                        "items": [
                            {
                                "id": "i1",
                                "activity": "star_gift",
                                "code": "AB12CD34",
                                "pinned": True,
                                "url": "https://planet.mihoyo.com/?shareCode=AB12CD34",
                            },
                            {
                                "id": "i2",
                                "activity": "star_gift",
                                "code": "CD12EF34",
                                "pinned": False,
                            },
                        ],
                    },
                }
            )
        if path.endswith("/activities"):
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "a1",
                                "title": "公测前瞻活动",
                                "organizer": "星光小站",
                                "start_time": "2026-12-04 10:00",
                                "end_time": "2026-12-10 23:59",
                                "start_at": "2026-12-04T02:00:00Z",
                                "end_at": "2099-01-01T00:00:00Z",
                                "link": "https://example.com/a1",
                                "detail": "活动详情内容",
                                "reward": "碎钱*300",
                                "image_url": "https://example.com/poster.png",
                            },
                            {
                                "id": "a2",
                                "title": "星礼互助活动",
                                "start_time": "2026-12-06 10:00",
                                "end_time": "2026-12-12 23:59",
                                "end_at": "2099-01-02T00:00:00Z",
                                "link": "https://example.com/a2",
                                "detail": "第二个活动",
                                "reward": "碎钱*100",
                            },
                        ]
                    },
                }
            )
        if path.endswith("/planet-share"):
            return json_response(
                {
                    "success": True,
                    "data": {
                        "items": [
                            {
                                "id": "p1",
                                "title": "迷宫花园 76723",
                                "uploaderName": "云果",
                                "description": "花园迷宫与露营区一体化设计",
                                "originalUrl": "https://example.com/p1.png",
                            }
                        ]
                    },
                }
            )
        if path.endswith("/ai-qa/chat"):
            if state["fail_ai_qa"]:
                return fail_response("ai down")
            state["ai_qa_calls"] += 1
            return json_response(
                {"success": True, "data": {"answer": "树胶属于基础建造材料，前期不建议出售。"}}
            )
        if path.endswith("/rankings/top"):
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
                            },
                            {
                                "category": "海岸生物",
                                "size": {
                                    "items": [
                                        {
                                            "id": "r2",
                                            "creature_name": "眼斑龙虾",
                                            "size": 48.5,
                                            "player_name": "缇卡",
                                            "capture_count": 2,
                                        }
                                    ]
                                },
                            },
                        ]
                    },
                }
            )
        if path.endswith("/rankings/upload-image"):
            state["ranking_uploads"] += 1
            return json_response({"success": True, "data": {"url": "https://img.test/ranking.jpg"}})
        return fail_response(f"unhandled fake url: {method} {url}")

    return responder, state


@dataclass
class RouterHarness:
    router: PlanetRouter
    config: PluginConfig
    loader: PlanetDataLoader
    store: JsonStore
    http: AsyncHttpClient
    transport: FakeHttpTransport
    source_manager: DataSourceManager
    site_api: SiteApiClient
    accounts: AccountService
    catalog: CatalogService
    community: CommunityService
    reminder: ReminderService
    state: dict[str, Any]

    def route(self, text: str, **ctx_overrides: Any) -> Any:
        ctx = make_ctx(raw_message=text, original_message=text, **ctx_overrides)
        return asyncio.run(self.router.route(ctx))

    def route_with_ctx(self, text: str, **ctx_overrides: Any) -> Any:
        ctx = make_ctx(raw_message=text, original_message=text, **ctx_overrides)
        return asyncio.run(self.router.route(ctx))


def build_harness(
    tmp_path: Path,
    loader: PlanetDataLoader,
    config: PluginConfig | None = None,
    *,
    responder: Any | None = None,
    state: dict[str, Any] | None = None,
) -> RouterHarness:
    cfg = config or PluginConfig()
    if responder is None:
        responder, default_state = make_site_responder()
        state = default_state
    http, transport = make_http_client(responder)
    store = JsonStore(tmp_path / "planet-data")
    source_manager = DataSourceManager(cfg, loader, store, http)
    site_api = SiteApiClient(http, base_url="https://xbgd.test/api", timeout_ms=3000)
    accounts = AccountService(store)
    catalog = CatalogService(loader, source_manager)
    community = CommunityService(cfg, loader, store, source_manager, site_api, catalog)
    mys_account = MysAccountService(
        accounts,
        catalog,
        source_manager,
        http,
        device_cfg=loader.get_device_config(),
        batch_delay_sec=0,
    )
    reminder = ReminderService(cfg, store, community, sender=None)
    router = PlanetRouter(
        cfg, loader, accounts, catalog, community, mys_account, reminder
    )
    assert state is not None
    return RouterHarness(
        router=router,
        config=cfg,
        loader=loader,
        store=store,
        http=http,
        transport=transport,
        source_manager=source_manager,
        site_api=site_api,
        accounts=accounts,
        catalog=catalog,
        community=community,
        reminder=reminder,
        state=state,
    )


@pytest.fixture(scope="session")
def astrbot_env(tmp_path_factory: Any) -> Any:
    env = AstrBotEnv(tmp_path_factory.mktemp("astrbot_env"))
    env.install()
    yield env
    env.restore()


def _bind_account(harness: RouterHarness, user_id: str = "100001", name: str = "云果", uid: str = "1000001") -> None:
    result = harness.route(
        f"p绑定 {name} {uid} AB12CD34",
        user_id=user_id,
    )
    assert result is not None and result.messages[0].template == "card.html"


# ---------- Help and static knowledge-base routing ----------


def test_help_default_modules_and_focus(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    result = harness.route("p帮助")
    assert result is not None and result.handled
    message = result.messages[0]
    assert message.template == "help.html"
    payload = message.template_data
    assert payload["enTitle"] == "PLANET HELPER"
    assert payload["title"] == "星布谷地 · 功能菜单"
    assert payload["prefix_list"] == ["p", "pp", "planet", "#星布谷地", "#星布", "#杏鲍菇"]
    assert "4 个模块 · 20 项功能" in payload["subtitle"]
    assert "v0.1.4" in payload["subtitle"]
    assert payload["hero_img_name"] == "bg.jpg"
    assert payload["is_single_module"] is False
    assert payload["left_modules"] and payload["right_modules"]
    assert [module["id"] for module in payload["helpData"]] == ["codex", "trade", "community", "reminder"]
    titles = [module["title"] for module in payload["helpData"]]
    assert {"星谷图鉴", "星谷交易", "星谷社区", "全局提醒"} == set(titles)
    assert "个人账号" not in titles and "米游社查询" not in titles
    assert "▸ 📘 星谷图鉴" in message.text
    assert "▸ 💰 星谷交易" in message.text
    assert "▸ 🌌 星谷社区" in message.text
    assert "▸ 🔔 全局提醒" in message.text
    assert "注：非官方玩家自制插件，仅供学习使用" in message.text
    assert "p绑定" not in message.text
    assert "图片渲染不可用，已回退文字" in message.text

    alias = harness.route("p菜单")
    assert alias is not None and alias.messages[0].template == "help.html"
    assert alias.messages[0].template_data["title"] == "星布谷地 · 功能菜单"
    alias_focus = harness.route("p菜单 图鉴")
    assert alias_focus is not None
    assert alias_focus.messages[0].template_data["title"] == "星谷图鉴 · 模块帮助"

    focus = harness.route("p帮助 图鉴")
    assert focus is not None and focus.messages[0].template == "help.html"
    focused_payload = focus.messages[0].template_data
    assert focused_payload["title"] == "星谷图鉴 · 模块帮助"
    assert focused_payload["is_single_module"] is True
    assert [module["id"] for module in focused_payload["helpData"]] == ["codex"]
    assert "p图鉴 <名称>" in focus.messages[0].text
    assert "p菜谱 <菜名>" in focus.messages[0].text

    trade_focus = harness.route("p帮助 交易")
    assert trade_focus is not None
    assert [m["id"] for m in trade_focus.messages[0].template_data["helpData"]] == ["trade"]
    assert "p菜价" in trade_focus.messages[0].text

    missing = harness.route("p帮助 不存在的模块")
    assert missing is not None and missing.messages[0].template is None
    assert "未找到模块「不存在的模块」" in missing.messages[0].text
    assert "星谷图鉴、星谷交易、星谷社区、全局提醒" in missing.messages[0].text


def test_help_pillow_fallback_when_html_renderers_fail(tmp_path: Path, loader: PlanetDataLoader) -> None:
    from PIL import Image

    harness = build_harness(tmp_path, loader)
    result = harness.route("p帮助")
    assert result is not None
    data = result.messages[0].template_data
    cache_dir = tmp_path / "help-cache"

    async def scenario() -> None:
        async def failing_render(tmpl: str, body: dict[str, Any], options: dict[str, Any] | None) -> str:
            raise RuntimeError("t2i unavailable")

        for backend in ("local_playwright", "auto", "astrbot"):
            renderer = PlanetRenderer(
                _renderer_config(render_backend=backend),
                loader,
                cache_dir=cache_dir,
                local_browser=_BrokenLocalBrowser(),
            )
            path = await renderer.render_to_image("help.html", data, failing_render)
            assert path, backend
            with Image.open(path) as image:
                assert image.format == "PNG"
                assert image.width >= 900
                assert image.height >= 600
            assert await renderer.render_to_image("help.html", data, failing_render) == path

        disabled = PlanetRenderer(
            _renderer_config(render_backend="local_playwright", render_enabled=False),
            loader,
            cache_dir=cache_dir,
            local_browser=_BrokenLocalBrowser(),
        )
        assert await disabled.render_to_image("help.html", data, failing_render) is None

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "text",
    ["p帮助", "P 帮助", "pp帮助", "planet帮助", "#星布谷地帮助", "#星布帮助", "#杏鲍菇帮助", "p help"],
)
def test_command_prefix_variants_reach_help(tmp_path: Path, loader: PlanetDataLoader, text: str) -> None:
    harness = build_harness(tmp_path, loader)
    result = harness.route(text)
    assert result is not None
    assert result.messages[0].template == "help.html"


@pytest.mark.parametrize(
    "text",
    ["python", "please", "planetarium", "p123", "p", "planet", "punknown", "普通聊天"],
)
def test_normal_words_are_not_intercepted(tmp_path: Path, loader: PlanetDataLoader, text: str) -> None:
    harness = build_harness(tmp_path, loader)
    assert harness.route(text) is None


def test_codex_detail_lookup_and_lists(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    for command, expected_title in (
        ("p图鉴 草鱼", "草鱼"),
        ("p图鉴 和煦花果茶", "和煦花果茶"),
        ("p图鉴 白冰凌花", "白冰凌花"),
        ("p图鉴 瘦小土豆", "瘦小土豆"),
        ("p图鉴 菱纹双纽毛衣", "菱纹双纽毛衣"),
        ("p物品 树胶", "树胶"),
        ("p生物 草鱼", "草鱼"),
        ("p服装 菱纹双纽毛衣", "菱纹双纽毛衣"),
    ):
        result = harness.route(command)
        assert result is not None, command
        message = result.messages[0]
        assert message.template == "detail.html", command
        assert message.template_data["title"] == expected_title, command
        assert f"【{expected_title}】" in message.text
    fish = harness.route("p图鉴 草鱼")
    rows = {row["label"]: row["value"] for row in fish.messages[0].template_data["rows"]}
    assert {"分类", "子类", "品质", "出没地"} <= set(rows)
    assert rows["分类"] == "生物"
    assert rows["子类"] == "水生生物"
    assert rows["出没地"] == "河流"

    usage = harness.route("p图鉴")
    assert usage is not None and usage.messages[0].template is None
    assert "用法：p图鉴 <名称>" in usage.messages[0].text
    assert "p海洋生物列表" in usage.messages[0].text
    miss = harness.route("p图鉴 不存在的暗黑料理")
    assert miss is not None
    assert "图鉴未找到「不存在的暗黑料理」" in miss.messages[0].text

    for command, template, expected_title in (
        ("p海洋生物列表", "datalist.html", "海洋生物图鉴"),
        ("p海岸生物列表", "datalist.html", "海岸生物图鉴"),
        ("p陆地生物列表", "datalist.html", "陆地生物图鉴"),
        ("p家具列表", "datalist.html", "家具列表"),
        ("p服饰列表", "datalist.html", "服饰列表"),
        ("p友邻列表", "datalist.html", "友邻列表"),
        ("p菜谱列表", "datalist.html", "菜谱列表"),
        ("p花卉列表", "flowerchart.html", "花卉杂交全流程"),
    ):
        result = harness.route(command)
        assert result is not None, command
        message = result.messages[0]
        assert message.template == template, command
        assert message.template_data["title"] == expected_title, command
        assert expected_title in message.text, command

    recipes_page1 = harness.route("p菜谱列表")
    assert "第 1/2 页 · 共 162 项" in recipes_page1.messages[0].template_data["subtitle"]
    assert "翻页：p菜谱列表 <页码>" in recipes_page1.messages[0].text
    recipes_page2 = harness.route("p菜谱列表 2")
    assert "第 2/2 页 · 共 162 项" in recipes_page2.messages[0].template_data["subtitle"]
    assert recipes_page1.messages[0].template_data["groups"][0]["items"] != (
        recipes_page2.messages[0].template_data["groups"][0]["items"]
    )
    flowers = harness.route("p花卉列表")
    assert len(flowers.messages[0].template_data["charts"]) > 0


def test_recipe_detail_ingredient_reverse_lookup_and_misses(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    detail = harness.route("p菜谱 和煦花果茶")
    assert detail is not None
    message = detail.messages[0]
    assert message.template == "detail.html"
    assert message.template_data["title"] == "和煦花果茶"
    rows = {row["label"]: row["value"] for row in message.template_data["rows"]}
    assert rows["分类"] == "简单菜"
    assert rows["烹饪"] == "煮锅"
    assert rows["体力"] == "30"
    groups = message.template_data["groups"]
    assert groups[0]["label"] == "所需食材"
    assert [item["name"] for item in groups[0]["items"]] == ["水果类/鲜花", "鲜花"]
    assert "食材：水果类/鲜花 + 鲜花" in message.text

    reverse = harness.route("p菜谱 笋")
    assert reverse is not None
    message = reverse.messages[0]
    assert message.template == "datalist.html"
    assert message.template_data["title"] == "含「笋」的菜谱（含通用分类）"
    assert message.template_data["subtitle"] == "共 44 道"
    assert "【含「笋」的菜谱（共 44 道）】" in message.text
    assert "配方：" in message.text
    assert "炒鲜蔬" in message.text
    first_item = message.template_data["groups"][0]["items"][0]
    assert first_item["lines"][0].startswith("配方：")

    fish_reverse = harness.route("p菜谱 草鱼")
    assert fish_reverse is not None
    assert fish_reverse.messages[0].template == "datalist.html"
    assert fish_reverse.messages[0].template_data["subtitle"] == "共 28 道"
    assert "配方：" in fish_reverse.messages[0].text

    duplicate_name = harness.route("p菜谱 谷物粥")
    assert duplicate_name is not None
    assert duplicate_name.messages[0].template == "datalist.html"
    assert "共 2 道" in duplicate_name.messages[0].template_data["subtitle"]
    assert duplicate_name.messages[0].text.count("谷物粥") >= 2

    miss = harness.route("p菜谱 不存在的暗黑料理")
    assert miss is not None and miss.messages[0].template is None
    assert "菜谱未找到「不存在的暗黑料理」" in miss.messages[0].text
    usage = harness.route("p菜谱")
    assert usage is not None
    assert "共收录 162 道菜谱。用法：" in usage.messages[0].text
    assert "p菜谱 <食材名> 反查" in usage.messages[0].text


def test_flowers_neighbors_starsea_and_guides(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    flower = harness.route("p花 白冰凌花")
    assert flower is not None
    message = flower.messages[0]
    assert message.template == "flowerchart.html"
    assert message.template_data["title"] == "花卉 · 白冰凌花"
    assert message.template_data["hero"]["name"] == "白冰凌花"
    assert message.template_data["charts"]
    assert "【花卉 · 白冰凌花】" in message.text
    assert "花种：冰凌花" in message.text
    assert "品质：白色" in message.text
    flower_usage = harness.route("p花卉")
    assert flower_usage is not None
    assert "共收录 87 种花卉。用法：p花 <花卉名>" in flower_usage.messages[0].text
    assert "示例：p花 白冰凌花" in flower_usage.messages[0].text
    flower_miss = harness.route("p花 不存在")
    assert flower_miss is not None
    assert "未找到花卉「不存在」" in flower_miss.messages[0].text

    neighbor = harness.route("p友邻 云果")
    assert neighbor is not None
    message = neighbor.messages[0]
    assert message.template == "detail.html"
    assert message.template_data["title"] == "云果"
    rows = {row["label"]: row["value"] for row in message.template_data["rows"]}
    assert rows["出身"] == "禾夏"
    assert rows["职业"] == "种植家"
    assert "生日" in rows and "9月19日" in rows["生日"]
    assert "送礼攻略：" in message.text
    assert "功能：" in message.text
    assert "喜爱：" in message.text
    alias = harness.route("p好感 云果")
    assert alias is not None and alias.messages[0].template_data["title"] == "云果"
    neighbor_usage = harness.route("p友邻")
    assert neighbor_usage is not None and "共收录 12 位友邻。用法：" in neighbor_usage.messages[0].text
    neighbor_miss = harness.route("p友邻 不存在")
    assert neighbor_miss is not None and "未找到友邻「不存在」" in neighbor_miss.messages[0].text

    islands = harness.route("p星屿列表")
    assert islands is not None
    assert len(islands.messages) == 3
    for message in islands.messages:
        assert message.template == "starseamap.html"
        assert message.template_data["title"] == "星海地图"
        assert len(message.template_data["region"]["islands"]) == 12
        assert "【星海地图 · " in message.text
    island = harness.route("p星屿 夜栀之屿")
    assert island is not None
    message = island.messages[0]
    assert message.template == "starseamap.html"
    assert message.template_data["title"] == "星屿 · 夜栀之屿"
    assert message.template_data["single"]["island"]["name"] == "夜栀之屿"
    assert "特产：冰凌花" in message.text
    assert "可能出现友邻：" in message.text
    specialty = harness.route("p星屿特产 龙血木")
    assert specialty is not None and specialty.messages[0].template is None
    assert "【星屿特产反查：龙血木】" in specialty.messages[0].text
    assert "望洋之屿" in specialty.messages[0].text
    island_usage = harness.route("p星屿")
    assert island_usage is not None
    assert "共收录 3 个星区、36 座星屿。用法：p星屿 <岛屿名>" in island_usage.messages[0].text
    island_miss = harness.route("p星屿 不存在")
    assert island_miss is not None and "未找到岛屿「不存在」" in island_miss.messages[0].text
    specialty_usage = harness.route("p星屿特产")
    assert specialty_usage is not None
    assert "用法：p星屿特产 <特产/材料名>" in specialty_usage.messages[0].text

    for command in ("p攻略", "p开荒"):
        overview = harness.route(command)
        assert overview is not None, command
        message = overview.messages[0]
        assert message.template == "card.html"
        assert message.template_data["title"] == "星布谷地开荒攻略"
        assert len(message.template_data["sections"]) == 7
        assert "【星布谷地开荒攻略总览（前 7 天）】" in message.text
        assert "▸ 第1天：" in message.text
        assert "p开荒 第1天" in message.text
    day1 = harness.route("p开荒 第1天")
    assert day1 is not None
    message = day1.messages[0]
    assert message.template == "card.html"
    assert message.template_data["title"] == "公测第 1 天开荒清单"
    assert [section["title"] for section in message.template_data["sections"]] == ["重点任务", "避坑指南"]
    assert "【公测第 1 天开荒清单】" in message.text
    assert "避坑提示：" in message.text
    keyword = harness.route("p攻略 露卡树")
    assert keyword is not None
    assert keyword.messages[0].template_data["title"] == "公测第 2 天开荒清单"
    guide_miss = harness.route("p攻略 不存在")
    assert guide_miss is not None
    assert "未找到与「不存在」相关的攻略条目" in guide_miss.messages[0].text


# ---------- Community routing with deterministic fake HTTP ----------


def test_veg_price_listing_filter_image_and_publish(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    result = harness.route("p菜价")
    assert result is not None and result.messages[0].template is None
    text = result.messages[0].text
    assert "【今日菜价】" in text
    assert "▸ 番茄菜价排行（前5）：" in text
    assert "1. XBGD1234  120碎钱" in text
    assert "▸ 小麦菜价排行（前5）：" in text
    assert "1. AB12CD34  90碎钱" in text
    assert "发布格式" not in text

    filtered = harness.route("p菜价 番茄")
    assert filtered is not None
    filtered_text = filtered.messages[0].text
    assert "【菜价 · 番茄】" in filtered_text
    assert "番茄菜价排行" in filtered_text
    assert "小麦菜价排行" not in filtered_text

    image = harness.route("p菜价 图片")
    assert image is not None
    message = image.messages[0]
    assert message.template == "datalist.html"
    assert message.template_data["title"] == "今日菜价"
    assert message.template_data["cols"] == 3
    assert "轮次" in message.template_data["subtitle"]
    assert "星光小站" in message.template_data["subtitle"]
    assert "· 番茄 · 120（星空码 XBGD1234 · 云果）" in message.text
    image_page2 = harness.route("p菜价 图片 2")
    assert image_page2 is not None and image_page2.messages[0].template == "datalist.html"

    no_data = harness.route("p菜价 不存在")
    assert no_data is not None
    assert "本轮暂无「不存在」的菜价数据。" in no_data.messages[0].text
    assert harness.route("p菜价 发布 120 150 180") is None

    binding_config = PluginConfig.from_mapping({"enable_account_binding": True})
    bound = build_harness(tmp_path / "binding", loader, binding_config)
    unbound = bound.route("p菜价 发布 120 150 180", user_id="100001")
    assert unbound is not None
    assert "发布/提交类功能需先绑定账号" in unbound.messages[0].text
    assert bound.state["published_veg"] == []
    _bind_account(bound)
    published = bound.route("p菜价 发布 120 150 180", user_id="100001")
    assert published is not None
    published_text = published.messages[0].text
    assert "已发布今日菜价到星光小站：" in published_text
    assert "菜价1（番茄）= 120" in published_text
    assert "菜价2（土豆）= 150" in published_text
    assert "菜价3（胡萝卜）= 180" in published_text
    assert "发布身份：云果 ｜ 星空码：AB12CD34" in published_text
    assert len(bound.state["published_veg"]) == 3
    first_body = bound.state["published_veg"][0]
    assert first_body["type"] == "vegetable_price"
    assert first_body["authorUid"] == "1000001"
    assert first_body["starCode"] == "AB12CD34"
    assert first_body["authorName"] == "云果"
    assert first_body["additionalData"] == {"cropName": "番茄", "price": 120}

    bound.community.cooldowns.clear()
    invalid = bound.route("p菜价 发布 abc 1 2", user_id="100001")
    assert invalid is not None
    assert "无效菜价数值「abc」" in invalid.messages[0].text
    assert len(bound.state["published_veg"]) == 3


def test_shop_grouped_detailed_habitat_and_publish(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    result = harness.route("p商店")
    assert result is not None
    message = result.messages[0]
    assert message.template == "shopboard.html"
    payload = message.template_data
    assert payload["title"] == "格连商店"
    assert payload["subtitle"] == "共 3 件"
    assert payload["deduped"] is True
    assert [g["label"] for g in payload["groups"]] == ["星空码 XBGD1234", "星空码 AB12CD34"]
    assert payload["groups"][0]["count"] == "2件"
    assert [item["name"] for item in payload["groups"][0]["items"]] == ["竹笋", "月光桌"]
    assert payload["groups"][1]["count"] == "1件"
    assert payload["groups"][1]["items"][0]["name"] == "树胶"
    assert payload["groups"][0]["star_code"] == "XBGD1234"
    assert "【格连商店】共 3 件" in message.text
    assert "星空码 XBGD1234（2件）：竹笋、月光桌" in message.text
    assert "星空码 AB12CD34（1件）：树胶" in message.text
    assert "商品数据：已去重（同名商品仅显示一次）" in message.text
    assert "指令：p商店 详细 查看未去重完整数据" in message.text
    assert "星空码（方便复制）：" in message.caption
    assert "XBGD1234（竹笋、月光桌）" in message.caption
    assert "AB12CD34（树胶）" in message.caption

    filtered = harness.route("p商店 竹笋")
    assert filtered is not None
    payload = filtered.messages[0].template_data
    assert payload["title"] == "格连商店 · 竹笋"
    assert payload["subtitle"] == "共 1 件"
    assert len(payload["groups"]) == 1
    assert payload["groups"][0]["label"] == "星空码 XBGD1234"
    assert payload["groups"][0]["count"] == "1件"
    assert [item["name"] for item in payload["groups"][0]["items"]] == ["竹笋"]

    detailed = harness.route("p商店 详细")
    assert detailed is not None
    payload = detailed.messages[0].template_data
    assert payload["title"] == "格连商店 · 详细（未去重）"
    assert payload["deduped"] is False
    assert [g["label"] for g in payload["groups"]] == ["星空码 XBGD1234", "星空码 AB12CD34"]
    assert [item["name"] for item in payload["groups"][0]["items"]] == ["竹笋", "月光桌", "竹笋"]
    assert payload["groups"][0]["count"] == "3件"
    assert "商品数据：未去重（含重复商品）" in detailed.messages[0].text
    assert "指令：p商店 查看去重图" in detailed.messages[0].text

    alias = harness.route("p格连商店")
    assert alias is not None and alias.messages[0].template == "shopboard.html"
    alias2 = harness.route("p格林商店 月光桌")
    assert alias2 is not None and alias2.messages[0].template_data["title"] == "格连商店 · 月光桌"
    page_filter = harness.route("p商店 2 竹笋")
    assert page_filter is not None and page_filter.messages[0].template_data["title"] == "格连商店 · 竹笋"

    habitat = harness.route("p商店 小栖地相关")
    assert habitat is not None and habitat.messages[0].template is None
    assert "小栖息地商品汇总：" in habitat.messages[0].text
    assert "直接使用星空码访问即可" in habitat.messages[0].text
    assert "小栖地木桌  HAB12345" in habitat.messages[0].text
    missing = harness.route("p商店 不存在")
    assert missing is not None and "格连商店暂无「不存在」相关商品。" in missing.messages[0].text

    assert harness.route("p商店 发布 竹笋") is None
    binding_config = PluginConfig.from_mapping({"enable_account_binding": True})
    bound = build_harness(tmp_path / "binding", loader, binding_config)
    unbound = bound.route("p商店 发布 竹笋", user_id="100009")
    assert unbound is not None and "发布/提交类功能需先绑定账号" in unbound.messages[0].text
    assert bound.state["published_shop"] == []
    _bind_account(bound)
    bound.state["fail_shop_items"] = {"木桌"}
    batch = bound.route("p商店 发布 竹笋  木桌 树胶", user_id="100001")
    assert batch is not None
    message = batch.messages[0]
    assert message.template == "datalist.html"
    payload = message.template_data
    assert payload["enTitle"] == "GLENN SHOP · PUBLISH"
    assert payload["title"] == "格连商店 · 发布结果（成功 2 件 / 失败 1 件）"
    assert payload["subtitle"] == "共 3 项"
    assert payload["cols"] == 4
    assert payload["cmd"] == "商店"
    assert payload["banner"] == {"kind": "brand"}
    assert payload["groups"] == [
        {
            "items": [
                {"name": "竹笋", "meta": "发布成功", "img_name": ""},
                {"name": "木桌", "meta": "发布失败：商品审核失败", "img_name": ""},
                {"name": "树胶", "meta": "发布成功", "img_name": "树胶"},
            ]
        }
    ]
    assert payload["foot"] == "使用星空码访问星球即可"
    text = message.text
    assert "格连商店发布完成：成功 2 件，失败 1 件" in text
    assert "· 竹笋" in text and "· 树胶" in text
    assert "失败：\n· 木桌（商品审核失败）" in text
    assert "（发布身份：云果 ｜ 星空码：AB12CD34）" in text
    assert "交易请在游戏内完成，谨防私下交易受骗" in text
    assert [body["itemName"] for body in bound.state["published_shop"]] == ["竹笋", "木桌", "树胶"]
    assert all(
        body["starCode"] == "AB12CD34" and body["authorUid"] == "1000001" and body["authorName"] == "云果"
        for body in bound.state["published_shop"]
    )
    cooled = bound.route("p商店 发布 树胶", user_id="100001")
    assert cooled is not None
    assert cooled.messages[0].template is None
    assert "操作过于频繁，请" in cooled.messages[0].text
    assert len(bound.state["published_shop"]) == 3


def test_shop_publish_card_pagination_disabled_and_service_fallback(
    tmp_path: Path, loader: PlanetDataLoader
) -> None:
    binding_config = PluginConfig.from_mapping({"enable_account_binding": True})
    bound = build_harness(tmp_path / "binding", loader, binding_config)
    _bind_account(bound)

    names = [f"未知物品{i}" for i in range(101)]
    batch = bound.route("p商店 发布 " + " ".join(names), user_id="100001")
    assert batch is not None
    message = batch.messages[0]
    assert message.template == "datalist.html"
    payload = message.template_data
    assert payload["title"] == "格连商店 · 发布结果（成功 101 件）"
    assert payload["subtitle"] == "第 1/2 页 · 共 101 项"
    assert payload["foot"] == "翻页指令：p商店 <页码>（第 1/2 页，共 101 项）"
    assert len(payload["groups"][0]["items"]) == 100
    assert payload["groups"][0]["items"][0] == {
        "name": "未知物品0",
        "meta": "发布成功",
        "img_name": "",
    }
    assert len(bound.state["published_shop"]) == 101
    assert "格连商店发布完成：成功 101 件" in message.text

    # Cooldown blocks the next publish and falls back to plain text instead of a card.
    blocked = bound.route("p商店 发布 树胶", user_id="100001")
    assert blocked is not None
    assert blocked.messages[0].template is None
    assert "操作过于频繁，请" in blocked.messages[0].text

    # A structured service failure (`ok=False` or empty rows) must degrade to plain text.
    async def failing_publish(bind: Any, names: list[str], **kwargs: Any) -> dict[str, Any]:
        return {
            "ok": False,
            "blocked": False,
            "text": "格连商店发布服务暂不可用",
            "rows": [],
        }

    fallback_bound = build_harness(tmp_path / "fallback", loader, binding_config)
    _bind_account(fallback_bound)
    fallback_bound.community.publish_shop_items = failing_publish  # type: ignore[method-assign]
    fallback = fallback_bound.route("p商店 发布 竹笋", user_id="100001")
    assert fallback is not None
    assert fallback.messages[0].template is None
    assert fallback.messages[0].text == "格连商店发布服务暂不可用"

    # Empty rows also degrade to plain text even when ok=True.
    async def empty_publish(bind: Any, names: list[str], **kwargs: Any) -> dict[str, Any]:
        return {"ok": True, "blocked": False, "text": "没有可展示的发布结果", "rows": []}

    fallback_bound.community.publish_shop_items = empty_publish  # type: ignore[method-assign]
    empty = fallback_bound.route("p商店 发布 竹笋", user_id="100001")
    assert empty is not None
    assert empty.messages[0].template is None
    assert empty.messages[0].text == "没有可展示的发布结果"


def test_trade_lists_and_publish_with_cooldown(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    consignment = harness.route("p寄售")
    assert consignment is not None
    message = consignment.messages[0]
    assert message.template == "datalist.html"
    assert message.template_data["title"] == "星光小站 · 寄售"
    assert message.template_data["subtitle"] == "共 1 条"
    assert "· 笋 ×10（星空码 XBGD1234 · 云果 · 参考价 50）" in message.text
    wanted = harness.route("p求购")
    assert wanted is not None
    assert wanted.messages[0].template_data["title"] == "星光小站 · 求购"
    assert "· 树胶 ×5（星空码 AB12CD34 · 缇卡）" in wanted.messages[0].text
    filtered = harness.route("p寄售 笋")
    assert filtered is not None and filtered.messages[0].template_data["title"] == "星光小站 · 寄售 · 笋"
    assert harness.route("p求购 不存在").messages[0].text == "使用星空码访问星球即可\n求购「不存在」暂无数据。"
    assert harness.route("p寄售 发布 笋 10 50") is None

    binding_config = PluginConfig.from_mapping({"enable_account_binding": True})
    bound = build_harness(tmp_path / "binding", loader, binding_config)
    unbound = bound.route("p寄售 发布 笋 10 50", user_id="100009")
    assert unbound is not None and "发布/提交类功能需先绑定账号" in unbound.messages[0].text
    _bind_account(bound)
    published = bound.route("p寄售 发布 笋 10 50", user_id="100001")
    assert published is not None
    assert "寄售已发布到星光小站：笋 ×10 参考价 50" in published.messages[0].text
    assert "发布身份：云果 ｜ 星空码：AB12CD34" in published.messages[0].text
    first = bound.state["published_trade"][0]
    assert first == {
        "starCode": "AB12CD34",
        "authorUid": "1000001",
        "authorName": "云果",
        "itemName": "笋",
        "count": 10,
        "price": 50.0,
    }
    cooled = bound.route("p寄售 发布 笋 1 2", user_id="100001")
    assert cooled is not None and "操作过于频繁" in cooled.messages[0].text
    assert len(bound.state["published_trade"]) == 1
    bound.community.cooldowns.clear()

    _bind_account(bound, user_id="100002", name="缇卡", uid="1000002")
    wanted_pub = bound.route("p求购 发布 树胶 5", user_id="100002")
    assert wanted_pub is not None
    assert "求购已发布到星光小站：树胶 ×5" in wanted_pub.messages[0].text
    assert "发布身份：缇卡" in wanted_pub.messages[0].text
    second = bound.state["published_trade"][1]
    assert second["itemName"] == "树胶" and second["count"] == 5 and second["authorUid"] == "1000002"
    assert "price" not in second


def test_team_listing_join_and_publish(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    listing = harness.route("p组队")
    assert listing is not None
    message = listing.messages[0]
    assert message.template == "datalist.html"
    assert message.template_data["title"] == "联机组队"
    assert message.template_data["subtitle"] == "共 1 支"
    assert "【联机组队】" in message.text
    assert "#1 晚八点钓鱼（啊咪啦牌）｜发起人 云果｜星空码 XBGD1234｜人数 1/4" in message.text
    assert message.template_data["foot"] == "使用星空码访问星球即可"
    assert harness.route("p组队 加入 1") is None

    binding_config = PluginConfig.from_mapping({"enable_account_binding": True})
    bound = build_harness(tmp_path / "binding", loader, binding_config)
    unbound_list = bound.route("p组队")
    assert unbound_list.messages[0].template_data["foot"] == "p组队 加入 <编号> 加入"
    assert "发送「p组队 加入 <编号>」即可加入。" in unbound_list.messages[0].text
    unbound_join = bound.route("p组队 加入 1", user_id="100009")
    assert unbound_join is not None and "加入组队需先绑定星布谷地 UID" in unbound_join.messages[0].text
    assert bound.route("p组队 加入 1", user_id="100009") is not None

    _bind_account(bound)
    wrong_index = bound.route("p组队 加入 99", user_id="100001")
    assert wrong_index is not None
    assert "未找到编号 #99" in wrong_index.messages[0].text
    no_snapshot = bound.route("p组队 加入 1", user_id="100001", group_id="800002")
    assert no_snapshot is not None
    assert "当前会话暂无可用的组队编号快照" in no_snapshot.messages[0].text
    listed = bound.route("p组队", user_id="100001")
    assert listed is not None
    joined = bound.route("p组队 加入 1", user_id="100001")
    assert joined is not None
    assert "已加入 #1「晚八点钓鱼」。" in joined.messages[0].text
    assert bound.state["joined"] == [{"uid": "1000001", "nickname": "云果"}]

    published = bound.route(
        "p组队 发布 啊咪啦牌 晚八点钓鱼 4 2099/12/31 20:00", user_id="100001"
    )
    assert published is not None
    assert "联机组队已发布：晚八点钓鱼｜啊咪啦牌｜4人" in published.messages[0].text
    assert "发布身份：云果 ｜ UID 1000001 ｜ 星空码 AB12CD34" in published.messages[0].text
    body = bound.state["published_team"][0]
    assert body["title"] == "晚八点钓鱼"
    assert body["game"] == "啊咪啦牌"
    assert body["uid"] == "1000001"
    assert body["starCode"] == "AB12CD34"
    assert body["nickname"] == "云果"
    assert body["maxPlayers"] == 4
    assert body["startAt"].endswith("+00:00")

    cooled = bound.route("p组队 发布 啊咪啦牌 标题 4 2099/12/31 20:00", user_id="100001")
    assert cooled is not None and "操作过于频繁" in cooled.messages[0].text
    bound.community.cooldowns.clear()
    bad_game = bound.route("p组队 发布 原神 标题 4 2099/12/31 20:00", user_id="100001")
    assert bad_game is not None and "联机类型需为：啊咪啦牌 / 飞行棋 / 街市转盘" in bad_game.messages[0].text
    bad_time = bound.route("p组队 发布 啊咪啦牌 标题 4 明天", user_id="100001")
    assert bad_time is not None and "时间格式：月/日 时:分" in bad_time.messages[0].text
    past = bound.route("p组队 发布 啊咪啦牌 标题 4 2020/1/1 10:00", user_id="100001")
    assert past is not None and "开始时间不能早于现在。" in past.messages[0].text


def test_invite_share_validation_and_ranking(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    listing = harness.route("p邀请码")
    assert listing is not None and listing.messages[0].template is None
    text = listing.messages[0].text
    assert "【邀请码互助（星礼互助）】" in text
    assert "▸ 星礼互助（展示 2 个）" in text
    assert "· AB12CD34（置顶）  https://planet.mihoyo.com/?shareCode=AB12CD34" in text
    assert "· CD12EF34" in text
    assert harness.route("p邀请码 AB12CD34") is None
    assert harness.route("p排行 提交 草鱼 65.5 3") is None

    ranking = harness.route("p排行")
    assert ranking is not None
    message = ranking.messages[0]
    assert message.template == "ranking.html"
    assert message.template_data["title"] == "星布谷地巨物总榜"
    assert [entry["species"] for entry in message.template_data["entries"]] == ["草鱼", "眼斑龙虾"]
    assert "【星布谷地巨物总榜】（来源：星光小站）" in message.text
    assert "#1 草鱼 [鱼类] — 65.5 cm（捕获 3 次 · 云果）" in message.text
    assert "#2 眼斑龙虾 [海岸生物] — 48.5 cm（捕获 2 次 · 缇卡）" in message.text
    assert "p排行 提交" not in message.text
    filtered = harness.route("p排行 草鱼")
    assert filtered is not None
    assert filtered.messages[0].template_data["title"] == "草鱼 · 巨物排行榜"
    assert [entry["species"] for entry in filtered.messages[0].template_data["entries"]] == ["草鱼"]
    empty = harness.route("p排行 不存在")
    assert empty is not None and empty.messages[0].template is None
    assert "当前暂无「不存在」的巨物排行记录。" in empty.messages[0].text

    activity = harness.route("p社区活动")
    assert activity is not None
    message = activity.messages[0]
    assert message.template == "datalist.html"
    assert message.template_data["title"] == "社区活动"
    assert message.template_data["subtitle"] == "共 2 个"
    assert "【社区活动】" in message.text
    assert "#1 公测前瞻活动" in message.text
    assert "发送「p社区活动 <编号>」查看详情" in message.text
    assert "免责声明：社区活动由主办方自行组织" in message.text
    detail = harness.route("p社区活动 1")
    assert detail is not None
    detail_msg = detail.messages[0]
    assert detail_msg.template is None
    assert "【社区活动 · 公测前瞻活动】" in detail_msg.text
    assert "活动编号：#1 ｜ 主办方：星光小站" in detail_msg.text
    assert "活动详情：活动详情内容" in detail_msg.text
    assert "免责声明：社区活动由主办方自行组织" in detail_msg.text
    assert detail_msg.image_urls == ["https://example.com/poster.png"]
    search = harness.route("p社区活动 前瞻")
    assert search is not None
    assert search.messages[0].template_data["title"] == "社区活动 · 前瞻"
    assert "公测前瞻活动" in search.messages[0].text
    search_miss = harness.route("p社区活动 不存在")
    assert search_miss is not None and "未找到与「不存在」相关的社区活动。" in search_miss.messages[0].text
    detail_miss = harness.route("p社区活动 999")
    assert detail_miss is not None
    assert "未找到活动 #999，请先发送「p社区活动」查看列表。" in detail_miss.messages[0].text

    workshop = harness.route("p谷地工坊")
    assert workshop is not None
    message = workshop.messages[0]
    assert message.template == "datalist.html"
    assert message.template_data["title"] == "谷地工坊"
    assert message.template_data["subtitle"] == "共 1 条"
    assert "【谷地工坊】共 1 条" in message.text
    assert "1. 迷宫花园 76723（云果 · 花园迷宫与露营区一体化设计）" in message.text
    assert "工坊工具：https://petitmaker.com.cn/" in message.text
    filtered_workshop = harness.route("p谷地工坊 露营")
    assert filtered_workshop is not None
    assert filtered_workshop.messages[0].template_data["title"] == "谷地工坊 · 露营"
    workshop_miss = harness.route("p谷地工坊 不存在")
    assert workshop_miss is not None
    assert "谷地工坊未找到与「不存在」相关的星球分享。" in workshop_miss.messages[0].text

    qa = harness.route("p智能问答 树胶能卖吗")
    assert qa is not None
    assert "【星光小站 · 星谷互助问答】\n树胶属于基础建造材料，前期不建议出售。" in qa.messages[0].text
    assert harness.state["ai_qa_calls"] == 1
    qa_usage = harness.route("p智能问答")
    assert qa_usage is not None and "用法：p智能问答 <你的问题>" in qa_usage.messages[0].text
    qa_blocked = harness.route("p智能问答 cookie_token_v2=secret")
    assert qa_blocked is not None
    assert "已拦截且未发送至外部问答接口" in qa_blocked.messages[0].text
    assert harness.state["ai_qa_calls"] == 1
    harness.state["fail_ai_qa"] = True
    qa_local = harness.route("p智能问答 树胶能卖吗")
    assert qa_local is not None
    assert "【星布谷地知识库回答】" in qa_local.messages[0].text
    assert "物品：树胶" in qa_local.messages[0].text

    binding_config = PluginConfig.from_mapping({"enable_account_binding": True})
    bound = build_harness(tmp_path / "binding", loader, binding_config)
    _bind_account(bound)
    shared = bound.route("p邀请码 AB12CD34", user_id="100001")
    assert shared is not None
    assert "邀请码已分享到星光小站：AB12CD34" in shared.messages[0].text
    assert "https://planet.mihoyo.com/?shareCode=AB12CD34" in shared.messages[0].text
    assert bound.state["published_invites"][0]["code"] == "AB12CD34"
    assert bound.state["published_invites"][0]["activity"] == "star_gift"
    assert bound.state["published_invites"][0]["author_name"] == "云果"
    bound.community.cooldowns.clear()
    bad_code = bound.route("p邀请码 abc", user_id="100001")
    assert bad_code is not None and "邀请码格式无效" in bad_code.messages[0].text
    hostile = bound.route("p邀请码 https://evil.com/?shareCode=AB12CD34", user_id="100001")
    assert hostile is not None
    assert "邀请码链接域名不在米哈游官方白名单内，已拦截。" in hostile.messages[0].text
    official_url = bound.route(
        "p邀请码 https://planet.mihoyo.com/?shareCode=CD12EF34", user_id="100001"
    )
    assert official_url is not None
    assert "邀请码已分享到星光小站：CD12EF34" in official_url.messages[0].text
    cooled = bound.route("p邀请码 AB12CD34", user_id="100001")
    assert cooled is not None and "操作过于频繁" in cooled.messages[0].text

    ranking_submit_unbound = bound.route("p排行 提交 草鱼 65.5 3", user_id="100009")
    assert ranking_submit_unbound is not None
    assert "发布/提交类功能需先绑定账号" in ranking_submit_unbound.messages[0].text
    no_image = bound.route("p排行 提交 草鱼 65.5 3", user_id="100001")
    assert no_image is not None
    assert "提交巨物记录需附带游戏内截图图片" in no_image.messages[0].text
    no_count = bound.route(
        "p排行 提交 草鱼 65.5",
        user_id="100001",
        image_urls=["https://example.com/fish.png"],
    )
    assert no_count is not None and "请填写捕获次数" in no_count.messages[0].text
    submitted = bound.route(
        "p排行 提交 草鱼 65.5 3",
        user_id="100001",
        image_urls=["https://example.com/fish.png"],
    )
    assert submitted is not None
    assert "已提交巨物排行：草鱼 65.5cm（捕获 3 次，已附截图）" in submitted.messages[0].text
    assert bound.state["ranking_uploads"] == 1
    ticket_body = bound.state["published_veg"][0]
    assert ticket_body["type"] == "ranking"
    assert ticket_body["authorUid"] == "1000001"
    assert ticket_body["starCode"] == "AB12CD34"
    assert ticket_body["additionalData"]["itemName"] == "草鱼"
    assert ticket_body["additionalData"]["category"] == "鱼类"
    assert ticket_body["additionalData"]["sizeValue"] == 65.5
    assert ticket_body["additionalData"]["captureCount"] == 3
    assert ticket_body["additionalData"]["imageUrl"] == "https://img.test/ranking.jpg"
    zero_size = bound.route(
        "p排行 提交 草鱼 0 3",
        user_id="100001",
        image_urls=["https://example.com/fish.png"],
    )
    assert zero_size is not None and "请输入有效的尺寸数值" in zero_size.messages[0].text
    zero_count = bound.route(
        "p排行 提交 草鱼 10 0",
        user_id="100001",
        image_urls=["https://example.com/fish.png"],
    )
    assert zero_count is not None and "捕获次数需为大于等于 1 的整数" in zero_count.messages[0].text


def test_public_codes_news_and_reminder_routes(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    codes = harness.route("p兑换码")
    assert codes is not None
    message = codes.messages[0]
    assert message.template == "card.html"
    assert message.template_data["title"] == "星布谷地官方兑换码"
    assert message.template_data["sourceLabel"] == "Holyfox 兑换码库"
    section_titles = [section["title"] for section in message.template_data["sections"]]
    assert any("XBGD1204" in title for title in section_titles)
    assert any("HANVT5WDAL86" in title for title in section_titles)
    assert "EXPIRED_HOLYFOX" not in message.text
    assert "▸ XBGD1204" in message.text
    assert "HANVT5WDAL86" in message.text
    alias_codes = harness.route("pcode")
    assert alias_codes is not None and alias_codes.messages[0].template == "card.html"

    news = harness.route("p资讯")
    assert news is not None
    message = news.messages[0]
    assert message.template == "news.html"
    assert message.template_data["title"] == "星布谷地公告与社区资讯"
    assert message.template_data["items"]
    assert "【星布谷地公告与社区资讯】（来源：米游社星布谷地版区）" in message.text
    assert "发送「p资讯订阅」可在本群开启/关闭米游社官方公告定时推送。" == message.template_data["notice"]
    for command, title in (
        ("p公告", "星布谷地官方公告"),
        ("p热帖", "星布谷地社区热帖"),
        ("p攻略帖", "星布谷地精品攻略"),
    ):
        result = harness.route(command)
        assert result is not None, command
        assert result.messages[0].template == "news.html"
        assert result.messages[0].template_data["title"] == title
        assert result.messages[0].template_data["items"]

    denied = harness.route("p资讯订阅")
    assert denied is not None and "权限不足：仅群管理员或 Bot 主人可开关资讯推送。" in denied.messages[0].text
    private_sub = harness.route("p资讯订阅", is_group=False)
    assert private_sub is not None and "资讯订阅仅支持在群聊中设置。" in private_sub.messages[0].text
    subscribed = harness.route("p资讯订阅", is_admin=True)
    assert subscribed is not None
    assert "已开启本群星布谷地资讯定时推送（只推开启后的新资讯）。" in subscribed.messages[0].text
    state = harness.store.read_json("reminder_state.json")
    assert state["groups"]["aiocqhttp:800001"]["news"] is True
    assert state["groups"]["aiocqhttp:800001"]["platform_id"] == "aiocqhttp"
    assert state["groups"]["aiocqhttp:800001"]["umo"] == "aiocqhttp:GroupMessage:800001"
    unsubscribed = harness.route("p资讯订阅", is_admin=True)
    assert unsubscribed is not None
    assert "已关闭本群星布谷地资讯定时推送。" in unsubscribed.messages[0].text
    assert harness.store.read_json("reminder_state.json")["groups"]["aiocqhttp:800001"]["news"] is False

    status = harness.route("p提醒")
    assert status is not None and status.messages[0].template is None
    assert status.messages[0].text.startswith("【全局提醒设置】")
    assert "菜价刷新提醒：默认关闭（本群未开启）" in status.messages[0].text
    enabled = harness.route("p提醒 开 菜价")
    assert enabled is not None
    assert "已开启本群「菜价刷新提醒」。" in enabled.messages[0].text
    assert harness.store.read_json("reminder_state.json")["groups"]["aiocqhttp:800001"]["veg"] is True
    status_after = harness.route("p提醒 设置")
    assert status_after is not None
    assert "菜价刷新提醒：默认关闭（本群已开启）" in status_after.messages[0].text
    assert "活动提醒：默认关闭（本群未开启）" in status_after.messages[0].text
    private_reminder = harness.route("p提醒 开 活动", is_group=False)
    assert private_reminder is not None and "提醒开关仅支持在群聊中设置。" in private_reminder.messages[0].text
    disabled_off = harness.route("p提醒 关 菜价")
    assert disabled_off is not None
    assert "已关闭本群「菜价刷新提醒」。" in disabled_off.messages[0].text


def test_upstream_error_messages_are_friendly(tmp_path: Path, loader: PlanetDataLoader) -> None:
    responder, state = make_site_responder()
    state["fail"] = True
    harness = build_harness(tmp_path, loader, responder=responder, state=state)
    assert harness.route("p菜价").messages[0].text.startswith("当前暂无菜价数据（上游接口暂不可用，请稍后再试）。")
    assert "读取格连商店失败：" in harness.route("p商店").messages[0].text
    assert "当前巨物排行榜上游接口暂不可用，请稍后再试。" in harness.route("p排行").messages[0].text
    assert "当前联机组队上游接口暂不可用：" in harness.route("p组队").messages[0].text
    assert "读取社区活动失败：" in harness.route("p社区活动").messages[0].text
    assert "当前谷地工坊上游接口暂不可用：" in harness.route("p谷地工坊").messages[0].text
    assert "读取邀请码失败：" in harness.route("p邀请码").messages[0].text
    assert "读取花卉种子失败：" in harness.route("p花卉种子").messages[0].text

    state["fail_bbs"] = True
    state["fail"] = False
    news = harness.route("p资讯")
    assert news is not None
    assert "当前暂无最新资讯或上游接口暂不可用，请稍后再试。" in news.messages[0].text

    mock_config = PluginConfig.from_mapping({"mock_enabled": True})
    responder2, state2 = make_site_responder()
    # Let site_api fail while xbgd adapter also fails so the mock source is used.
    def mock_responder(req: Any) -> HttpResponse:
        if req.url.startswith("https://xbgd.test/api") or "xbgd.sanha2333" in req.url:
            return fail_response("xbgd down")
        return responder2(req)

    mock_harness = build_harness(tmp_path / "mock", loader, mock_config, responder=mock_responder, state=state2)
    veg = mock_harness.route("p菜价")
    assert veg is not None
    assert "（Mock）" in veg.messages[0].text
    assert "番茄菜价排行" in veg.messages[0].text


def test_flower_seeds_and_static_trade_aliases(tmp_path: Path, loader: PlanetDataLoader) -> None:
    harness = build_harness(tmp_path, loader)
    seeds = harness.route("p花卉种子")
    assert seeds is not None
    assert "【特色花卉种子】" in seeds.messages[0].text
    assert "使用星空码访问星球即可" in seeds.messages[0].text
    assert "▸ 向日葵（1个）：XBGD1234" in seeds.messages[0].text
    filtered = harness.route("p花卉种子 向日葵")
    assert filtered is not None
    assert "【花卉种子 · 向日葵】" in filtered.messages[0].text
    missing = harness.route("p花卉种子 不存在")
    assert missing is not None and "暂无「不存在」花卉种子数据。" in missing.messages[0].text


# ---------- Renderer and delivery fallback tests ----------


def _renderer_config(**overrides: Any) -> PluginConfig:
    return PluginConfig.from_mapping({"render_backend": "astrbot", **overrides})


class _BrokenLocalBrowser:
    async def render_html(self, *args: Any, **kwargs: Any) -> str:
        raise PlaywrightUnavailableError("playwright not installed")

    async def close(self) -> None:
        return None


class _WorkingLocalBrowser:
    def __init__(self) -> None:
        self.calls = 0

    async def render_html(self, *args: Any, **kwargs: Any) -> str:
        self.calls += 1
        return "/tmp/local-card.jpg"

    async def close(self) -> None:
        return None


def test_planet_renderer_fallbacks(tmp_path: Path, loader: PlanetDataLoader) -> None:
    async def scenario() -> None:
        data = {"title": "测试卡片", "name": "草鱼"}

        disabled = PlanetRenderer(
            _renderer_config(render_enabled=False), loader, cache_dir=tmp_path / "cache"
        )
        called = {"count": 0}

        async def html_render(tmpl: str, body: dict[str, Any], options: dict[str, Any] | None) -> str:
            called["count"] += 1
            return "https://img.test/card.jpg"

        assert await disabled.render_to_image("card.html", data, html_render) is None
        assert called["count"] == 0

        astrbot = PlanetRenderer(
            _renderer_config(render_backend="astrbot"),
            loader,
            cache_dir=tmp_path / "cache2",
            local_browser=_BrokenLocalBrowser(),
        )
        assert await astrbot.render_to_image("card.html", data, html_render) == "https://img.test/card.jpg"
        assert called["count"] == 1
        assert await astrbot.render_to_image("card.html", data, None) is None

        async def empty_render(tmpl: str, body: dict[str, Any], options: dict[str, Any] | None) -> str:
            return "   "

        assert await astrbot.render_to_image("card.html", data, empty_render) is None

        async def failing_render(tmpl: str, body: dict[str, Any], options: dict[str, Any] | None) -> str:
            raise RuntimeError("render failed")

        assert await astrbot.render_to_image("card.html", data, failing_render) is None
        assert await astrbot.render_to_image("no_such_template.html", data, html_render) is None

        local_only = PlanetRenderer(
            _renderer_config(render_backend="local_playwright"),
            loader,
            cache_dir=tmp_path / "cache3",
            local_browser=_BrokenLocalBrowser(),
        )
        assert await local_only.render_to_image("card.html", data, html_render) is None
        assert called["count"] == 1

        working_browser = _WorkingLocalBrowser()
        local_ok = PlanetRenderer(
            _renderer_config(render_backend="local_playwright"),
            loader,
            cache_dir=tmp_path / "cache4",
            local_browser=working_browser,
        )
        assert await local_ok.render_to_image("card.html", data, html_render) == "/tmp/local-card.jpg"
        assert working_browser.calls == 1

        auto_broken = PlanetRenderer(
            _renderer_config(render_backend="auto"),
            loader,
            cache_dir=tmp_path / "cache5",
            local_browser=_BrokenLocalBrowser(),
        )
        assert await auto_broken.render_to_image("card.html", data, html_render) == "https://img.test/card.jpg"

        auto_ok = PlanetRenderer(
            _renderer_config(render_backend="auto"),
            loader,
            cache_dir=tmp_path / "cache6",
            local_browser=_WorkingLocalBrowser(),
        )
        before = called["count"]
        assert await auto_ok.render_to_image("card.html", data, html_render) == "/tmp/local-card.jpg"
        assert called["count"] == before

        auto_missing = PlanetRenderer(
            _renderer_config(render_backend="astrbot"), loader, cache_dir=tmp_path / "cache7"
        )
        assert await auto_missing.render_to_image("card.html", data, None) is None

    asyncio.run(scenario())


def test_main_delivery_render_disabled_and_send_failure_fallbacks(
    astrbot_env: AstrBotEnv, tmp_path: Path
) -> None:
    async def scenario() -> None:
        PluginMessage = astrbot_env.types.PluginMessage
        HandlerResult = astrbot_env.types.HandlerResult

        star = astrbot_env.make_planet_star(tmp_path, {"render_enabled": False})
        event = astrbot_env.make_event("p图鉴 草鱼")
        await star._deliver_message(
            event,
            PluginMessage(
                text="【草鱼】回退文本",
                template="detail.html",
                template_data={"title": "草鱼"},
            ),
        )
        assert len(event.sent) == 1
        chain = list(event.sent[0])
        assert len(chain) == 1
        assert isinstance(chain[0], astrbot_env.modules["astrbot.api.message_components"].Plain)
        assert chain[0].text == "【草鱼】回退文本"

        result_event = astrbot_env.make_event("p帮助")
        await star._deliver_result(
            result_event,
            HandlerResult.render("help.html", {"title": "帮助"}, "帮助回退文本"),
        )
        assert len(result_event.sent) == 1
        assert list(result_event.sent[0])[0].text == "帮助回退文本"

        # Rendering enabled but renderer fails: fall back to text.
        star2 = astrbot_env.make_planet_star(
            tmp_path / "r2", {"render_enabled": True, "render_backend": "astrbot"}
        )
        render_calls = {"count": 0}

        async def fail_render(tmpl: str, data: dict[str, Any], html_render_fn: Any) -> None:
            render_calls["count"] += 1
            return None

        star2.renderer.render_to_image = fail_render
        event2 = astrbot_env.make_event("p图鉴 草鱼")
        await star2._deliver_message(
            event2,
            PluginMessage(text="失败回退", template="detail.html", template_data={"title": "草鱼"}),
        )
        assert render_calls["count"] == 1
        assert len(event2.sent) == 1
        assert list(event2.sent[0])[0].text == "失败回退"

        # Renderer returns an image, but sending the image fails: fall back to text.
        async def ok_render(tmpl: str, data: dict[str, Any], html_render_fn: Any) -> str:
            return "https://img.test/card.jpg"

        star2.renderer.render_to_image = ok_render
        event3 = astrbot_env.make_event("p图鉴 草鱼", send_fail_times=1)
        await star2._deliver_message(
            event3,
            PluginMessage(text="发图失败回退", template="detail.html", template_data={"title": "草鱼"}),
        )
        assert len(event3.sent) == 1
        assert list(event3.sent[0])[0].text == "发图失败回退"

        # Successful image send sends an image component without the text fallback.
        event4 = astrbot_env.make_event("p图鉴 草鱼")
        await star2._deliver_message(
            event4,
            PluginMessage(text="不会发送的文本", template="detail.html", template_data={"title": "草鱼"}),
        )
        assert len(event4.sent) == 1
        image_comp = list(event4.sent[0])[0]
        assert isinstance(image_comp, astrbot_env.modules["astrbot.api.message_components"].Image)
        assert image_comp.url == "https://img.test/card.jpg"

        # No template + image URLs + text delivers both components directly.
        event5 = astrbot_env.make_event("x")
        await star._deliver_message(
            event5,
            PluginMessage(text="带图文本", image_urls=["https://img.test/shot.png"]),
        )
        comps = list(event5.sent[0])
        assert len(comps) == 2
        assert comps[0].url == "https://img.test/shot.png"
        assert comps[1].text == "带图文本"

    asyncio.run(scenario())


# ---------- LLM tool gating and execution ----------


def _llm_tool_calls(env: AstrBotEnv) -> list[tuple[str, dict[str, Any]]]:
    return [
        ("planet_search_codex", {"query": "草鱼"}),
        ("planet_list_codex", {"category": "海洋生物", "page": 1}),
        ("planet_search_recipe", {"query": "和煦花果茶"}),
        ("planet_search_flower", {"flower_name": "白冰凌花", "mode": "hybrid"}),
        ("planet_search_neighbor", {"name": "云果"}),
        ("planet_search_island", {"query": "夜栀之屿", "mode": "auto"}),
        ("planet_query_guide", {"query": "第1天"}),
        ("planet_query_veg_price", {"crop": "番茄", "page": 1}),
        ("planet_query_shop", {"keyword": "竹笋", "mode": "dedup", "page": 1}),
        ("planet_query_trade", {"kind": "寄售", "keyword": "", "page": 1}),
        ("planet_query_community", {"topic": "team", "query": ""}),
        ("planet_query_codes", {}),
        ("planet_query_news", {"kind": "all"}),
    ]


def test_llm_tools_registry_and_group_addressing_gate(
    astrbot_env: AstrBotEnv, tmp_path: Path
) -> None:
    async def scenario() -> None:
        main = astrbot_env.main
        expected_names = {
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
        assert main.PLANET_LLM_TOOL_NAMES == expected_names
        assert len(main.PLANET_LLM_TOOL_NAMES) == 13
        star = astrbot_env.make_planet_star(
            tmp_path,
            {
                "llm_tools_send_card": False,
                "render_enabled": False,
                "enable_account_binding": False,
                "enable_mys_account_commands": False,
            },
        )
        decorated = {
            getattr(value, "__llm_tool_name__", None)
            for name, value in main.PlanetStar.__dict__.items()
            if callable(value) and getattr(value, "__llm_tool_name__", None)
        }
        assert decorated == expected_names
        for name in expected_names:
            assert callable(getattr(star, name))

        responder, state = make_site_responder()
        star.http_client._request_fn = FakeHttpTransport(responder)

        SelfId = "999000"
        At = astrbot_env.modules["astrbot.api.message_components"].At
        AtAll = astrbot_env.modules["astrbot.api.message_components"].AtAll
        Plain = astrbot_env.modules["astrbot.api.message_components"].Plain
        Reply = astrbot_env.modules["astrbot.api.message_components"].Reply
        CallToolResult = astrbot_env.modules["mcp.types"].CallToolResult

        disallowed_events = [
            astrbot_env.make_event("帮我查一下草鱼"),
            astrbot_env.make_event("草鱼", components=[At("123456"), Plain("草鱼")]),
            astrbot_env.make_event("草鱼", components=[AtAll(), Plain("草鱼")]),
            astrbot_env.make_event("草鱼", components=[Reply(sender_id="123456"), Plain("草鱼")]),
            astrbot_env.make_event("草鱼", components=[Reply(id="m1"), Plain("草鱼")]),
            astrbot_env.make_event(
                "草鱼",
                components=[Plain("草鱼")],
                raw_message={"message": [{"type": "at", "data": {"qq": "123456"}}]},
            ),
            astrbot_env.make_event(
                "草鱼",
                components=[Plain("草鱼")],
                raw_message={"reply": {"sender_id": "123456"}},
            ),
            # Plain-text CQ spoof when the same text is present in a Plain component.
            astrbot_env.make_event(
                f"[CQ:at,qq={SelfId}] 草鱼",
                components=[Plain(f"[CQ:at,qq={SelfId}] 草鱼")],
                raw_message={"message": f"[CQ:at,qq={SelfId}] 草鱼"},
            ),
        ]
        for event in disallowed_events:
            assert star._is_llm_tool_allowed(event) is False
            for tool_name, kwargs in _llm_tool_calls(astrbot_env):
                result = await getattr(star, tool_name)(event, **kwargs)
                assert isinstance(result, CallToolResult), tool_name
                assert result.content == [], tool_name
            assert event.sent == []
        assert state["requests"] == []

        allowed_events = [
            astrbot_env.make_event("查草鱼", components=[At(SelfId), Plain("查草鱼")]),
            astrbot_env.make_event("查草鱼", components=[Reply(sender_id=SelfId), Plain("查草鱼")]),
            astrbot_env.make_event(
                "查草鱼",
                components=[Plain("查草鱼")],
                raw_message={"message": [{"type": "at", "data": {"qq": SelfId}}]},
            ),
            astrbot_env.make_event(
                "查草鱼",
                components=[Plain("查草鱼")],
                raw_message={"reply": {"sender_id": SelfId}},
            ),
            astrbot_env.make_event(
                "查草鱼",
                components=[Plain("查草鱼")],
                raw_message={"message": f"[CQ:at,qq={SelfId}] 查草鱼"},
            ),
        ]
        for event in allowed_events:
            assert star._is_llm_tool_allowed(event) is True

        private = astrbot_env.make_event("草鱼", is_group=False)
        assert star._is_llm_tool_allowed(private) is True

        # Malformed scopes fail closed even when addressed.
        malformed = [
            astrbot_env.make_event(
                "查草鱼",
                components=[At(SelfId), Plain("查草鱼")],
                raw_obj_type_override=astrbot_env.modules["astrbot.core.platform.message_type"].MessageType.OTHER_MESSAGE,
            ),
            astrbot_env.make_event(
                "查草鱼",
                components=[At(SelfId), Plain("查草鱼")],
                umo="bad-umo",
            ),
            astrbot_env.make_event(
                "查草鱼",
                components=[At(SelfId), Plain("查草鱼")],
                umo="other:GroupMessage:800001",
            ),
        ]
        for event in malformed:
            assert star._is_llm_tool_allowed(event) is False

        # Configuration gates.
        require_at_off = astrbot_env.make_planet_star(
            tmp_path / "require_off", {"llm_tools_require_at_in_group": False}
        )
        assert require_at_off._is_llm_tool_allowed(astrbot_env.make_event("草鱼")) is True

        private_off = astrbot_env.make_planet_star(tmp_path / "private_off", {"allow_private": False})
        assert private_off._is_llm_tool_allowed(private) is False
        assert private_off._is_llm_tool_allowed(
            astrbot_env.make_event("查草鱼", components=[At(SelfId), Plain("查草鱼")])
        ) is True

        whitelisted = astrbot_env.make_planet_star(
            tmp_path / "whitelist", {"enabled_groups": ["800001"]}
        )
        assert whitelisted._is_llm_tool_allowed(
            astrbot_env.make_event("查草鱼", components=[At(SelfId), Plain("查草鱼")])
        ) is True
        assert whitelisted._is_llm_tool_allowed(
            astrbot_env.make_event(
                "查草鱼",
                group_id="800002",
                components=[At(SelfId), Plain("查草鱼")],
            )
        ) is False

        # on_llm_request strips only planet_* tools for disallowed group events.
        ToolSet = astrbot_env.modules["astrbot.core.agent.tool"].ToolSet
        ProviderRequest = astrbot_env.modules["astrbot.api.provider"].ProviderRequest
        from types import SimpleNamespace

        tools = [
            SimpleNamespace(name="planet_search_codex"),
            SimpleNamespace(name="other_tool"),
            SimpleNamespace(name="planet_query_codes"),
        ]
        request = ProviderRequest(func_tool=ToolSet(tools))
        await star.on_planet_llm_request(astrbot_env.make_event("草鱼"), request)
        assert [tool.name for tool in request.func_tool.tools] == ["other_tool"]

        kept_request = ProviderRequest(func_tool=ToolSet(tools))
        await star.on_planet_llm_request(
            astrbot_env.make_event("草鱼", components=[At(SelfId), Plain("草鱼")]),
            kept_request,
        )
        assert [tool.name for tool in kept_request.func_tool.tools] == [
            "planet_search_codex",
            "other_tool",
            "planet_query_codes",
        ]
        private_request = ProviderRequest(func_tool=ToolSet(tools))
        await star.on_planet_llm_request(private, private_request)
        assert len(private_request.func_tool.tools) == 3

        none_request = ProviderRequest(func_tool=None)
        await star.on_planet_llm_request(astrbot_env.make_event("草鱼"), none_request)
        assert none_request.func_tool is None

        non_planet_tools = ToolSet([SimpleNamespace(name="other_tool")])
        unchanged = ProviderRequest(func_tool=non_planet_tools)
        await star.on_planet_llm_request(astrbot_env.make_event("草鱼"), unchanged)
        assert unchanged.func_tool is non_planet_tools

    asyncio.run(scenario())


def test_llm_tools_allowed_invocations_and_invalid_arguments(
    astrbot_env: AstrBotEnv, tmp_path: Path
) -> None:
    async def scenario() -> None:
        At = astrbot_env.modules["astrbot.api.message_components"].At
        Plain = astrbot_env.modules["astrbot.api.message_components"].Plain
        CallToolResult = astrbot_env.modules["mcp.types"].CallToolResult
        star = astrbot_env.make_planet_star(
            tmp_path,
            {
                "llm_tools_send_card": False,
                "render_enabled": False,
                "enable_account_binding": False,
                "enable_mys_account_commands": False,
            },
        )
        responder, state = make_site_responder()
        star.http_client._request_fn = FakeHttpTransport(responder)
        event = astrbot_env.make_event("查一下", components=[At("999000"), Plain("查一下")])
        assert star._is_llm_tool_allowed(event) is True

        codex = await star.planet_search_codex(event, query="草鱼")
        assert isinstance(codex, str)
        assert "【图鉴 · 草鱼】" in codex
        assert event.sent == []

        empty_codex = await star.planet_search_codex(event, query="")
        assert isinstance(empty_codex, str)
        assert "用法：p图鉴 <名称>" in empty_codex
        codex_bad_arg = await star.planet_search_codex(event, query=None)
        assert isinstance(codex_bad_arg, str)
        assert "参数 query 格式无效" in codex_bad_arg

        codex_list = await star.planet_list_codex(event, category="海洋生物")
        assert "【海洋生物图鉴】" in codex_list
        assert "共 139 项" in codex_list
        list_empty = await star.planet_list_codex(event, category="")
        assert "请指定要查看的图鉴分类" in list_empty
        list_unknown = await star.planet_list_codex(event, category="不存在的分类")
        assert "不支持的图鉴分类「不存在的分类」" in list_unknown
        island_list_card = await star.planet_list_codex(event, category="星屿")
        assert "【星海地图 · " in island_list_card

        recipe_detail = await star.planet_search_recipe(event, query="和煦花果茶")
        assert "【菜谱 · 和煦花果茶】" in recipe_detail
        assert "所需食材：水果类/鲜花 + 鲜花" in recipe_detail
        recipe_reverse = await star.planet_search_recipe(event, query="笋")
        assert "【含「笋」的菜谱" in recipe_reverse
        assert "配方：" in recipe_reverse
        recipe_miss = await star.planet_search_recipe(event, query="不存在的暗黑料理")
        assert "未找到与「不存在的暗黑料理」匹配的菜谱或食材。" in recipe_miss
        recipe_bad_arg = await star.planet_search_recipe(event, query=123)
        assert "参数 query 格式无效" in recipe_bad_arg

        flower = await star.planet_search_flower(event, flower_name="白冰凌花", mode="hybrid")
        assert "【花卉 · 白冰凌花】" in flower
        flower_bad_mode = await star.planet_search_flower(event, flower_name="白冰凌花", mode="bogus")
        assert "不支持的花卉查询模式" in flower_bad_mode
        flower_bad_type = await star.planet_search_flower(event, flower_name="白冰凌花", mode=None)
        assert "参数 mode 格式无效" in flower_bad_type
        seeds_all = await star.planet_search_flower(event, flower_name="", mode="seed")
        assert "【特色花卉种子】" in seeds_all and "向日葵" in seeds_all
        seeds = await star.planet_search_flower(event, flower_name="向日葵", mode="seed")
        assert "【花卉种子 · 向日葵】" in seeds and "向日葵" in seeds

        neighbor = await star.planet_search_neighbor(event, name="云果")
        assert "【友邻 · 云果】" in neighbor
        neighbor_miss = await star.planet_search_neighbor(event, name="不存在")
        assert "未找到友邻「不存在」" in neighbor_miss

        island = await star.planet_search_island(event, query="夜栀之屿", mode="auto")
        assert "夜栀之屿" in island and "特产：冰凌花" in island
        island_specialty = await star.planet_search_island(event, query="龙血木", mode="specialty")
        assert "【星屿特产反查：龙血木】" in island_specialty
        island_auto_specialty = await star.planet_search_island(event, query="龙血木", mode="auto")
        assert "【星屿特产反查：龙血木】" in island_auto_specialty
        island_list = await star.planet_search_island(event, query="", mode="list")
        assert "【星海地图 · " in island_list
        island_empty = await star.planet_search_island(event, query="", mode="auto")
        assert "用法：p星屿 <岛屿名>" in island_empty
        island_miss = await star.planet_search_island(event, query="不存在", mode="auto")
        assert "未找到与「不存在」匹配的星屿或特产。" in island_miss
        island_bad_mode = await star.planet_search_island(event, query="", mode="bogus")
        assert "不支持的星屿查询模式" in island_bad_mode

        guide = await star.planet_query_guide(event, query="第1天")
        assert "【公测第 1 天开荒清单】" in guide and "任务：" in guide
        guide_miss = await star.planet_query_guide(event, query="不存在")
        assert "未找到与「不存在」相关的开荒攻略。" in guide_miss

        veg = await star.planet_query_veg_price(event, crop="番茄", page=1)
        assert "【菜价 · 番茄】" in veg
        assert "· 番茄 · 120" in veg
        veg_bad_page = await star.planet_query_veg_price(event, crop="", page="bad")
        assert "【今日菜价】" in veg_bad_page

        shop = await star.planet_query_shop(event, keyword="竹笋", mode="dedup")
        assert "【格连商店 · 竹笋】" in shop
        shop_detail = await star.planet_query_shop(event, keyword="", mode="detail")
        assert "【格连商店 · 详细（未去重）】" in shop_detail
        habitat = await star.planet_query_shop(event, mode="habitat")
        assert "小栖息地商品汇总：" in habitat and "小栖地木桌  HAB12345" in habitat
        shop_bad_mode = await star.planet_query_shop(event, mode="bogus")
        assert "不支持的商店查询模式" in shop_bad_mode

        trade = await star.planet_query_trade(event, kind="寄售")
        assert "【星光小站 · 寄售】" in trade and "笋 ×10" in trade
        trade_wanted = await star.planet_query_trade(event, kind="求购")
        assert "【星光小站 · 求购】" in trade_wanted and "树胶 ×5" in trade_wanted
        trade_bad = await star.planet_query_trade(event, kind="bogus")
        assert "不支持的交易类型" in trade_bad

        team = await star.planet_query_community(event, topic="team")
        assert "【联机组队】" in team
        ranking = await star.planet_query_community(event, topic="ranking", query="草鱼")
        assert "【草鱼 · 巨物排行榜】" in ranking
        activity = await star.planet_query_community(event, topic="activity")
        assert "【社区活动】" in activity
        workshop = await star.planet_query_community(event, topic="workshop")
        assert "【谷地工坊】" in workshop
        invites = await star.planet_query_community(event, topic="invites")
        assert "【邀请码互助" in invites
        qa = await star.planet_query_community(event, topic="qa", query="树胶能卖吗")
        assert "【星光小站 · 星谷互助问答】" in qa
        community_empty = await star.planet_query_community(event, topic="")
        assert "请指定要查询的社区主题" in community_empty
        community_bad = await star.planet_query_community(event, topic="bogus")
        assert "不支持的社区查询主题「bogus」" in community_bad

        codes = await star.planet_query_codes(event)
        assert "【星布谷地有效兑换码】" in codes
        assert "XBGD1204" in codes
        assert "HANVT5WDAL86" in codes
        assert "EXPIRED_HOLYFOX" not in codes

        news = await star.planet_query_news(event, kind="official")
        assert "【米游社星布谷地资讯（米游社星布谷地版区）】" in news
        assert "星布谷地官方公告测试" in news
        news_bad = await star.planet_query_news(event, kind="bogus")
        assert "不支持的资讯分类「bogus」" in news_bad
        news_bad_type = await star.planet_query_news(event, kind=None)
        assert "参数 kind 格式无效" in news_bad_type

        # All allowed calls returned text (never the disallowed empty CallToolResult).
        results = [codex, codex_list, recipe_detail, flower, neighbor, island, guide, veg, shop, trade, team, codes, news]
        assert all(isinstance(item, str) and item for item in results)
        assert all(not isinstance(item, CallToolResult) for item in results)

        # News with no items gives a friendly message.
        star.source_manager.miyoushe_adapter._news_cache.clear()
        star.source_manager.miyoushe_adapter.backoff.reset()
        state["fail_bbs"] = True
        news_empty = await star.planet_query_news(event, kind="official")
        assert news_empty == "当前暂无最新米游社资讯或上游接口暂不可用。"
        state["fail_bbs"] = False

    asyncio.run(scenario())


def test_llm_visual_tools_send_card_or_fall_back_to_text(
    astrbot_env: AstrBotEnv, tmp_path: Path
) -> None:
    async def scenario() -> None:
        At = astrbot_env.modules["astrbot.api.message_components"].At
        Plain = astrbot_env.modules["astrbot.api.message_components"].Plain
        Image = astrbot_env.modules["astrbot.api.message_components"].Image
        star = astrbot_env.make_planet_star(
            tmp_path,
            {
                "llm_tools_send_card": True,
                "render_enabled": True,
                "render_backend": "astrbot",
            },
        )

        async def ok_render(tmpl: str, data: dict[str, Any], html_render_fn: Any) -> str:
            return "https://img.test/card.jpg"

        star.renderer.render_to_image = ok_render
        event = astrbot_env.make_event("查草鱼", components=[At("999000"), Plain("查草鱼")])
        result = await star.planet_search_codex(event, query="草鱼")
        assert isinstance(result, str)
        assert result.startswith("已直接发送《星布谷地》图鉴卡片「草鱼」")
        assert "请只简短自然地回应一句即可" in result
        assert len(event.sent) == 1
        assert isinstance(list(event.sent[0])[0], Image)
        assert list(event.sent[0])[0].url == "https://img.test/card.jpg"

        failing_event = astrbot_env.make_event(
            "查草鱼",
            components=[At("999000"), Plain("查草鱼")],
            send_fail_times=1,
        )
        fallback = await star.planet_search_codex(failing_event, query="草鱼")
        assert isinstance(fallback, str)
        assert "【图鉴 · 草鱼】" in fallback
        assert failing_event.sent == []

        # When card sending is disabled globally, tools return text without trying to render.
        text_only = astrbot_env.make_planet_star(
            tmp_path / "text_only",
            {"llm_tools_send_card": False, "render_enabled": True, "render_backend": "astrbot"},
        )
        render_calls = {"count": 0}

        async def should_not_render(tmpl: str, data: dict[str, Any], html_render_fn: Any) -> str:
            render_calls["count"] += 1
            return "https://img.test/unused.jpg"

        text_only.renderer.render_to_image = should_not_render
        event2 = astrbot_env.make_event("查草鱼", components=[At("999000"), Plain("查草鱼")])
        text_result = await text_only.planet_search_codex(event2, query="草鱼")
        assert "【图鉴 · 草鱼】" in text_result
        assert render_calls["count"] == 0
        assert event2.sent == []

    asyncio.run(scenario())


def test_on_planet_message_command_delivery_and_scope(
    astrbot_env: AstrBotEnv, tmp_path: Path
) -> None:
    async def scenario() -> None:
        At = astrbot_env.modules["astrbot.api.message_components"].At
        Plain = astrbot_env.modules["astrbot.api.message_components"].Plain
        star = astrbot_env.make_planet_star(
            tmp_path,
            {"render_enabled": False, "enable_account_binding": False},
        )
        event = astrbot_env.make_event("p图鉴 草鱼")
        await star.on_planet_message(event)
        assert event.stopped is True
        assert event.sent_llm_flags == [True]
        assert len(event.sent) == 1
        chain = list(event.sent[0])
        assert len(chain) == 1
        assert isinstance(chain[0], Plain)
        assert "【草鱼】" in chain[0].text

        unknown = astrbot_env.make_event("p不存在的命令")
        await star.on_planet_message(unknown)
        assert unknown.stopped is False
        assert unknown.sent == []

        restricted = astrbot_env.make_planet_star(
            tmp_path / "restricted", {"enabled_groups": ["999"], "render_enabled": False}
        )
        blocked = astrbot_env.make_event("p图鉴 草鱼")
        await restricted.on_planet_message(blocked)
        assert blocked.stopped is False
        assert blocked.sent == []

        # Credential commands are intercepted before entering the LLM pipeline.
        credential = astrbot_env.make_event("p绑定ck ltuid_v2=378227988; cookie_token_v2=abc")
        await star.on_planet_message(credential)
        assert credential.stopped is True
        assert credential.sent_llm_flags == [True]
        assert "米游社个人账号功能当前未开启" in list(credential.sent[0])[0].text

        # A conflicting host command filter does not swallow credential interception.
        CommandFilter = astrbot_env.modules["astrbot.core.star.filter.command"].CommandFilter
        conflict_event = astrbot_env.make_event(
            "p绑定ck ltuid_v2=378227988; cookie_token_v2=abc",
            extra={"activated_handlers": [type("Handler", (), {"event_filters": [CommandFilter()]})()]},
        )
        await star.on_planet_message(conflict_event)
        assert conflict_event.stopped is True
        assert "米游社个人账号功能当前未开启" in list(conflict_event.sent[0])[0].text

        # Regular commands yield to conflicting explicit CommandFilters.
        normal_conflict = astrbot_env.make_event(
            "p图鉴 草鱼",
            extra={"activated_handlers": [type("Handler", (), {"event_filters": [CommandFilter()]})()]},
        )
        await star.on_planet_message(normal_conflict)
        assert normal_conflict.stopped is False
        assert normal_conflict.sent == []

        # Dropped top-level @bot segment is recovered for normal replies, and blocks credentials.
        dropped = astrbot_env.make_event(
            "草鱼",
            components=[Plain("草鱼")],
            raw_message={"message": [{"type": "at", "data": {"qq": "999000"}}]},
        )
        await star.on_planet_message(dropped)
        assert dropped.is_at_or_wake_command is True
        assert dropped.is_wake is True
        assert dropped.stopped is False

        dropped_credential = astrbot_env.make_event(
            "cookie_token_v2=secret",
            components=[Plain("cookie_token_v2=secret")],
            raw_message={"message": [{"type": "at", "data": {"qq": "999000"}}]},
        )
        await star.on_planet_message(dropped_credential)
        assert dropped_credential.stopped is True
        assert "检测到消息中包含疑似 Cookie 或认证凭据" in list(dropped_credential.sent[0])[0].text

        # Addressed normal message without dropped @ is left untouched (not a command).
        added = astrbot_env.make_event("草鱼", components=[At("999000"), Plain("草鱼")])
        await star.on_planet_message(added)
        assert added.stopped is False
        assert added.sent == []

    asyncio.run(scenario())


def test_main_one_click_redeem_card_render_fallback_and_gating(
    astrbot_env: AstrBotEnv, tmp_path: Path
) -> None:
    async def scenario() -> None:
        Plain = astrbot_env.modules["astrbot.api.message_components"].Plain
        Image = astrbot_env.modules["astrbot.api.message_components"].Image

        class FakeMys:
            def __init__(self) -> None:
                self.calls: list[str] = []

            async def redeem_all_codes(self, user_id: str) -> dict[str, Any]:
                self.calls.append(user_id)
                return {
                    "ok": True,
                    "text": "【星布谷地 · 一键兑换结果】\n成功 1 · 已使用 0 · 失败 0",
                    "template_data": {
                        "enTitle": "BATCH REDEEM",
                        "title": "星布谷地 · 一键兑换结果",
                        "subtitle": "云果 · UID 100193020 (国服) · 成功 1/1 · 已使用 0 · 失败 0",
                        "sourceLabel": "米游社 apicdkey",
                        "sections": [
                            {
                                "title": "兑换明细",
                                "badge": "成功 1 个",
                                "badgeType": "mint",
                                "rows": [
                                    {"label": "✅ XBGD1204", "value": "兑换成功（奇物海哨*10）· 兑换成功"}
                                ],
                            }
                        ],
                        "notice": "",
                    },
                }

        # Default gate: enable_mys_account_commands=False ignores 一键兑换 entirely.
        disabled_star = astrbot_env.make_planet_star(tmp_path / "disabled", {})
        disabled_mys = FakeMys()
        disabled_star.router.mys_account = disabled_mys
        disabled_event = astrbot_env.make_event("p一键兑换")
        await disabled_star.on_planet_message(disabled_event)
        assert disabled_event.stopped is False
        assert disabled_event.sent == []
        assert disabled_mys.calls == []

        # Enabled + render disabled: card message falls back to its plain text.
        fallback_star = astrbot_env.make_planet_star(
            tmp_path / "fallback",
            {"enable_mys_account_commands": True, "render_enabled": False},
        )
        fallback_mys = FakeMys()
        fallback_star.router.mys_account = fallback_mys
        fallback_event = astrbot_env.make_event("p一键兑换")
        await fallback_star.on_planet_message(fallback_event)
        assert fallback_event.stopped is True
        assert fallback_event.sent_llm_flags == [True]
        assert len(fallback_event.sent) == 1
        fallback_chain = list(fallback_event.sent[0])
        assert len(fallback_chain) == 1
        assert isinstance(fallback_chain[0], Plain)
        assert fallback_chain[0].text == (
            "【星布谷地 · 一键兑换结果】\n成功 1 · 已使用 0 · 失败 0"
        )
        assert fallback_mys.calls == ["100001"]

        # Enabled + renderer failure: still falls back to plain text.
        failed_render_star = astrbot_env.make_planet_star(
            tmp_path / "render_failed",
            {"enable_mys_account_commands": True, "render_enabled": True, "render_backend": "astrbot"},
        )
        failed_render_star.router.mys_account = FakeMys()

        async def fail_render(tmpl: str, data: dict[str, Any], html_render_fn: Any) -> None:
            return None

        failed_render_star.renderer.render_to_image = fail_render
        failed_event = astrbot_env.make_event("p一键兑换")
        await failed_render_star.on_planet_message(failed_event)
        assert failed_event.stopped is True
        assert len(failed_event.sent) == 1
        assert isinstance(list(failed_event.sent[0])[0], Plain)
        assert "一键兑换结果" in list(failed_event.sent[0])[0].text

        # Enabled + successful render: sends the rendered card image.
        card_star = astrbot_env.make_planet_star(
            tmp_path / "card",
            {"enable_mys_account_commands": True, "render_enabled": True, "render_backend": "astrbot"},
        )
        card_mys = FakeMys()
        card_star.router.mys_account = card_mys

        async def ok_render(tmpl: str, data: dict[str, Any], html_render_fn: Any) -> str:
            return "https://img.test/redeem.jpg"

        card_star.renderer.render_to_image = ok_render
        card_event = astrbot_env.make_event("p一键兑换")
        await card_star.on_planet_message(card_event)
        assert card_event.stopped is True
        assert len(card_event.sent) == 1
        card_comp = list(card_event.sent[0])[0]
        assert isinstance(card_comp, Image)
        assert card_comp.url == "https://img.test/redeem.jpg"
        assert card_mys.calls == ["100001"]

    asyncio.run(scenario())
