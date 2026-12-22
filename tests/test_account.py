"""Account binding service, optional game name behavior, and router gate tests."""

from __future__ import annotations

import asyncio
from typing import Any

from planet.config import PluginConfig
from planet.handlers.router import PlanetRouter
from planet.help_registry import build_help_modules, find_help_module
from planet.models.types import BindAccount
from planet.services.account import AccountService
from planet.storage import JsonStore
from tests.support import make_ctx


def _router(config: PluginConfig, loader: Any, accounts: AccountService) -> PlanetRouter:
    return PlanetRouter(config, loader, accounts, None, None, None, None)  # type: ignore[arg-type]


def _route(router: PlanetRouter, text: str, **ctx_overrides: Any) -> Any:
    ctx = make_ctx(raw_message=text, original_message=text, **ctx_overrides)
    return asyncio.run(router.route(ctx))


def test_account_service_bind_update_switch_list_unbind(store: JsonStore) -> None:
    svc = AccountService(store)
    assert svc.get_active("100001") is None
    assert svc.list_bindings("100001") == ("", [])

    account, total, existed = svc.upsert_binding(
        "100001", game_name="云果", uid="1000001", star_code="ab12cd34", nickname="QQ昵称"
    )
    assert account.game_name == "云果"
    assert account.uid == "1000001"
    assert account.star_code == "AB12CD34"
    assert account.nickname == "QQ昵称"
    assert (total, existed) == (1, False)
    raw = store.read_json("bind.json")
    assert raw["100001"]["active"] == "1000001"
    assert raw["100001"]["bindings"]["1000001"]["gameName"] == "云果"
    assert raw["100001"]["bindings"]["1000001"]["starCode"] == "AB12CD34"
    active = svc.get_active("100001")
    assert active == account

    # Updating the same UID preserves the previous game name and empty fields.
    updated, total, existed = svc.upsert_binding(
        "100001", game_name="", uid="1000001", star_code="", nickname=""
    )
    assert (total, existed) == (1, True)
    assert updated.game_name == "云果"
    assert updated.star_code == "AB12CD34"
    assert updated.nickname == "QQ昵称"
    assert updated.bound_at == account.bound_at

    updated2, _, _ = svc.upsert_binding(
        "100001", game_name="云果", uid="1000001", star_code="xy98zw76", nickname="新昵称"
    )
    assert updated2.star_code == "XY98ZW76"
    assert updated2.nickname == "新昵称"
    assert updated2.uid == "1000001"

    # Second binding becomes active; set_active=False only adds to the list.
    second, total, existed = svc.upsert_binding(
        "100001", game_name="绵朵莉", uid="1000002", star_code="STAR2222", set_active=False
    )
    assert (total, existed) == (2, False)
    assert svc.get_active("100001").uid == "1000001"
    assert second.uid == "1000002"
    active_uid, accounts = svc.list_bindings("100001")
    assert active_uid == "1000001"
    assert {a.uid for a in accounts} == {"1000001", "1000002"}

    ok, message, switched = svc.switch_active("100001", "1000002")
    assert ok is True and switched is not None and switched.uid == "1000002"
    assert "已切换到「绵朵莉 · UID 1000002」" in message
    assert svc.get_active("100001").uid == "1000002"

    ok, message, switched = svc.switch_active("100001", "9999999")
    assert ok is False and switched is None
    assert "你未绑定 UID 9999999" in message
    ok, message, _ = svc.switch_active("nobody", "1000001")
    assert ok is False and "你还没有绑定任何账号" in message

    ok, message = svc.unbind("100001", "1000002")
    assert ok is True
    assert "已解绑「绵朵莉 · UID 1000002」" in message
    assert "当前账号：1000001" in message
    assert svc.get_active("100001").uid == "1000001"

    ok, message = svc.unbind("100001", "nope")
    assert ok is False and "未找到 UID nope" in message
    ok, message = svc.unbind("100001")
    assert ok is True and "已解绑「云果 · UID 1000001」" in message and "已无绑定账号" in message
    assert svc.get_entry("100001") is None
    ok, message = svc.unbind("100001")
    assert ok is False and "你当前没有绑定任何账号" in message


