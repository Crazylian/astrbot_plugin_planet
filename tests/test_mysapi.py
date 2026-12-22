"""Miyoushe API client, adapter, account service, and credential command gate tests."""

from __future__ import annotations

import asyncio
import hashlib
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from urllib.parse import parse_qsl, urlsplit

import pytest

from planet.config import PluginConfig
from planet.handlers.router import PlanetRouter
from planet.models.types import NewsItem, RedeemCode, SourceConfig
from planet.mysapi import (
    HYG_GAME_BIZ_CN,
    HYG_GAME_BIZ_OS,
    HYG_SERVER_CN,
    HYG_SIGN_ACT_ID,
    HYG_SIGN_ACT_ID_OS,
    MysError,
    MysHygApi,
)
from planet.mysapi.constants import (
    DS_SALT_CN,
    DS_SALT_OS,
    DS_SALT_WEB,
    HYG_BBS_FORUM_MARKET,
    HYG_BBS_FORUM_OFFICIAL,
    HYG_BBS_GIDS,
)
from planet.mysapi.tool import HygApiTool
from planet.services.account import AccountService
from planet.services.mys_account import (
    MysAccountService,
    classify_redeem_error,
    is_code_compatible_with_server,
)
from planet.sources.adapters.miyoushe import (
    DefaultMockMiyousheClient,
    HygMiyousheClient,
    MiyousheAdapter,
    _clean_summary,
    _parse_ts_iso,
    is_valid_timestamp_window,
)
from planet.sources.base import NewsQueryOptions
from planet.storage import JsonStore
from tests.support import make_ctx, make_source_ctx