def test_empty_game_name_label_and_publish_identity_priority(store: JsonStore) -> None:
    svc = AccountService(store)
    bare = BindAccount(game_name="", uid="1000001", star_code="AB12CD34", nickname="")
    publish = AccountService.with_publish_identity(bare, current_name="当前群名片")
    assert publish.game_name == "当前群名片"
    assert publish.nickname == "当前群名片"
    assert bare.game_name == ""

    saved = BindAccount(game_name="", uid="1000001", star_code="AB12CD34", nickname="保存昵称")
    publish = AccountService.with_publish_identity(saved, current_name="当前群名片")
    assert publish.game_name == "保存昵称"
    assert publish.nickname == "保存昵称"

    named = BindAccount(game_name="本地游戏名", uid="1000001", star_code="AB12CD34", nickname="保存昵称")
    publish = AccountService.with_publish_identity(named, current_name="当前群名片")
    assert publish.game_name == "本地游戏名"
    assert publish.nickname == "保存昵称"

    fallback = AccountService.with_publish_identity(bare, current_name="  ")
    assert fallback.game_name == "UID 1000001"
    assert fallback.nickname == ""

    ok, message, switched = svc.switch_active("nope", "1")
    assert ok is False and switched is None
    assert "没有绑定任何账号" in message


def test_bind_account_from_dict_never_aliases_empty_game_name_to_nickname() -> None:
    empty = BindAccount.from_dict(
        {
            "gameName": "",
            "uid": " 1000001 ",
            "nickname": "旧群名片",
            "starCode": "ab12cd34",
            "level": "3",
        }
    )
    assert empty.game_name == ""
    assert empty.nickname == "旧群名片"
    assert empty.uid == "1000001"
    assert empty.star_code == "AB12CD34"
    assert empty.level == 3

    snake = BindAccount.from_dict({"game_name": " 云果 ", "uid": "1000002"})
    assert snake.game_name == "云果"
    assert snake.uid == "1000002"

    nickname_only = BindAccount.from_dict({"nickname": "只有昵称", "uid": "1000003"})
    assert nickname_only.game_name == ""
    assert nickname_only.nickname == "只有昵称"

    roundtrip_raw = BindAccount(game_name="", uid="1000004", star_code="AB12", nickname="n").to_dict()
    assert roundtrip_raw["gameName"] == ""
    assert BindAccount.from_dict(roundtrip_raw).game_name == ""


def test_legacy_bind_json_migration_does_not_alias_empty_game_name_to_nickname(store: JsonStore) -> None:
    store.write_json(
        "bind.json",
        {
            "111111": {
                "gameName": "",
                "uid": "1000001",
                "starCode": "ab12cd34",
                "nickname": "旧群名片",
                "boundAt": "2026-12-01T00:00:00+00:00",
                "updatedAt": "2026-12-02T00:00:00+00:00",
            },
            "222222": {
                "uid": "",
                "starCode": "star9999",
                "nickname": "只有星空码",
            },
            "333333": {"gameName": "空记录"},
            "444444": "not-a-dict",
        },
    )
    svc = AccountService(store)
    migrated = svc._load_bind_raw()
    assert set(migrated) == {"111111", "222222"}
    entry = migrated["111111"]
    assert entry["active"] == "1000001"
    assert set(entry["bindings"]) == {"1000001"}
    binding = entry["bindings"]["1000001"]
    assert binding["gameName"] == ""
    assert binding["nickname"] == "旧群名片"
    assert binding["starCode"] == "AB12CD34"

    active = svc.get_active("111111")
    assert active is not None
    assert active.game_name == ""
    assert active.nickname == "旧群名片"
    # Publishing identity still resolves nickname before UID without mutating storage.
    publish = svc.with_publish_identity(active, current_name="群名片")
    assert publish.game_name == "旧群名片"
    assert svc.get_active("111111").game_name == ""

    star_only = svc._load_bind_raw()["222222"]
    assert star_only["active"] == "star_STAR9999"
    assert star_only["bindings"]["star_STAR9999"]["uid"] == ""
    assert star_only["bindings"]["star_STAR9999"]["starCode"] == "STAR9999"
    assert svc.get_active("222222").uid == ""

    # Saving a migrated user writes the normalized schema.
    svc.upsert_binding("111111", game_name="", uid="1000001", star_code="STAR0001")
    saved = store.read_json("bind.json")
    assert saved["111111"]["bindings"]["1000001"]["gameName"] == ""
    assert saved["111111"]["bindings"]["1000001"]["starCode"] == "STAR0001"
    assert "444444" not in saved


def test_mys_credentials_storage_is_isolated_and_used_cdkeys_normalized(store: JsonStore) -> None:
    svc = AccountService(store)
    assert svc.get_mys_bind("100001") is None
    assert svc.clear_mys_bind("100001") is False

    item = svc.set_mys_bind(
        "100001",
        cookie="ltuid=123456; cookie_token=secret",
        mys_uid="123456",
        region="prod_gf_cn",
        level=12,
        device_id="dev-1",
    )
    assert item.mys_uid == "123456"
    assert item.cookie.endswith("secret")
    assert store.resolve("bind.json").exists() is False
    assert store.resolve("mys_credentials.json").is_file()
    loaded = svc.get_mys_bind("100001")
    assert loaded is not None
    assert loaded.cookie == item.cookie
    assert loaded.region == "prod_gf_cn"
    assert loaded.level == 12
    assert loaded.device_id == "dev-1"

    # Updating with blank optional fields preserves the previous values.
    updated = svc.set_mys_bind("100001", cookie="ltuid=123456; cookie_token=new", mys_uid="123456")
    assert updated.region == "prod_gf_cn"
    assert updated.level == 12
    assert updated.device_id == "dev-1"
    assert updated.cookie.endswith("new")

    assert svc.clear_mys_bind("100001") is True
    assert svc.get_mys_bind("100001") is None

    assert svc.get_used_cdkeys("") == set()
    assert svc.get_used_cdkeys("1000001") == set()
    svc.save_used_cdkeys("", {"ABC"})
    assert store.resolve("mys_used_cdkeys.json").exists() is False
    svc.save_used_cdkeys("1000001", {" ab12cd34 ", "AB12CD34", "cd34"})
    assert svc.get_used_cdkeys("1000001") == {"AB12CD34", "CD34"}
    svc.save_used_cdkeys("1000001", {"NEW1"})
    assert svc.get_used_cdkeys("1000001") == {"NEW1"}
    store.write_json("mys_used_cdkeys.json", {"1000001": "bad"})
    assert svc.get_used_cdkeys("1000001") == set()
    store.write_json("mys_used_cdkeys.json", [])
    assert svc.get_used_cdkeys("1000001") == set()


def test_router_account_binding_commands_disabled_by_default(
    config: PluginConfig, loader: Any, store: JsonStore
) -> None:
    accounts = AccountService(store)
    router = _router(config, loader, accounts)
    for text in (
        "p绑定 云果 1000001 ab12cd34",
        "p绑定 1000001 ab12cd34",
        "p更新 云果 1000001 ab12cd34",
        "p切换 1000001",
        "p我的",
        "p绑定信息",
        "p解绑 1000001",
        "p解绑",
    ):
        assert _route(router, text) is None, text
    assert store.resolve("bind.json").exists() is False
    assert config.enable_account_binding is False