def _md5(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


def test_region_inference_and_ltuid_extraction() -> None:
    for uid in ("1000001", "100193020", "80000001"):
        api = MysHygApi(uid, "ltuid_v2=123456; cookie_token_v2=abc")
        assert api.server == HYG_SERVER_CN
        assert api.game_biz == HYG_GAME_BIZ_CN
    assert MysHygApi.get_ltuid("ltuid_v2=123456; cookie_token_v2=abc") == "123456"
    assert MysHygApi.get_ltuid("ltuid=999; cookie_token=abc") == "999"
    assert MysHygApi.get_ltuid("stuid=555; account_id=777") == "555"
    assert MysHygApi.get_ltuid("account_id_v2=888; ltuid_v2=111") == "888"
    assert MysHygApi.get_ltuid("") == ""
    assert MysHygApi.get_ltuid("cookie_token_v2=abc") == ""

    for uid, server in (
        (600000001, "prod_official_us"),
        ("700000001", "prod_official_eu"),
        ("800000001", "prod_official_asia"),
        ("900000001", "prod_official_cht"),
        ("1000000001", "prod_gf_us"),
        ("1500000001", "prod_gf_eu"),
        ("1300000001", "prod_gf_jp"),
        ("1700000001", "prod_gf_sg"),
    ):
        api = MysHygApi(uid)
        assert api.server == server
        assert api.game_biz == HYG_GAME_BIZ_OS

    explicit = MysHygApi("800000001", "", server=HYG_SERVER_CN)
    assert explicit.server == HYG_SERVER_CN
    assert explicit.game_biz == HYG_GAME_BIZ_CN


def test_ds_signatures_match_reference_hashes() -> None:
    cn = MysHygApi("1000001", "ltuid_v2=1")
    expected_cn = _md5(f"salt={DS_SALT_CN}&t=1700000000&r=123456&b=body&q=q=1")
    assert cn.get_ds("q=1", "body", timestamp=1700000000, rand_int=123456) == (
        f"1700000000,123456,{expected_cn}"
    )
    assert cn.get_ds().split(",")[0].isdigit()
    assert len(cn.get_ds().split(",")) == 3
    assert len(cn.get_ds().split(",")[2]) == 32

    os_api = MysHygApi("1300000001", "ltuid=1")
    expected_os = _md5(f"salt={DS_SALT_OS}&t=1700000000&r=123456&b=body&q=q=1")
    assert os_api.get_ds("q=1", "body", timestamp=1700000000, rand_int=123456) == (
        f"1700000000,123456,{expected_os}"
    )
    assert expected_os != expected_cn

    expected_web = _md5(f"salt={DS_SALT_WEB}&t=1700000000&r=abc123")
    assert cn.get_ds2(timestamp=1700000000, rand_str="abc123") == f"1700000000,abc123,{expected_web}"
    parts = cn.get_ds2().split(",")
    assert len(parts) == 3 and len(parts[1]) == 6 and len(parts[2]) == 32


def test_get_headers_region_specific_user_agents() -> None:
    cn_headers = MysHygApi("1000001").get_headers("q=1", "")
    assert "miHoYoBBS/2.118.1" in cn_headers["User-Agent"]
    assert cn_headers["Origin"] == "https://act.mihoyo.com"
    assert cn_headers["Referer"] == "https://act.mihoyo.com/"
    assert cn_headers["x-rpc-client_type"] == "2"
    assert "DS" in cn_headers

    os_headers = MysHygApi("1300000001").get_headers()
    assert "miHoYoBBSOversea/4.23.0" in os_headers["User-Agent"]
    assert os_headers["Origin"] == "https://act.hoyolab.com"
    assert os_headers["Referer"] == "https://act.hoyolab.com/"
    assert os_headers["DS"] != cn_headers["DS"]


def test_build_request_urls_headers_and_bodies() -> None:
    cookie = "ltuid_v2=123456; cookie_token_v2=abc"
    api = MysHygApi("1000001", cookie, device="test-device-uuid")
    assert api.build_request("unknownEndpoint") is None

    user_req = api.build_request("hygUser")
    assert user_req is not None
    assert user_req.method == "GET"
    assert user_req.reserved is False
    assert user_req.body is None
    assert "getUserGameRolesByCookie?game_biz=hyg_cn&region=prod_gf_cn&game_uid=1000001" in user_req.url
    assert user_req.headers["DS"]
    assert user_req.headers["x-rpc-device_id"] == "test-device-uuid"
    assert user_req.headers["cookie"] == cookie
    assert user_req.headers["x-rpc-device_model"] == "XQ-BC52"
    assert user_req.headers["x-rpc-device_name"] == "Sony XQ-BC52"
    assert user_req.headers["x-rpc-csm_source"] == "myself"
    assert "Content-Type" not in user_req.headers

    fp_req = api.build_request("getFp")
    assert fp_req is not None
    assert fp_req.method == "POST"
    assert fp_req.url == "https://public-data-api.mihoyo.com/device-fp/api/getFp"
    assert "DS" not in fp_req.headers
    assert fp_req.body is not None
    fp_body = json.loads(fp_req.body)
    assert fp_body["device_id"] == "test-device-uuid"
    assert fp_body["app_name"] == "bbs_cn"
    assert fp_body["platform"] == "2"
    assert fp_body["seed_id"] == fp_body["bbs_device_id"]
    ext_fields = json.loads(fp_body["ext_fields"])
    assert ext_fields["deviceName"] == "XQ-BC52"
    assert ext_fields["manufacturer"] == "Sony"
    assert ext_fields["display"] == "61.2.A.0.472A"
    assert fp_body["seed_time"].isdigit()

    auth_req = api.build_request("hygAuthKey")
    assert auth_req is not None
    assert auth_req.method == "POST"
    assert auth_req.url == "https://api-takumi.mihoyo.com/binding/api/genAuthKey"
    assert auth_req.headers["Host"] == "api-takumi.mihoyo.com"
    assert auth_req.headers["DS"]
    assert json.loads(auth_req.body or "{}") == {
        "auth_appid": "webview_gacha",
        "game_biz": "hyg_cn",
        "game_uid": "1000001",
        "region": "prod_gf_cn",
    }

    note_req = api.build_request("hygNote")
    assert note_req is not None
    assert note_req.reserved is True
    assert note_req.method == "GET"
    assert note_req.url.startswith("https://api-takumi-record.mihoyo.com/event/game_record_hyg/api/hyg/note?")
    assert "role_id=1000001&server=prod_gf_cn" in note_req.url

    card_req = api.build_request("gameRecordCard", {"query": {"uid": "378227988"}})
    assert card_req is not None
    assert card_req.reserved is False
    assert "game_record/app/card/wapi/getGameRecordCard?uid=378227988" in card_req.url
    assert card_req.headers["DS"]

    bbs_req = api.build_request("bbsUserFullInfo", {"query": {"uid": "378227988", "gids": 10}})
    assert bbs_req is not None
    assert bbs_req.headers["Referer"] == "https://www.miyoushe.com/"
    assert bbs_req.headers["Origin"] == "https://www.miyoushe.com"
    assert bbs_req.headers["x-rpc-client_type"] == "4"
    assert "DS" not in bbs_req.headers
    assert "uid=378227988&gids=10" in bbs_req.url

    sign_home = api.build_request("hygSignHome")
    assert sign_home is not None
    assert sign_home.reserved is False
    assert sign_home.method == "GET"
    assert sign_home.headers["x-rpc-signgame"] == "hyg"
    assert sign_home.url == f"https://api-takumi.mihoyo.com/event/luna/home?lang=zh-cn&act_id={HYG_SIGN_ACT_ID}"
    assert "DS" not in sign_home.headers

    sign_info = api.build_request("hygSignInfo")
    assert sign_info is not None
    assert sign_info.reserved is False
    assert sign_info.method == "GET"
    assert sign_info.headers["x-rpc-signgame"] == "hyg"
    assert sign_info.url == (
        f"https://api-takumi.mihoyo.com/event/luna/info?lang=zh-cn&act_id={HYG_SIGN_ACT_ID}"
        "&region=prod_gf_cn&uid=1000001"
    )

    sign_req = api.build_request("hygSign")
    assert sign_req is not None
    assert sign_req.method == "POST"
    assert sign_req.reserved is False
    assert sign_req.headers["x-rpc-signgame"] == "hyg"
    assert sign_req.url == "https://api-takumi.mihoyo.com/event/luna/sign"
    assert json.loads(sign_req.body or "{}") == {
        "act_id": HYG_SIGN_ACT_ID,
        "region": "prod_gf_cn",
        "uid": "1000001",
        "lang": "zh-cn",
    }

    index_req = api.build_request("hygIndex")
    assert index_req is not None and index_req.reserved is False
    assert index_req.url.startswith(
        "https://api-takumi.mihoyo.com/event/game_record_hyg/api/hyg/index?uid=1000001&region=prod_gf_cn"
    )
    basic_req = api.build_request("hygRoleBasicInfo")
    assert basic_req is not None and basic_req.reserved is False
    assert basic_req.url.startswith(
        "https://api-takumi.mihoyo.com/event/game_record_hyg/api/hyg/role/basicInfo?uid=1000001&region=prod_gf_cn"
    )

    cdk_req = api.build_request("hygExchangeCdkey", {"cdkey": "XBGD1204"})
    assert cdk_req is not None
    assert cdk_req.method == "POST"
    assert cdk_req.reserved is False
    assert "DS" not in cdk_req.headers
    assert cdk_req.headers["x-rpc-app_id"] == "bll8iq97cem8"
    assert cdk_req.headers["x-rpc-client_type"] == "5"
    assert cdk_req.headers["x-rpc-game_biz"] == "hyg_cn"
    assert cdk_req.url == "https://hyg-sdk.mihoyo.com/common/apicdkey/api/webExchangeCdkeyRisk"
    assert json.loads(cdk_req.body or "{}") == {
        "cdkey": "XBGD1204",
        "game_biz": "hyg_cn",
        "region": "prod_gf_cn",
        "uid": "1000001",
        "lang": "zh-cn",
    }

    os_api = MysHygApi("1300000001", "ltuid=999")
    os_cdk = os_api.build_request("hygExchangeCdkey", {"cdkey": "PTPL1204"})
    assert os_cdk is not None
    assert os_cdk.method == "POST"
    assert os_cdk.url == "https://hyg-sdk-os.hoyoverse.com/common/apicdkey/api/webExchangeCdkeyRisk"
    assert os_cdk.headers["x-rpc-game_biz"] == "hyg_global"
    assert "x-rpc-app_id" not in os_cdk.headers
    assert json.loads(os_cdk.body or "{}") == {
        "cdkey": "PTPL1204",
        "game_biz": "hyg_global",
        "region": "prod_gf_jp",
        "uid": "1300000001",
        "lang": "zh-cn",
    }
    os_home = os_api.build_request("hygSignHome")
    assert os_home is not None
    assert os_home.url == (
        f"https://sg-act-public-api.hoyolab.com/event/luna/hyg/os/home?lang=zh-cn&act_id={HYG_SIGN_ACT_ID_OS}"
    )
    os_sign = os_api.build_request("hygSign")
    assert os_sign is not None
    assert os_sign.url == "https://sg-act-public-api.hoyolab.com/event/luna/hyg/os/sign"
    assert json.loads(os_sign.body or "{}") == {"act_id": HYG_SIGN_ACT_ID_OS, "lang": "zh-cn"}
    assert os_sign.headers["x-rpc-signgame"] == "hyg"


def test_endpoint_overrides_and_bbs_base_url_override() -> None:
    api = MysHygApi(
        "1000001",
        "ltuid_v2=123456",
        endpoint_overrides={
            "hygNote": {
                "url": "https://api-takumi-record.mihoyo.com/event/hyg_real/note",
                "reserved": False,
            }
        },
    )
    req = api.build_request("hygNote")
    assert req is not None
    assert req.reserved is False
    assert req.url.startswith("https://api-takumi-record.mihoyo.com/event/hyg_real/note?")

    req_override = api.build_request(
        "hygNote",
        {"endpointOverrides": {"hygNote": {"url": "https://example.com/custom/note", "reserved": True}}},
    )
    assert req_override is not None
    assert req_override.reserved is True
    assert req_override.url.startswith("https://example.com/custom/note?")

    custom_bbs = MysHygApi("1000001", bbs_base_url="https://bbs.example.com")
    posts_req = custom_bbs.build_request("bbsForumPosts")
    assert posts_req is not None
    assert posts_req.url.startswith("https://bbs.example.com/post/wapi/getForumPostList?")
    assert "gids=10" in posts_req.url and "forum_id=949" in posts_req.url
    assert "DS" not in posts_req.headers

    tool = HygApiTool("1000001")
    url_map = tool.get_url_map({"productName": "MockPhone", "endpointOverrides": {"custom": {"url": "https://x/y"}}})
    assert "custom" in url_map and url_map["custom"].url == "https://x/y"
    assert {"hygUser", "hygNote", "hygSignHome", "getFp", "hygExchangeCdkey"} <= set(url_map)


def test_check_code_captcha_recovery_and_error_localization() -> None:
    async def scenario() -> None:
        called: list[tuple[Any, str, dict[str, Any]]] = []

        async def captcha_handler(
            res: dict[str, Any], endpoint_type: str, data: dict[str, Any]
        ) -> dict[str, Any]:
            called.append((res, endpoint_type, data))
            return {"retcode": 0, "message": "OK", "data": {"recovered": True}}

        api = MysHygApi("1000001", "ltuid_v2=123456", captcha_handler=captcha_handler)
        recovered = await api.check_code({"retcode": 1034, "message": "Verification required"}, "hygNote", {"a": 1})
        assert recovered["retcode"] == 0
        assert called and called[0][1] == "hygNote" and called[0][2] == {"a": 1}

        async def bad_handler(res: dict[str, Any], endpoint_type: str, data: dict[str, Any]) -> None:
            return None

        api_bad = MysHygApi("1000001", "ltuid_v2=123456", captcha_handler=bad_handler)
        with pytest.raises(MysError) as excinfo:
            await api_bad.check_code({"retcode": 10035, "message": "captcha"}, "hygSign")
        assert excinfo.value.code == 10035
        assert "验证码" in str(excinfo.value)

        cases = [
            ({"retcode": 10102, "message": "Data is not public for the user"}, "数据未公开"),
            ({"retcode": 10102, "message": "other"}, "请先去米游社绑定星布谷地角色"),
            ({"retcode": 10041, "message": "risk"}, "账号异常"),
            ({"retcode": 5003, "message": "risk"}, "账号异常"),
            ({"retcode": 1034, "message": "risk"}, "验证码"),
            ({"retcode": -1071, "message": "expired"}, "Cookie 已失效"),
            ({"retcode": -100, "message": "expired"}, "Cookie 已失效"),
            ({"retcode": 1, "message": "please login"}, "Cookie 已失效"),
            ({"retcode": 1, "message": "请登录"}, "Cookie 已失效"),
            ({"retcode": 999, "message": "boom"}, "米游社接口报错：boom"),
            ({"retcode": 999, "message": "cookie_token=secret"}, "cookie_token=[REDACTED]"),
            ({"retcode": "0", "message": "OK"}, None),
            ({"retcode": "bad", "message": "weird"}, "米游社接口报错：weird"),
        ]
        for payload, expected in cases:
            target = MysHygApi("1000001")
            if expected is None:
                assert await target.check_code(payload, "hygSign") == {"retcode": 0, "message": "OK"}
            else:
                with pytest.raises(MysError) as err:
                    await target.check_code(payload, "hygSign")
                assert expected in str(err.value)
                assert "UID:1000001" in str(err.value)
        with pytest.raises(RuntimeError):
            await MysHygApi("1000001").check_code(None, "hygSign")

    asyncio.run(scenario())


def test_get_data_caching_and_exchange_cdkey_fallback() -> None:
    async def scenario() -> None:
        calls: list[tuple[str, str, dict[str, str], str | None, int]] = []

        async def fetcher(
            url: str, method: str, headers: dict[str, str], body: str | None, timeout: int
        ) -> dict[str, Any]:
            calls.append((url, method, headers, body, timeout))
            if "webExchangeCdkeyRisk" in url:
                raise RuntimeError("network blip")
            if "webExchangeCdkey?" in url:
                return {"retcode": 0, "message": "OK", "data": {"msg": "fallback ok"}}
            return {"retcode": 0, "message": "OK", "data": {"list": []}}

        api = MysHygApi("100193020", "ltuid_v2=378227988; cookie_token_v2=xyz", fetcher=fetcher, timeout_ms=9000)
        res = await api.get_data("hygUser")
        assert res["retcode"] == 0
        assert len(calls) == 1
        assert calls[0][1] == "GET"
        assert calls[0][4] == 9000
        assert "getUserGameRolesByCookie" in calls[0][0]

        cached = await api.get_data("hygUser", cached=True)
        assert cached["retcode"] == 0
        assert len(calls) == 2
        cached_again = await api.get_data("hygUser", cached=True)
        assert cached_again == cached
        assert len(calls) == 2

        with pytest.raises(ValueError):
            await api.get_data("unknownEndpoint")

        ok_api = MysHygApi(
            "100193020",
            "ltuid_v2=378227988; cookie_token_v2=xyz",
            fetcher=lambda *a: _await(
                {"retcode": 0, "message": "OK", "data": {"msg": "兑换成功，请前往游戏内邮箱领取"}}
            ),
        )
        ok_res = await ok_api.exchange_cdkey("XBGD1204")
        assert ok_res["retcode"] == 0
        assert ok_res["data"]["msg"] == "兑换成功，请前往游戏内邮箱领取"

        used_api = MysHygApi(
            "100193020",
            "ltuid_v2=378227988; cookie_token_v2=xyz",
            fetcher=lambda *a: _await({"retcode": -2017, "message": "兑换码已被使用", "data": None}),
        )
        with pytest.raises(MysError) as err:
            await used_api.exchange_cdkey("XBGD1204")
        assert err.value.code == -2017
        assert err.value.result["message"] == "兑换码已被使用"

        fallback = await api.exchange_cdkey("XBGD1204")
        assert fallback["data"]["msg"] == "fallback ok"
        assert calls[-2][0] == "https://hyg-sdk.mihoyo.com/common/apicdkey/api/webExchangeCdkeyRisk"
        fallback_url = calls[-1][0]
        assert fallback_url.startswith(
            "https://hyg-sdk.mihoyo.com/common/apicdkey/api/webExchangeCdkey"
            "?uid=100193020&region=prod_gf_cn&cdkey=XBGD1204&game_biz=hyg_cn&lang=zh-cn&t="
        )
        with pytest.raises(ValueError):
            await api.exchange_cdkey("  ")

        # Non-MysError from both attempts propagates the fallback error.
        always_fail = MysHygApi(
            "100193020",
            "ltuid_v2=1",
            fetcher=lambda *a: _raise(RuntimeError("still down")),
        )
        with pytest.raises(RuntimeError, match="still down"):
            await always_fail.exchange_cdkey("XBGD1204")

        # get_data with http_client error path raises redacted runtime error.
        from tests.support import fail_response, make_http_client

        http_client, _ = make_http_client(lambda req: fail_response("cookie_token=leak"))
        http_api = MysHygApi("1000001", "ltuid_v2=1", http_client=http_client)
        with pytest.raises(RuntimeError) as http_err:
            await http_api.get_data("hygUser")
        assert "leak" not in str(http_err.value)
        assert "cookie_token=[REDACTED]" in str(http_err.value)

    asyncio.run(scenario())


async def _await(value: Any) -> Any:
    return value


async def _raise(exc: Exception) -> Any:
    raise exc


def test_mys_api_wrappers_and_regional_sign_defaults() -> None:
    async def scenario() -> None:
        seen: list[dict[str, Any]] = []

        async def fetcher(
            url: str, method: str, headers: dict[str, str], body: str | None, timeout: int
        ) -> dict[str, Any]:
            seen.append({"url": url, "method": method, "headers": headers, "body": body})
            return {"retcode": 0, "message": "OK", "data": {}}

        for uid, base, default_act, region in (
            ("100193020", "https://api-takumi.mihoyo.com/event/luna", HYG_SIGN_ACT_ID, "prod_gf_cn"),
            (
                "800000001",
                "https://sg-act-public-api.hoyolab.com/event/luna/hyg/os",
                HYG_SIGN_ACT_ID_OS,
                None,
            ),
        ):
            api = MysHygApi(uid, "ltuid_v2=123456", fetcher=fetcher)
            for act_id in (None, "test-activity"):
                seen.clear()
                if act_id is None:
                    await api.get_sign_home()
                    await api.get_sign_info()
                    await api.sign()
                else:
                    await api.get_sign_home(act_id)
                    await api.get_sign_info(act_id)
                    await api.sign(act_id)
                expected_id = act_id or default_act
                query = f"lang=zh-cn&act_id={expected_id}"
                role_query = f"&region={region}&uid={uid}" if region else ""
                role_body = {"region": region, "uid": uid} if region else {}
                assert [entry["url"] for entry in seen] == [
                    f"{base}/home?{query}",
                    f"{base}/info?{query}{role_query}",
                    f"{base}/sign",
                ]
                assert [entry["method"] for entry in seen] == ["GET", "GET", "POST"]
                assert seen[0]["body"] is None and seen[1]["body"] is None
                assert json.loads(seen[2]["body"] or "{}") == {
                    "act_id": expected_id,
                    **role_body,
                    "lang": "zh-cn",
                }
                assert all(entry["headers"]["x-rpc-signgame"] == "hyg" for entry in seen)

        api = MysHygApi("100193020", "ltuid_v2=378227988; cookie_token_v2=xyz", fetcher=fetcher)
        seen.clear()
        await api.get_user_game_roles()
        await api.get_user_game_roles(list_all=True)
        await api.get_game_record_card()
        await api.get_bbs_user_full_info("378227988")
        await api.search_bbs_user("云 果")
        await api.get_hyg_index()
        await api.get_hyg_role_basic_info()
        await api.get_hyg_npc_basic()
        await api.get_device_fp()
        await api.device_login("dev-1")
        await api.save_device("dev-2")
        urls = [entry["url"] for entry in seen]
        assert "getUserGameRolesByCookie?game_biz=hyg_cn&region=prod_gf_cn&game_uid=100193020" in urls[0]
        assert "getUserGameRolesByCookie?game_biz=hyg_cn" in urls[1]
        assert "getGameRecordCard?uid=378227988" in urls[2]
        assert "getUserFullInfo?uid=378227988&gids=10" in urls[3]
        assert "searchUser?keyword=%E4%BA%91%20%E6%9E%9C&gids=10" in urls[4]
        assert "/event/game_record_hyg/api/hyg/index?" in urls[5]
        assert "/event/game_record_hyg/api/hyg/role/basicInfo?" in urls[6]
        assert "/event/game_record_hyg/api/hyg/npc/basic?" in urls[7]
        assert urls[8].endswith("/device-fp/api/getFp")
        assert urls[9].endswith("/apihub/api/deviceLogin")
        assert urls[10].endswith("/apihub/api/saveDevice")
        assert json.loads(seen[9]["body"] or "{}")["device_id"] == "dev-1"
        assert json.loads(seen[10]["body"] or "{}")["device_id"] == "dev-2"

        no_cookie = MysHygApi("100193020", "", fetcher=fetcher)
        with pytest.raises(ValueError):
            await no_cookie.get_game_record_card()

    asyncio.run(scenario())


def test_hyg_miyoushe_client_defaults_merge_news_and_handle_partial_failures() -> None:
    async def scenario() -> None:
        seen_urls: list[str] = []

        async def fetcher(
            url: str, method: str, headers: dict[str, str], body: str | None, timeout: int
        ) -> dict[str, Any]:
            seen_urls.append(url)
            if "apihub/api/home/new" in url:
                return {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "official": {
                            "forum_id": HYG_BBS_FORUM_OFFICIAL,
                            "data": [
                                {
                                    "post_id": "79872954",
                                    "title": "《星布谷地》公测常见问题说明",
                                    "date": "1796086819",
                                    "label": "公告",
                                    "is_top": True,
                                    "image_url": "https://upload-bbs.miyoushe.com/top.png",
                                }
                            ],
                        }
                    },
                }
            if "forum_id=950" in url:
                return {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "list": [
                            {
                                "post": {
                                    "post_id": "79881916",
                                    "f_forum_id": HYG_BBS_FORUM_MARKET,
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
            return {
                "retcode": 0,
                "message": "OK",
                "data": {
                    "list": [
                        {
                            "post": {
                                "post_id": "79872954",
                                "f_forum_id": HYG_BBS_FORUM_OFFICIAL,
                                "subject": "《星布谷地》公测常见问题说明",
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

        client = HygMiyousheClient(fetcher=fetcher)
        assert client.forum_id == HYG_BBS_FORUM_OFFICIAL == 949
        assert client.market_forum_id == HYG_BBS_FORUM_MARKET == 950
        assert client.gids == HYG_BBS_GIDS == 10

        all_news = await client.fetch_news(5)
        assert any("gids=10" in url and "forum_id=949" in url for url in seen_urls)
        assert any("apihub/api/home/new" in url for url in seen_urls)
        assert any("forum_id=950" in url for url in seen_urls)
        assert len(all_news) == 2
        first, second = all_news
        assert isinstance(first, NewsItem)
        assert first.id == "mys-hyg-79872954"
        assert first.kind == "official"
        assert first.is_top is True
        assert first.label == "公告"
        assert first.summary == "公测FAQ内容摘要"
        assert first.author == "星布谷地"
        assert first.view_count == 99999
        assert first.like_count == 2000
        assert first.reply_count == 300
        assert first.cover == "https://upload-bbs.miyoushe.com/cover.png"
        assert first.published_at == "2026-12-01T01:00:19+00:00"
        assert first.is_mock is False
        assert second.id == "mys-hyg-79881916"
        assert second.kind == "hot"
        assert second.author == "旅人A"
        assert second.view_count == 1200

        hot_only = await client.fetch_news(5, NewsQueryOptions(kind="hot"))
        assert [n.id for n in hot_only] == ["mys-hyg-79881916"]
        assert hot_only[0].kind == "hot"
        guide_only = await client.fetch_news(5, NewsQueryOptions(kind="guide"))
        assert [n.id for n in guide_only] == ["mys-hyg-79881916"]
        assert guide_only[0].kind == "guide"
        official_only = await client.fetch_news(5, NewsQueryOptions(kind="official", limit=2))
        assert [n.id for n in official_only] == ["mys-hyg-79872954"]

        # Partial failures keep successful forum sources, total failure propagates.
        async def partial_fetcher(
            url: str, method: str, headers: dict[str, str], body: str | None, timeout: int
        ) -> dict[str, Any]:
            if "apihub/api/home/new" in url:
                raise RuntimeError("home down")
            if "forum_id=950" in url:
                return {"retcode": 0, "message": "OK", "data": {"list": []}}
            return {
                "retcode": 0,
                "message": "OK",
                "data": {
                    "list": [
                        {
                            "post": {
                                "post_id": "100",
                                "f_forum_id": HYG_BBS_FORUM_OFFICIAL,
                                "subject": "官方公告",
                                "content": "内容",
                                "created_at": 1796086819,
                            }
                        }
                    ]
                },
            }

        partial = await HygMiyousheClient(fetcher=partial_fetcher).fetch_news(5)
        assert [n.id for n in partial] == ["mys-hyg-100"]

        async def failing_fetcher(*args: Any) -> dict[str, Any]:
            raise RuntimeError("all down")

        with pytest.raises(RuntimeError, match="all down"):
            await HygMiyousheClient(fetcher=failing_fetcher).fetch_news(5)

        # An empty forum_id + gids disables BBS calls and returns mock only when allowed.
        async def no_network(*args: Any) -> dict[str, Any]:
            raise AssertionError("should not perform network requests")

        disabled = HygMiyousheClient(forum_id=0, gids=0, fetcher=no_network)
        assert await disabled.fetch_news(3) == []
        mock_fallback = HygMiyousheClient(
            forum_id=0, gids=0, allow_mock_fallback=True, fetcher=no_network
        )
        fallback_news = await mock_fallback.fetch_news(2, NewsQueryOptions(kind="official"))
        assert fallback_news and fallback_news[0].is_mock is True

    asyncio.run(scenario())


def test_hyg_miyoushe_client_reserved_endpoints_and_mock_fallback() -> None:
    async def scenario() -> None:
        seen: list[str] = []

        async def fetcher(
            url: str, method: str, headers: dict[str, str], body: str | None, timeout: int
        ) -> dict[str, Any]:
            seen.append(url)
            if "/note" in url:
                return {
                    "retcode": 0,
                    "message": "OK",
                    "data": {"current_stamina": 140, "max_stamina": 160, "daily_done": 2, "daily_max": 4},
                }
            if "getForumPostList" in url:
                return {
                    "retcode": 0,
                    "message": "OK",
                    "data": {
                        "list": [
                            {
                                "is_official": True,
                                "post": {
                                    "post_id": "888001",
                                    "subject": "星布谷地 hyg_cn 公告测试",
                                    "content": "测试摘要内容",
                                    "created_at": 1796086819,
                                },
                            }
                        ]
                    },
                }
            return {"retcode": 0, "message": "OK", "data": {"list": [{"id": 1, "name": "x"}]}}

        client = HygMiyousheClient(
            uid="1000001",
            cookie="ltuid_v2=123456",
            forum_id=101,
            gids=99,
            enable_reserved_endpoints=True,
            fetcher=fetcher,
        )
        adapter = MiyousheAdapter(client=client)
        ctx = make_source_ctx(
            SourceConfig(id="miyoushe", name="米游社", domains=["news", "account"], reserved=True)
        )
        news = await adapter.get_news(ctx)
        assert news and news[0].id == "mys-hyg-888001"
        assert news[0].is_mock is False
        assert "gids=99" in news[0].url or "gids=99" in seen[0]
        note = await adapter.get_account_note("1000001", ctx)
        assert note is not None
        assert note.stamina_current == 140
        assert note.daily_commissions_done == 2
        assert note.is_mock is False
        gacha = await adapter.get_gacha_summary("1000001", ctx)
        assert gacha is not None and gacha.total_pulls == 1 and gacha.is_mock is False

        other = await client.fetch_account_note("2000001")
        assert other is not None and other.uid == "2000001"
        assert any("role_id=2000001" in url for url in seen)

        disabled = HygMiyousheClient(uid="1000001", fetcher=fetcher)
        assert await disabled.fetch_account_note("1000001") is None
        assert await disabled.fetch_gacha_records("1000001") is None

        mock_client = HygMiyousheClient(uid="1000001", fetcher=fetcher, allow_mock_fallback=True)
        fallback_note = await mock_client.fetch_account_note("1000001")
        assert fallback_note is not None and fallback_note.is_mock is True
        assert fallback_note.stamina_current == 125
        fallback_gacha = await mock_client.fetch_gacha_records("1000001")
        assert fallback_gacha is not None and fallback_gacha.is_mock is True
        assert fallback_gacha.total_pulls == 42
        adapter.reset_client_to_mock()

        default_mock = DefaultMockMiyousheClient()
        assert len(await default_mock.fetch_news(5)) == 3
        assert all(n.is_mock for n in await default_mock.fetch_news(5))
        assert [n.kind for n in await default_mock.fetch_news(5, NewsQueryOptions(kind="guide"))] == ["guide"]
        assert await default_mock.fetch_codes() == []
        mock_note = await default_mock.fetch_account_note("1")
        assert mock_note.is_mock is True and mock_note.reserved is True

    asyncio.run(scenario())


def test_timestamp_helpers_and_summary_cleaning() -> None:
    now = datetime(2026, 12, 4, 12, 0, tzinfo=timezone.utc)
    assert _parse_ts_iso(1796086819, now=now) == "2026-12-01T01:00:19+00:00"
    assert _parse_ts_iso("1796086819", now=now) == "2026-12-01T01:00:19+00:00"
    assert _parse_ts_iso(1796086819000, now=now) == "2026-12-01T01:00:19+00:00"
    assert _parse_ts_iso("2026-12-04T10:00:00+08:00", now=now) == "2026-12-04T10:00:00+08:00"
    assert _parse_ts_iso("2026-12-04T10:00:00", now=now) == "2026-12-04T10:00:00+00:00"
    for bad in (
        None,
        True,
        0,
        -1,
        123,
        "abc",
        "",
        "2019-01-01T00:00:00+00:00",
        int((now + timedelta(hours=25)).timestamp()),
    ):
        assert _parse_ts_iso(bad, now=now) == ""
    # Far-future rejection uses a 24h ingestion bound, while scheduling uses a stricter 5m bound.
    assert _parse_ts_iso(int((now + timedelta(hours=23)).timestamp()), now=now) != ""
    assert _parse_ts_iso(int((now + timedelta(hours=25)).timestamp()), now=now) == ""
    assert is_valid_timestamp_window(now.timestamp(), now=now) is True
    assert is_valid_timestamp_window(now.timestamp() + 299, now=now, max_future_skew_sec=300) is True
    assert is_valid_timestamp_window(now.timestamp() + 301, now=now, max_future_skew_sec=300) is False
    assert is_valid_timestamp_window(float("nan"), now=now) is False
    assert is_valid_timestamp_window(1577836800, now=now) is True
    assert is_valid_timestamp_window(1577836799, now=now) is False

    assert _clean_summary("<p>公测FAQ内容摘要</p>") == "公测FAQ内容摘要"
    assert _clean_summary("   ") == "点击原文链接查看详细内容"
    long_text = "a" * 200
    assert _clean_summary(long_text) == "a" * 140 + "…"
    cleaned = _clean_summary("<p>Hello&nbsp;\n world</p>")
    assert "Hello" in cleaned and "world" in cleaned and "<p>" not in cleaned


class FakeHygApi:
    def __init__(
        self,
        uid: str = "0",
        cookie: str = "",
        server: str | None = None,
        device: str | None = None,
        *,
        roles: list[dict[str, Any]] | None = None,
        roles_error: Exception | None = None,
    ) -> None:
        self.uid = str(uid)
        self.cookie = cookie
        self.device = device
        self.server = server or HYG_SERVER_CN
        self.game_biz = HYG_GAME_BIZ_CN if self.server == HYG_SERVER_CN else HYG_GAME_BIZ_OS
        self.roles = roles or []
        self.roles_error = roles_error
        self.role_calls: list[bool] = []
        self.sign_state = {"is_sign": False, "total": 0}
        self.sign_calls = 0
        self.exchange_calls: list[str] = []
        self.exchange_outcomes: dict[str, Any] = {}
        self.home_error: Exception | None = None

    async def get_user_game_roles(self, list_all: bool = False) -> dict[str, Any]:
        self.role_calls.append(list_all)
        if self.roles_error is not None:
            raise self.roles_error
        return {"retcode": 0, "message": "OK", "data": {"list": self.roles}}

    async def get_sign_info(self) -> dict[str, Any]:
        return {
            "retcode": 0,
            "message": "OK",
            "data": {"is_sign": self.sign_state["is_sign"], "total_sign_day": self.sign_state["total"]},
        }

    async def sign(self) -> dict[str, Any]:
        self.sign_calls += 1
        self.sign_state["is_sign"] = True
        self.sign_state["total"] += 1
        return {"retcode": 0, "message": "OK", "data": {"code": ""}}

    async def get_sign_home(self) -> dict[str, Any]:
        if self.home_error is not None:
            raise self.home_error
        return {
            "retcode": 0,
            "message": "OK",
            "data": {
                "month": 12,
                "awards": [
                    {"name": "和煦花果茶", "cnt": 1, "icon": "https://example.com/tea.png"},
                    {"name": "碎石", "cnt": 5, "icon": "https://example.com/stone.png"},
                ],
            },
        }

    async def exchange_cdkey(self, code: str) -> dict[str, Any]:
        self.exchange_calls.append(code)
        outcome = self.exchange_outcomes.get(
            code,
            {"retcode": 0, "message": "OK", "data": {"msg": "兑换成功，请前往游戏内邮箱领取"}},
        )
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeApiFactory:
    def __init__(self, roles_by_server: dict[str, list[dict[str, Any]]] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self.roles_by_server = roles_by_server or {}
        self.created: list[FakeHygApi] = []

    def __call__(
        self,
        uid: str,
        cookie: str = "",
        *,
        server: str | None = None,
        device: str | None = None,
    ) -> FakeHygApi:
        self.calls.append({"uid": uid, "cookie": cookie, "server": server, "device": device})
        roles = self.roles_by_server.get(server or HYG_SERVER_CN, [])
        api = FakeHygApi(uid, cookie, server, device, roles=roles)
        self.created.append(api)
        return api


def test_mys_account_bind_cookie_validation_probe_and_global_roles(store: JsonStore) -> None:
    accounts = AccountService(store)

    async def scenario() -> None:
        empty_factory = FakeApiFactory()
        svc = MysAccountService(accounts, None, None, None, api_factory=empty_factory)  # type: ignore[arg-type]
        assert (await svc.bind_cookie("100001", "   "))["text"].startswith("用法：p绑定ck")
        invalid = await svc.bind_cookie("100001", "cookie_token_v2=abc")
        assert invalid["ok"] is False
        assert "Cookie 格式无效" in invalid["text"]
        assert empty_factory.calls == []

        accounts.set_mys_bind("100001", cookie="ltuid=345680; cookie_token=old", mys_uid="345680", region="prod_gf_cn")
        failing_calls: list[str] = []

        class FailingApi:
            def __init__(self, server: str) -> None:
                self.server = server
                self.game_biz = HYG_GAME_BIZ_CN if server == HYG_SERVER_CN else HYG_GAME_BIZ_OS

            async def get_user_game_roles(self, list_all: bool = False) -> dict[str, Any]:
                failing_calls.append(self.server)
                raise RuntimeError("upstream failure")

        def failing_factory(uid: str, cookie: str = "", *, server: str | None = None, device: str | None = None) -> Any:
            return FailingApi(server or HYG_SERVER_CN)

        svc_fail = MysAccountService(accounts, None, None, None, api_factory=failing_factory)  # type: ignore[arg-type]
        failed = await svc_fail.bind_cookie("100001", "ltuid=345681; cookie_token=new")
        assert failed["ok"] is False
        assert "未修改原有绑定" in failed["text"]
        assert failing_calls == ["prod_gf_cn", "prod_official_asia"]
        preserved = accounts.get_mys_bind("100001")
        assert preserved is not None and preserved.cookie == "ltuid=345680; cookie_token=old"

        # Valid cookie with no roles still saves the cookie and explains the missing role.
        empty_role_factory = FakeApiFactory()
        svc_empty = MysAccountService(accounts, None, None, None, api_factory=empty_role_factory)  # type: ignore[arg-type]
        empty_res = await svc_empty.bind_cookie("100001", "ltuid=345681; cookie_token=new")
        assert empty_res["ok"] is True
        assert "未检测到星布谷地角色" in empty_res["text"]
        assert [call["server"] for call in empty_role_factory.calls] == ["prod_gf_cn", "prod_official_asia"]
        stored = accounts.get_mys_bind("100001")
        assert stored is not None and stored.cookie == "ltuid=345681; cookie_token=new"
        assert accounts.get_active("100001") is None
        assert store.resolve("bind.json").exists() is False

        # Global role discovery on Asia server binds the account and persists the region.
        global_role = {
            "game_uid": "800999996",
            "region": "prod_official_asia",
            "region_name": "亚服",
            "nickname": "星海旅人",
            "level": 8,
            "is_chosen": True,
        }
        global_factory = FakeApiFactory({"prod_official_asia": [global_role]})
        svc_global = MysAccountService(accounts, None, None, None, api_factory=global_factory)  # type: ignore[arg-type]
        global_res = await svc_global.bind_cookie("100002", "ltuid=345682; cookie_token=global", nickname="群名片")
        assert global_res["ok"] is True
        assert global_res["template_data"]["subtitle"] == "星海旅人 · UID 800999996"
        assert [call["server"] for call in global_factory.calls] == ["prod_gf_cn", "prod_official_asia"]
        bound = accounts.get_active("100002")
        assert bound is not None
        assert (bound.uid, bound.game_name, bound.nickname, bound.region, bound.region_name, bound.level) == (
            "800999996",
            "星海旅人",
            "群名片",
            "prod_official_asia",
            "亚服",
            8,
        )
        mys = accounts.get_mys_bind("100002")
        assert mys is not None
        assert (mys.cookie, mys.mys_uid, mys.region, mys.level) == (
            "ltuid=345682; cookie_token=global",
            "345682",
            "prod_official_asia",
            8,
        )
        assert "ltuid=345682" in store.resolve("mys_credentials.json").read_text(encoding="utf-8")
        bind_text = store.resolve("bind.json").read_text(encoding="utf-8")
        assert "cookie_token" not in bind_text and "ltuid=345682" not in bind_text

    asyncio.run(scenario())


def test_mys_account_resolve_user_context_role_ownership_and_sign_flows(store: JsonStore) -> None:
    accounts = AccountService(store)

    async def scenario() -> None:
        empty_cookie = MysAccountService(accounts, None, None, None, api_factory=FakeApiFactory())  # type: ignore[arg-type]
        ctx_missing = await empty_cookie.resolve_user_context("100001")
        assert ctx_missing.ok is False
        assert "未检测到米游社 Cookie" in ctx_missing.reason

        accounts.set_mys_bind("100001", cookie="ltuid=345678; cookie_token=local", mys_uid="345678")
        accounts.upsert_binding("100001", game_name="星布角色", uid="100999999", star_code="STAR9999")
        role = {
            "game_uid": "100999999",
            "region": "prod_gf_cn",
            "nickname": "星布角色",
            "level": 12,
            "is_chosen": True,
        }
        factory = FakeApiFactory({"prod_gf_cn": [role]})
        svc = MysAccountService(accounts, None, None, None, api_factory=factory)  # type: ignore[arg-type]
        ctx = await svc.resolve_user_context("100001")
        assert ctx.ok is True
        assert (ctx.uid, ctx.cookie, ctx.mys_uid, ctx.game_name, ctx.region) == (
            "100999999",
            "ltuid=345678; cookie_token=local",
            "345678",
            "星布角色",
            "prod_gf_cn",
        )
        assert ctx.api is not None
        assert factory.calls[0]["uid"] == "100999999"
        assert factory.calls[0]["server"] is None
        assert ctx.role == role

        # Active UID ownership failure mentions the UID and never signs with another account.
        mismatch_factory = FakeApiFactory(
            {"prod_gf_cn": [{**role, "game_uid": "100111111", "is_chosen": True}]}
        )
        mismatch = MysAccountService(accounts, None, None, None, api_factory=mismatch_factory)  # type: ignore[arg-type]
        mismatch_ctx = await mismatch.resolve_user_context("100001")
        assert mismatch_ctx.ok is False
        assert "UID 100999999" in mismatch_ctx.reason and "Cookie" in mismatch_ctx.reason

        # Without a local binding, probes CN then Asia and picks the chosen global role.
        accounts.set_mys_bind("100003", cookie="ltuid=456789; cookie_token=global", mys_uid="456789")
        global_role = {
            "game_uid": "800123456",
            "region": "prod_official_asia",
            "nickname": "星海外服",
            "is_chosen": True,
        }
        probe_factory = FakeApiFactory({"prod_official_asia": [global_role]})
        probe_svc = MysAccountService(accounts, None, None, None, api_factory=probe_factory)  # type: ignore[arg-type]
        probe_ctx = await probe_svc.resolve_user_context("100003")
        assert probe_ctx.ok is True
        assert probe_ctx.uid == "800123456"
        assert probe_ctx.region == "prod_official_asia"
        assert [call["server"] for call in probe_factory.calls[:2]] == ["prod_gf_cn", "prod_official_asia"]

        # No roles on any probe -> explicit failure.
        none_svc = MysAccountService(accounts, None, None, None, api_factory=FakeApiFactory())  # type: ignore[arg-type]
        none_ctx = await none_svc.resolve_user_context("100003")
        assert none_ctx.ok is False and "未能确认" in none_ctx.reason

        # Daily sign flow: first call performs sign, second call reports already signed.
        sign_role = {
            "game_uid": "100193020",
            "region": "prod_gf_cn",
            "nickname": "春哥",
            "level": 3,
            "is_chosen": True,
        }
        accounts.set_mys_bind("100004", cookie="ltuid_v2=378227988; cookie_token_v2=test", mys_uid="378227988")
        accounts.upsert_binding("100004", game_name="春哥", uid="100193020", star_code="STAR0001")
        sign_api = FakeHygApi("0", "", roles=[sign_role])

        def sign_factory(
            uid: str, cookie: str = "", *, server: str | None = None, device: str | None = None
        ) -> FakeHygApi:
            sign_api.uid = str(uid)
            sign_api.cookie = cookie
            sign_api.server = server or HYG_SERVER_CN
            sign_api.game_biz = HYG_GAME_BIZ_CN if sign_api.server == HYG_SERVER_CN else HYG_GAME_BIZ_OS
            return sign_api

        sign_svc = MysAccountService(accounts, None, None, None, api_factory=sign_factory)  # type: ignore[arg-type]
        first = await sign_svc.daily_sign("100004")
        assert first["ok"] is True
        td = first["template_data"]
        assert td["justSigned"] is True
        assert td["totalSigned"] == 1
        assert td["isSignedToday"] is True
        assert td["todayAward"]["name"] == "和煦花果茶"
        assert td["awards"][0]["signed"] is True
        assert "签到成功" in first["text"]
        api = sign_api
        assert api.sign_calls == 1

        second = await sign_svc.daily_sign("100004")
        assert second["ok"] is True
        assert second["template_data"]["justSigned"] is False
        assert second["template_data"]["totalSigned"] == 1
        assert api.sign_calls == 1

        calendar = await sign_svc.sign_calendar("100004")
        assert calendar["ok"] is True
        assert calendar["template_data"]["justSigned"] is False
        assert calendar["template_data"]["isSignedToday"] is True
        assert "今日已签到" in calendar["text"]

        # Signing failures are reported without exposing cookies.
        api.home_error = RuntimeError("cookie_token=secret home down")
        failed_calendar = await sign_svc.sign_calendar("100004")
        assert failed_calendar["ok"] is False
        assert "secret" not in failed_calendar["text"]
        assert "cookie_token=[REDACTED]" in failed_calendar["text"]
        api.home_error = None

        # Without any cookie, daily_sign returns the resolve reason, calendar still previews.
        no_cookie = await sign_svc.daily_sign("100005")
        assert no_cookie["ok"] is False and "未检测到米游社 Cookie" in no_cookie["text"]
        preview = await sign_svc.sign_calendar("100005")
        assert preview["ok"] is True
        assert "本月签到奖励预览" in preview["text"]
        assert preview["template_data"]["subtitle"] == f"活动 ID {HYG_SIGN_ACT_ID}"

        assert sign_svc.unbind_cookie("100004") == "已解除当前 QQ 的米游社 Cookie 绑定。"
        assert sign_svc.unbind_cookie("100004") == "你当前未绑定米游社 Cookie。"

    asyncio.run(scenario())


def test_redeem_error_classification_and_account_redeem_flows(store: JsonStore) -> None:
    assert classify_redeem_error(MysError(-2017, "1", {"message": "兑换码已被使用"})) == (
        "already",
        "已使用",
        "兑换码已被使用",
    )
    assert classify_redeem_error(MysError(-2018, "1", {"message": "boom"}))[0:2] == ("already", "已使用")
    assert classify_redeem_error(MysError(-2001, "1", {"message": "兑换码已过期"})) == (
        "invalid",
        "已过期",
        "兑换码已过期",
    )
    assert classify_redeem_error(MysError(-2001, "1", {"message": "过期"})) == ("invalid", "已过期", "过期")
    for code in (-2003, -2004):
        assert classify_redeem_error(MysError(code, "1", {}))[0:2] == ("invalid", "无效码")
    for code in (-1071, -100):
        assert classify_redeem_error(MysError(code, "1", {})) == (
            "auth",
            "登录失效",
            "米游社 Cookie 已失效，请重新绑定 Cookie",
        )
    assert classify_redeem_error(RuntimeError("请 login 后重试"))[0] == "auth"
    assert classify_redeem_error(RuntimeError("cookie_token=secret")) == (
        "auth",
        "登录失效",
        "米游社 Cookie 已失效，请重新绑定 Cookie",
    )
    assert classify_redeem_error(MysError(-2016, "1", {"message": "请求频繁"})) == (
        "ratelimit",
        "请求频繁",
        "请求频繁",
    )
    assert classify_redeem_error(MysError(-2016, "1", {"message": "频繁"})) == (
        "ratelimit",
        "请求频繁",
        "频繁",
    )
    assert classify_redeem_error(RuntimeError("boom")) == ("error", "失败", "boom")

    cn_code = RedeemCode(id="1", name="code", code="CN1", origin="官方")
    global_only = RedeemCode(id="2", name="code", code="OS1", server="国际服", origin="官方（国际服）")
    cn_only = RedeemCode(id="3", name="code", code="CN2", server="国服", origin="官方")
    community = RedeemCode(id="4", name="code", code="C4", origin="社区")
    assert is_code_compatible_with_server(cn_code, is_cn=True) is True
    assert is_code_compatible_with_server(cn_code, is_cn=False) is False
    assert is_code_compatible_with_server(global_only, is_cn=True) is False
    assert is_code_compatible_with_server(global_only, is_cn=False) is True
    assert is_code_compatible_with_server(cn_only, is_cn=True) is True
    assert is_code_compatible_with_server(cn_only, is_cn=False) is False
    assert is_code_compatible_with_server(community, is_cn=True) is True
    assert is_code_compatible_with_server(community, is_cn=False) is True

    accounts = AccountService(store)
    accounts.set_mys_bind("100006", cookie="ltuid=345679; cookie_token=local", mys_uid="345679")
    accounts.upsert_binding("100006", game_name="云果", uid="100193020", star_code="STAR0001")
    role = {
        "game_uid": "100193020",
        "region": "prod_gf_cn",
        "region_name": "星海官服",
        "nickname": "云果",
        "level": 3,
        "is_chosen": True,
    }

    class RedeemApi(FakeHygApi):
        async def exchange_cdkey(self, code: str) -> dict[str, Any]:
            self.exchange_calls.append(code)
            if code in self.exchange_outcomes:
                outcome = self.exchange_outcomes[code]
                if isinstance(outcome, Exception):
                    raise outcome
                return outcome
            if code == "XBGD1204":
                return {"retcode": 0, "message": "OK", "data": {"msg": "兑换成功"}}
            if code == "USED01":
                return {"retcode": 0, "message": "OK", "data": {"msg": "used"}}
            if code == "EXPIRE01":
                raise MysError(-2001, "1", {"message": "兑换码已过期"})
            if code == "AUTHFAIL":
                raise MysError(-1071, "1", {"message": "login"})
            return {"retcode": 0, "message": "OK", "data": {"msg": "ok"}}

    shared_api = RedeemApi("0", "", roles=[role])
    factory_calls: list[dict[str, Any]] = []

    def factory(uid: str = "0", cookie: str = "", *, server: str | None = None, device: str | None = None) -> RedeemApi:
        shared_api.uid = str(uid)
        shared_api.cookie = cookie
        shared_api.server = server or HYG_SERVER_CN
        shared_api.game_biz = HYG_GAME_BIZ_CN if shared_api.server == HYG_SERVER_CN else HYG_GAME_BIZ_OS
        factory_calls.append({"uid": uid, "server": server, "device": device})
        return shared_api

    code_catalog = SimpleNamespace(
        get_active_codes=lambda: _async_return(
            (
                [
                    RedeemCode(id="1", name="a", code="XBGD1204", origin="官方", reward="奇物海哨*10"),
                    RedeemCode(id="2", name="b", code="USED01", origin="官方", reward="碎钱*50"),
                    RedeemCode(id="3", name="c", code="EXPIRE01", origin="官方", reward="树胶*5"),
                    global_only,
                ],
                SimpleNamespace(meta=SimpleNamespace(source_name="merged")),
            )
        )
    )
    svc = MysAccountService(
        accounts,
        code_catalog,  # type: ignore[arg-type]
        None,
        None,
        api_factory=factory,  # type: ignore[arg-type]
        batch_delay_sec=0,
    )

    async def scenario() -> None:
        assert (await svc.redeem_single_code("100006", "  ")).startswith("用法：p兑换码使用")
        ok_text = await svc.redeem_single_code("100006", "XBGD1204")
        assert "【星布谷地兑换成功】" in ok_text
        assert "角色：云果 (UID 100193020)" in ok_text
        assert "兑换码：XBGD1204" in ok_text
        assert "结果：兑换成功" in ok_text
        assert accounts.get_used_cdkeys("100193020") == {"XBGD1204"}

        # "already" errors are cached as used, invalid ones are not.
        accounts.save_used_cdkeys("100193020", {"USED01"})
        api = shared_api
        api.exchange_calls.clear()
        api.exchange_outcomes["EXPIRE01"] = MysError(-2001, "1", {"message": "兑换码已过期"})
        expire_text = await svc.redeem_single_code("100006", "EXPIRE01")
        assert "【星布谷地兑换已过期】" in expire_text
        assert "兑换码已过期" in expire_text
        assert "EXPIRE01" not in accounts.get_used_cdkeys("100193020")

        api.exchange_calls.clear()
        batch = await svc.redeem_all_codes("100006")
        assert batch["ok"] is True
        assert batch["auth_aborted"] is False
        assert "成功 1 · 已使用 1 · 失败 1 · 跳过非本服 1" in batch["text"]
        assert "✅ XBGD1204" in batch["text"]
        assert "⏭️ USED01" in batch["text"]
        assert "❌ EXPIRE01" in batch["text"]
        assert "跳过非本服兑换码：OS1" in batch["text"]
        assert api.exchange_calls == ["XBGD1204", "EXPIRE01"]
        td = batch["template_data"]
        assert td["enTitle"] == "BATCH REDEEM"
        assert td["title"] == "星布谷地 · 一键兑换结果"
        assert td["sourceLabel"] == "米游社 apicdkey"
        assert td["subtitle"] == (
            "云果 · UID 100193020 (国服) · 成功 1/3 · 已使用 1 · 失败 1 · 跳过非本服 1"
        )
        assert td["notice"] == ""
        assert [section["title"] for section in td["sections"]] == ["兑换明细", "已跳过（非当前区服）"]
        detail_section, skipped_section = td["sections"]
        assert detail_section["badge"] == "成功 1 个"
        assert detail_section["badgeType"] == "mint"
        assert [row["label"] for row in detail_section["rows"]] == [
            "⏭️ USED01",
            "✅ XBGD1204",
            "❌ EXPIRE01",
        ]
        assert [row["value"] for row in detail_section["rows"]] == [
            "已兑换(缓存)（碎钱*50）· 此前已兑换，已自动跳过",
            "兑换成功（奇物海哨*10）· 兑换成功",
            "已过期（树胶*5）· 兑换码已过期",
        ]
        assert skipped_section["badge"] == "1 个"
        assert skipped_section["badgeType"] == "blue"
        assert skipped_section["rows"] == [{"label": "OS1", "value": "国际服 · 未知奖励"}]

        # Second run skips cached used codes (including XBGD1204 from earlier success).
        api.exchange_calls.clear()
        batch2 = await svc.redeem_all_codes("100006")
        assert batch2["ok"] is True
        assert api.exchange_calls == ["EXPIRE01"]
        assert "成功 0 · 已使用 2 · 失败 1 · 跳过非本服 1" in batch2["text"]
        td2 = batch2["template_data"]
        assert td2["subtitle"] == (
            "云果 · UID 100193020 (国服) · 成功 0/3 · 已使用 2 · 失败 1 · 跳过非本服 1"
        )
        assert td2["sections"][0]["badge"] == "无新增兑换"
        assert td2["sections"][0]["badgeType"] == "gold"
        assert [row["label"] for row in td2["sections"][0]["rows"]] == [
            "⏭️ XBGD1204",
            "⏭️ USED01",
            "❌ EXPIRE01",
        ]

        # Single-code "already used" errors also update the used-code cache.
        api.exchange_outcomes["ALREADY01"] = MysError(-2017, "1", {"message": "兑换码已被使用"})
        already_text = await svc.redeem_single_code("100006", "ALREADY01")
        assert "【星布谷地兑换已使用】" in already_text
        assert "ALREADY01" in accounts.get_used_cdkeys("100193020")

        # Auth failure aborts the batch.
        auth_codes = SimpleNamespace(
            get_active_codes=lambda: _async_return(
                (
                    [
                        RedeemCode(id="1", name="a", code="XBGD1204", origin="官方"),
                        RedeemCode(id="2", name="b", code="AUTHFAIL", origin="官方"),
                    ],
                    SimpleNamespace(meta=SimpleNamespace(source_name="merged")),
                )
            )
        )
        accounts.save_used_cdkeys("100193020", set())
        auth_svc = MysAccountService(
            accounts,
            auth_codes,  # type: ignore[arg-type]
            None,
            None,
            api_factory=factory,  # type: ignore[arg-type]
            batch_delay_sec=0,
        )
        auth_api = shared_api
        auth_api.exchange_calls.clear()
        auth_batch = await auth_svc.redeem_all_codes("100006")
        assert auth_batch["ok"] is True
        assert auth_batch["auth_aborted"] is True
        assert "登录失效" in auth_batch["text"]
        assert auth_api.exchange_calls == ["XBGD1204", "AUTHFAIL"]
        auth_td = auth_batch["template_data"]
        assert auth_td["notice"] == "提示：检测到 Cookie 失效，已提前中止剩余兑换。"
        assert auth_td["subtitle"] == (
            "云果 · UID 100193020 (国服) · 成功 1/2 · 已使用 0 · 失败 1"
        )
        assert len(auth_td["sections"]) == 1
        assert auth_td["sections"][0]["title"] == "兑换明细"
        assert auth_td["sections"][0]["badge"] == "成功 1 个"
        assert [row["label"] for row in auth_td["sections"][0]["rows"]] == [
            "✅ XBGD1204",
            "❌ AUTHFAIL",
        ]

        # No active codes / no compatible codes produce explicit friendly errors.
        empty_codes = SimpleNamespace(
            get_active_codes=lambda: _async_return(([], SimpleNamespace(meta=SimpleNamespace(source_name="none"))))
        )
        empty_svc = MysAccountService(
            accounts,
            empty_codes,  # type: ignore[arg-type]
            None,
            None,
            api_factory=factory,  # type: ignore[arg-type]
            batch_delay_sec=0,
        )
        no_codes = await empty_svc.redeem_all_codes("100006")
        assert no_codes["ok"] is False and "暂无生效中的官方兑换码" in no_codes["text"]
        assert "template_data" not in no_codes

        mismatched = await svc.redeem_single_code("100009", "XBGD1204")
        assert "未检测到米游社 Cookie" in mismatched

    asyncio.run(scenario())


async def _async_return(value: Any) -> Any:
    return value


class FakeMysRouterService:
    def __init__(self) -> None:
        self.calls: list[tuple[str, tuple[Any, ...], dict[str, Any]]] = []

    def _record(self, name: str, *args: Any, **kwargs: Any) -> None:
        self.calls.append((name, args, kwargs))

    async def bind_cookie(self, user_id: str, payload: str, *, is_group: bool = False, nickname: str = "") -> dict[str, Any]:
        self._record("bind_cookie", user_id, payload, is_group=is_group, nickname=nickname)
        return {
            "ok": True,
            "text": "绑定成功文本",
            "template_data": {"title": "米游社账号绑定成功", "subtitle": "春哥 · UID 1008601"},
        }

    def unbind_cookie(self, user_id: str) -> str:
        self._record("unbind_cookie", user_id)
        return "已解除当前 QQ 的米游社 Cookie 绑定。"

    async def query_profile(self, *, target_user_id: str, arg: str = "", is_other: bool = False) -> dict[str, Any]:
        self._record("query_profile", target_user_id=target_user_id, arg=arg, is_other=is_other)
        return {"ok": True, "text": "资料文本", "template_data": {"title": "资料卡片"}}

    async def sign_calendar(self, user_id: str) -> dict[str, Any]:
        self._record("sign_calendar", user_id)
        return {"ok": True, "text": "签到奖励文本", "template_data": {"title": "签到奖励"}}

    async def daily_sign(self, user_id: str) -> dict[str, Any]:
        self._record("daily_sign", user_id)
        return {"ok": True, "text": "签到文本", "template_data": {"title": "签到"}}

    async def redeem_all_codes(self, user_id: str) -> dict[str, Any]:
        self._record("redeem_all_codes", user_id)
        return {
            "ok": True,
            "text": "一键兑换文本",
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
                            {
                                "label": "✅ XBGD1204",
                                "value": "兑换成功（奇物海哨*10）· 兑换成功",
                            }
                        ],
                    }
                ],
                "notice": "",
            },
        }

    async def redeem_single_code(self, user_id: str, cdkey: str) -> str:
        self._record("redeem_single_code", user_id, cdkey)
        return "单码兑换文本"


def test_default_mys_commands_are_intercepted_and_gated(
    config: PluginConfig, loader: Any, store: JsonStore
) -> None:
    accounts = AccountService(store)
    fake_mys = FakeMysRouterService()
    router = PlanetRouter(config, loader, accounts, None, None, fake_mys, None)  # type: ignore[arg-type]

    def route(text: str, **ctx_overrides: Any) -> Any:
        return asyncio.run(router.route(make_ctx(raw_message=text, original_message=text, **ctx_overrides)))

    assert config.enable_mys_account_commands is False
    for text in (
        "p绑定ck ltuid_v2=378227988; cookie_token_v2=abc",
        "pck绑定 ltuid_v2=378227988; cookie_token_v2=abc",
        "p更新ck ltuid=378227988; cookie_token=abc",
        "p绑定 ltuid=378227988; cookie_token_v2=abc",
        "p绑定 ltuid_v2=378227988 1000001 AB12CD34",
    ):
        result = route(text)
        assert result is not None, text
        assert "米游社个人账号功能当前未开启" in result.messages[0].text
        assert "已拦截" in result.messages[0].text
    assert fake_mys.calls == []
    assert store.resolve("mys_credentials.json").exists() is False
    assert store.resolve("bind.json").exists() is False

    for text in ("p资料", "p签到", "p签到奖励", "p解绑ck", "p兑换码使用 XBGD1204", "p一键兑换", "p战绩", "p名片"):
        assert route(text) is None, text
    assert fake_mys.calls == []

    # Private-chat credential interception keeps the same gate but uses the shorter warning.
    private = route("p绑定ck ltuid_v2=378227988; cookie_token_v2=abc", is_group=False)
    assert private is not None
    assert "米游社个人账号功能当前未开启" in private.messages[0].text
    assert "群聊" not in private.messages[0].text

    # Credential matching is side-effect free.
    ctx = make_ctx(raw_message="p绑定ck ltuid_v2=1", original_message="p绑定ck ltuid_v2=1")
    assert router.match_credential_command(ctx) == "绑定ck ltuid_v2=1"
    safe_ctx = make_ctx(raw_message="p绑定 云果 1000001 AB12CD34", original_message="p绑定 云果 1000001 AB12CD34")
    assert router.match_credential_command(safe_ctx) is None


def test_enabled_mys_commands_dispatch_to_service_and_render(
    make_config: Any, loader: Any, store: JsonStore
) -> None:
    config = make_config(enable_mys_account_commands=True)
    accounts = AccountService(store)
    fake_mys = FakeMysRouterService()
    router = PlanetRouter(config, loader, accounts, None, None, fake_mys, None)  # type: ignore[arg-type]

    def route(text: str, **ctx_overrides: Any) -> Any:
        return asyncio.run(router.route(make_ctx(raw_message=text, original_message=text, **ctx_overrides)))

    bind = route("p绑定ck ltuid_v2=378227988; cookie_token_v2=secret")
    assert bind is not None
    assert bind.messages[0].template == "card.html"
    assert bind.messages[0].template_data["title"] == "米游社账号绑定成功"
    assert bind.messages[0].text == "绑定成功文本"
    assert fake_mys.calls[-1] == (
        "bind_cookie",
        ("100001", "ltuid_v2=378227988; cookie_token_v2=secret"),
        {"is_group": True, "nickname": "测试旅人"},
    )

    profile = route("p资料")
    assert profile is not None and profile.messages[0].template == "mys_profile.html"
    assert fake_mys.calls[-1][0] == "query_profile"
    assert fake_mys.calls[-1][2] == {"target_user_id": "100001", "arg": "", "is_other": False}

    explicit = route("p资料 345682")
    assert explicit is not None and explicit.messages[0].template == "mys_profile.html"
    assert fake_mys.calls[-1][2] == {"target_user_id": "100001", "arg": "345682", "is_other": False}

    at_other = route("p资料", at_user_ids=["200002"])
    assert at_other is not None
    assert fake_mys.calls[-1][2] == {"target_user_id": "200002", "arg": "", "is_other": True}

    for command, template in (
        ("p签到", "mys_sign.html"),
        ("p签到奖励", "mys_sign.html"),
    ):
        result = route(command)
        assert result is not None and result.messages[0].template == template
        assert fake_mys.calls[-1][0] in ("daily_sign", "sign_calendar")

    single = route("p兑换码使用 XBGD1204")
    assert single is not None and single.messages[0].text == "单码兑换文本"
    assert fake_mys.calls[-1][0] == "redeem_single_code"
    assert fake_mys.calls[-1][1] == ("100001", "XBGD1204")

    all_codes = route("p一键兑换")
    assert all_codes is not None
    all_codes_message = all_codes.messages[0]
    assert all_codes_message.template == "card.html"
    assert all_codes_message.text == "一键兑换文本"
    assert all_codes_message.template_data["title"] == "星布谷地 · 一键兑换结果"
    assert all_codes_message.template_data["sections"][0]["rows"][0]["label"] == "✅ XBGD1204"
    assert fake_mys.calls[-1][0] == "redeem_all_codes"

    unbind = route("p解绑ck")
    assert unbind is not None and unbind.messages[0].text == "已解除当前 QQ 的米游社 Cookie 绑定。"
    assert fake_mys.calls[-1][0] == "unbind_cookie"

    # Help surfaces MYS modules only when enabled.
    help_result = route("p帮助")
    assert help_result is not None
    ids = [module["id"] for module in help_result.messages[0].template_data["helpData"]]
    assert "mys" in ids
    assert "米游社查询" in help_result.messages[0].text


def test_one_click_redeem_plain_fallback_and_disabled_gate(
    config: PluginConfig, make_config: Any, loader: Any, store: JsonStore
) -> None:
    # Disabled by default: the command is ignored and never reaches the MYS service.
    disabled_mys = FakeMysRouterService()
    default_router = PlanetRouter(config, loader, AccountService(store), None, None, disabled_mys, None)  # type: ignore[arg-type]
    default_ctx = make_ctx(raw_message="p一键兑换", original_message="p一键兑换")
    assert asyncio.run(default_router.route(default_ctx)) is None
    assert disabled_mys.calls == []

    enabled = make_config(enable_mys_account_commands=True)
    fake_mys = FakeMysRouterService()
    router = PlanetRouter(enabled, loader, AccountService(store), None, None, fake_mys, None)  # type: ignore[arg-type]

    def route(text: str) -> Any:
        return asyncio.run(router.route(make_ctx(raw_message=text, original_message=text)))

    async def plain_ok(user_id: str) -> dict[str, Any]:
        fake_mys._record("redeem_all_codes", user_id)
        return {"ok": True, "text": "无卡片纯文本结果"}

    fake_mys.redeem_all_codes = plain_ok  # type: ignore[method-assign]
    plain = route("p一键兑换")
    assert plain is not None
    assert plain.messages[0].template is None
    assert plain.messages[0].text == "无卡片纯文本结果"

    async def failed_result(user_id: str) -> dict[str, Any]:
        fake_mys._record("redeem_all_codes", user_id)
        return {
            "ok": False,
            "text": "当前暂无生效中的官方兑换码。",
            "template_data": {"title": "不应渲染的卡片"},
        }

    fake_mys.redeem_all_codes = failed_result  # type: ignore[method-assign]
    failed = route("p一键兑换")
    assert failed is not None
    assert failed.messages[0].template is None
    assert failed.messages[0].text == "当前暂无生效中的官方兑换码。"


def test_classify_redeem_error_uses_friendly_default_when_message_is_missing() -> None:
    assert classify_redeem_error(MysError(-2018, "1", {}))[2] == "兑换码已被使用或已兑换过同类型礼包"
    assert classify_redeem_error(MysError(-2001, "1", {}))[2] == "兑换码已过期"
    assert classify_redeem_error(MysError(9, "1", {}))[2] == "未知错误"


def test_hyg_auth_key_request_includes_host_header() -> None:
    api = MysHygApi("1000001", "ltuid_v2=123456", device="test-device-uuid")
    req = api.build_request("hygAuthKey")
    assert req is not None
    assert req.headers["Host"] == "api-takumi.mihoyo.com"


def test_hyg_miyoushe_forum_query_overrides_do_not_duplicate_params() -> None:
    seen: list[str] = []

    async def fetcher(
        url: str, method: str, headers: dict[str, str], body: str | None, timeout: int
    ) -> dict[str, Any]:
        seen.append(url)
        return {"retcode": 0, "message": "OK", "data": {"list": []}}

    client = HygMiyousheClient(forum_id=950, fetcher=fetcher)
    asyncio.run(client.fetch_news(5, NewsQueryOptions(kind="hot")))
    assert seen
    parsed = parse_qsl(urlsplit(seen[0]).query, keep_blank_values=True)
    keys = [key for key, _ in parsed]
    assert len(keys) == len(set(keys))
    values = dict(parsed)
    assert values["forum_id"] == "950"
    assert values["gids"] == "10"
    assert values["is_hot"] == "true"
    assert values["is_good"] == "false"
    assert values["page_size"] == "5"
    assert values["sort_type"] == "1"


def test_hyg_miyoushe_home_and_forum_urls_have_unique_merged_query_keys() -> None:
    seen: list[str] = []

    async def fetcher(
        url: str, method: str, headers: dict[str, str], body: str | None, timeout: int
    ) -> dict[str, Any]:
        seen.append(url)
        if "apihub/api/home/new" in url:
            return {"retcode": 0, "message": "OK", "data": {"official": {"data": []}}}
        return {"retcode": 0, "message": "OK", "data": {"list": []}}

    client = HygMiyousheClient(fetcher=fetcher)
    asyncio.run(client.fetch_news(5))
    assert len(seen) == 3
    for url in seen:
        parsed = parse_qsl(urlsplit(url).query, keep_blank_values=True)
        keys = [key for key, _ in parsed]
        assert len(keys) == len(set(keys)), f"duplicate query keys in {url}"

    home = next(url for url in seen if "apihub/api/home/new" in url)
    assert dict(parse_qsl(urlsplit(home).query, keep_blank_values=True)) == {
        "gids": "10",
        "parts": "1,3,4",
        "device": "OnePlus IN2025",
        "cpu": "placeholder",
        "version": "3",
    }
    official = next(
        url for url in seen if "getForumPostList" in url and "forum_id=950" not in url
    )
    assert dict(parse_qsl(urlsplit(official).query, keep_blank_values=True)) == {
        "forum_id": "949",
        "gids": "10",
        "is_good": "false",
        "is_hot": "false",
        "page_size": "5",
        "sort_type": "1",
    }
    market = next(url for url in seen if "forum_id=950" in url)
    assert dict(parse_qsl(urlsplit(market).query, keep_blank_values=True)) == {
        "forum_id": "950",
        "gids": "10",
        "is_good": "false",
        "is_hot": "true",
        "page_size": "4",
        "sort_type": "1",
    }