def test_help_hides_account_and_mys_modules_by_default(config: PluginConfig, loader: Any, store: JsonStore) -> None:
    router = _router(config, loader, AccountService(store))
    default_modules = build_help_modules()
    default_ids = [m.id for m in default_modules]
    assert "account" not in default_ids
    assert "mys" not in default_ids
    assert all("个人账号" not in m.title for m in default_modules)
    assert all("米游社查询" not in m.title for m in default_modules)
    assert find_help_module("个人账号") is None
    assert find_help_module("米游社查询") is None

    result = _route(router, "p帮助")
    assert result is not None and result.handled
    assert result.messages[0].template == "help.html"
    payload = result.messages[0].template_data
    titles = [module["title"] for module in payload["helpData"]]
    assert "个人账号" not in titles
    assert "米游社查询" not in titles
    assert {"星谷图鉴", "星谷交易", "星谷社区"}.issubset(set(titles))
    assert "非官方" in result.messages[0].text
    assert "p绑定" not in result.messages[0].text

    binding_config = PluginConfig.from_mapping({"enable_account_binding": True, "enable_mys_account_commands": True})
    enabled = build_help_modules(include_account_binding=True, include_mys_account=True)
    titles_enabled = [m.title for m in enabled]
    assert "个人账号" in titles_enabled and "米游社查询" in titles_enabled
    enabled_router = _router(binding_config, loader, AccountService(store))
    enabled_result = _route(enabled_router, "p帮助")
    payload_enabled = enabled_result.messages[0].template_data
    modules = {module["id"]: module for module in payload_enabled["helpData"]}
    assert "account" in modules and "mys" in modules
    account_commands = [cmd for item in modules["account"]["items"] for cmd in item["commands"]]
    assert "绑定 [游戏名] <UID> <星空码>" in account_commands
    assert "更新 [游戏名] <UID> <星空码>" in account_commands
    community_titles = [item["title"] for item in modules["community"]["items"]]
    assert "兑换码使用" in community_titles
    # Group-scoped write commands appear only when account binding is enabled.
    trade_items = {item["title"]: item for item in modules["trade"]["items"]}
    assert any("菜价 发布" in cmd for cmd in trade_items["今日菜价"]["commands"])


def test_router_bind_optional_game_name_update_switch_my_unbind(
    make_config: Any, loader: Any, store: JsonStore
) -> None:
    config = make_config(enable_account_binding=True)
    accounts = AccountService(store)
    router = _router(config, loader, accounts)

    bind = _route(router, "p绑定 云果 1000001 ab12cd34")
    assert bind is not None and bind.messages[0].template == "card.html"
    payload = bind.messages[0].template_data
    assert payload["title"] == "账号绑定成功"
    assert payload["subtitle"] == "云果 · UID 1000001"
    rows = {row["label"]: row["value"] for row in payload["sections"][0]["rows"]}
    assert rows == {
        "游戏名": "云果",
        "游戏 UID": "1000001",
        "星空码": "AB12CD34",
        "当前账号": "1000001（共 1 个）",
    }
    assert "绑定成功" in bind.messages[0].text

    # 2-segment bind omits game name: displayed as UID and empty stored gameName.
    bind2 = _route(router, "p绑定 100000002 STAR0002")
    assert bind2 is not None
    assert bind2.messages[0].template_data["subtitle"] == "UID 100000002"
    assert accounts.get_active("100001").game_name == ""
    assert accounts.get_active("100001").uid == "100000002"

    # 3-segment update preserves a multi-token game name; omitted game name keeps previous.
    upd = _route(router, "p更新 云 果 100000002 STAR0003")
    assert upd is not None
    assert upd.messages[0].template_data["subtitle"] == "云 果 · UID 100000002"
    assert accounts.get_active("100001").game_name == "云 果"
    upd2 = _route(router, "p更新 100000002 star0004")
    assert upd2 is not None
    assert upd2.messages[0].template_data["subtitle"] == "云 果 · UID 100000002"
    assert accounts.get_active("100001").game_name == "云 果"
    assert accounts.get_active("100001").star_code == "STAR0004"

    # Updating a never-bound UID is labelled as a new bind.
    upd_new = _route(router, "p更新 新号 100000003 STAR0005")
    assert upd_new is not None
    assert upd_new.messages[0].template_data["title"] == "账号绑定成功"
    assert accounts.get_entry("100001")["active"] == "100000003"

    switch = _route(router, "p切换 100000002")
    assert switch is not None
    assert "已切换到「云 果 · UID 100000002」" in switch.messages[0].text
    assert accounts.get_active("100001").uid == "100000002"

    myinfo = _route(router, "p我的")
    assert myinfo is not None and myinfo.messages[0].template == "card.html"
    assert myinfo.messages[0].template_data["title"] == "我的账号信息"
    labels = [row["label"] for row in myinfo.messages[0].template_data["sections"][0]["rows"]]
    assert "★ 云 果 · UID 100000002" in labels
    assert "p切换 <UID>" in myinfo.messages[0].text

    # Querying another user's bindings respects `query_others`.
    other_ctx = make_ctx(user_id="200002", raw_message="p我的", original_message="p我的", at_user_ids=["100001"])
    other = asyncio.run(router.route(other_ctx))
    assert other is not None
    assert other.messages[0].template_data["title"] == "星友账号信息"
    assert other.messages[0].template_data["subtitle"] == "云 果 · UID 100000002"
    assert "p切换" not in other.messages[0].text

    quiet_router = _router(make_config(enable_account_binding=True, query_others=False), loader, accounts)
    blocked = asyncio.run(
        quiet_router.route(
            make_ctx(user_id="200002", raw_message="p我的", original_message="p我的", at_user_ids=["100001"])
        )
    )
    assert blocked is not None
    assert "当前配置已关闭查询他人信息" in blocked.messages[0].text

    unbind = _route(router, "p解绑 100000002")
    assert unbind is not None
    assert "已解绑「云 果 · UID 100000002」" in unbind.messages[0].text
    assert accounts.get_active("100001").uid == "1000001"
    unbind_default = _route(router, "p解绑")
    assert unbind_default is not None and "已解绑" in unbind_default.messages[0].text
    assert accounts.get_active("100001").uid == "100000003"
    unbind_last = _route(router, "p解绑 100000003")
    assert unbind_last is not None and "已无绑定账号" in unbind_last.messages[0].text
    assert accounts.get_entry("100001") is None

    # Incomplete / malformed commands are ignored rather than binding anything.
    for text in ("p绑定", "p更新", "p绑定 100000001", "p绑定 100000001 abc", "p绑定 云果 12345 AB12CD34"):
        assert _route(router, text) is None, text


def test_router_help_account_binding_module_focus(make_config: Any, loader: Any, store: JsonStore) -> None:
    config = make_config(enable_account_binding=True)
    router = _router(config, loader, AccountService(store))
    result = _route(router, "p帮助 个人账号")
    assert result is not None
    payload = result.messages[0].template_data
    assert payload["title"] == "个人账号 · 模块帮助"
    assert [module["id"] for module in payload["helpData"]] == ["account"]
    assert "p绑定 [游戏名] <UID> <星空码>" in result.messages[0].text

    missing = _route(router, "p帮助 不存在的模块")
    assert missing is not None
    assert "未找到模块「不存在的模块」" in missing.messages[0].text


def test_router_account_binding_never_persists_credentials(
    make_config: Any, loader: Any, store: JsonStore
) -> None:
    config = make_config(enable_account_binding=True)
    accounts = AccountService(store)
    router = _router(config, loader, accounts)
    result = _route(router, "p绑定ck ltuid_v2=378227988; cookie_token_v2=secret")
    assert result is not None
    assert "已拦截" in result.messages[0].text
    assert "未开启" in result.messages[0].text
    assert store.resolve("bind.json").exists() is False
    assert store.resolve("mys_credentials.json").exists() is False

    result2 = _route(router, "p绑定 ltuid_v2=378227988 1000001 AB12CD34")
    assert result2 is not None
    assert "已拦截" in result2.messages[0].text
    assert store.resolve("bind.json").exists() is False
    assert accounts.get_active("100001") is None
