"""Endpoint router and device fingerprint payload builder for Petit Planet Miyoushe API."""

from __future__ import annotations

import json
import secrets
import time
import uuid
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from .constants import (
    BBS_API,
    HYG_BBS_FORUM_OFFICIAL,
    HYG_BBS_GIDS,
    HYG_GAME_BIZ_CN,
    HYG_GAME_BIZ_OS,
    HYG_LUNA_HOME_API,
    HYG_LUNA_INFO_API,
    HYG_LUNA_OS_API,
    HYG_LUNA_SIGN_API,
    HYG_SDK_OS_URL,
    HYG_SDK_URL,
    HYG_SERVER_CN,
    HYG_SIGN_ACT_ID,
    HYG_SIGN_ACT_ID_OS,
    HYG_SIGN_GAME,
    NEW_URL,
    OLD_URL,
    OS_ACCOUNT_API,
    OS_HOST,
    OS_PUBLIC_DATA_API,
    OS_RECORD_HOST,
    PUBLIC_DATA_API,
)

DEFAULT_DEVICE_CFG: dict[str, str] = {
    "productName": "XQ-BC52_EEA",
    "productType": "XQ-BC52",
    "modelName": "XQ-BC52",
    "osVersion": "13",
    "deviceInfo": "Sony/XQ-BC52_EEA/XQ-BC52:13/61.2.A.0.472A/061002A0000472A0046651803:user/release-keys",
    "board": "lahaina",
}


def _generate_seed(length: int = 19) -> str:
    return "".join(secrets.choice("0123456789abcdef") for _ in range(length))


@dataclass
class EndpointSpec:
    url: str
    query: str = ""
    body: dict[str, Any] | None = None
    headers: dict[str, str] = field(default_factory=dict)
    no_ds: bool = False
    ds_salt: str = ""
    reserved: bool = False


class HygApiTool:
    """Builds CN/OS URL maps and device payloads aligned with Petitopia/Planet-Plugin."""

    def __init__(
        self,
        uid: str,
        server: str = HYG_SERVER_CN,
        *,
        game_biz: str | None = None,
        bbs_base_url: str | None = None,
        device_cfg: dict[str, Any] | None = None,
        endpoint_overrides: dict[str, dict[str, Any]] | None = None,
    ) -> None:
        self.uid = str(uid or "")
        self.server = server or HYG_SERVER_CN
        self.uuid = str(uuid.uuid4())
        self.device_cfg = {**DEFAULT_DEVICE_CFG, **(device_cfg or {})}
        self.endpoint_overrides = dict(endpoint_overrides or {})
        bbs_root = (bbs_base_url or BBS_API).rstrip("/")

        if self.is_cn_server():
            self.game_biz = game_biz or HYG_GAME_BIZ_CN
            self.host = f"{OLD_URL}/"
            self.host_record = f"{NEW_URL}/"
            self.host_public_data = f"{PUBLIC_DATA_API}/"
            self.host_bbs = f"{bbs_root}/"
            self.account_api_os = ""
        else:
            self.game_biz = game_biz or HYG_GAME_BIZ_OS
            self.host = f"{OS_HOST}/"
            self.host_record = f"{OS_RECORD_HOST}/"
            self.host_public_data = f"{OS_PUBLIC_DATA_API}/"
            self.host_bbs = f"{bbs_root}/"
            self.account_api_os = f"{OS_ACCOUNT_API}/"

        self.hyg_url_map = self._build_base_hyg_map()

    def is_cn_server(self) -> bool:
        return self.server == HYG_SERVER_CN

    def _build_sign_endpoints(self, act_id: str | None = None) -> dict[str, EndpointSpec]:
        is_cn = self.is_cn_server()
        activity = act_id if act_id is not None else (HYG_SIGN_ACT_ID if is_cn else HYG_SIGN_ACT_ID_OS)
        query = f"lang=zh-cn&act_id={activity}"
        headers = {"x-rpc-signgame": HYG_SIGN_GAME}
        sign_body: dict[str, Any] = {"act_id": activity, "lang": "zh-cn"}
        if is_cn:
            sign_body = {"act_id": activity, "region": self.server, "uid": self.uid, "lang": "zh-cn"}
        return {
            "hygSignHome": EndpointSpec(
                url=HYG_LUNA_HOME_API if is_cn else f"{HYG_LUNA_OS_API}/home",
                query=query,
                no_ds=True,
                headers=dict(headers),
            ),
            "hygSignInfo": EndpointSpec(
                url=HYG_LUNA_INFO_API if is_cn else f"{HYG_LUNA_OS_API}/info",
                query=f"{query}&region={self.server}&uid={self.uid}" if is_cn else query,
                headers=dict(headers),
            ),
            "hygSign": EndpointSpec(
                url=HYG_LUNA_SIGN_API if is_cn else f"{HYG_LUNA_OS_API}/sign",
                body=sign_body,
                headers=dict(headers),
            ),
        }

    def _build_base_hyg_map(self) -> dict[str, EndpointSpec]:
        bbs_headers = {
            "Referer": "https://www.miyoushe.com/",
            "Origin": "https://www.miyoushe.com",
            "x-rpc-client_type": "4",
        }
        endpoints: dict[str, EndpointSpec] = {
            "hygUser": EndpointSpec(
                url=f"{self.host}binding/api/getUserGameRolesByCookie",
                query=f"game_biz={self.game_biz}&region={self.server}&game_uid={self.uid}",
            ),
            "hygUserList": EndpointSpec(
                url=f"{self.host}binding/api/getUserGameRolesByCookie",
                query=f"game_biz={self.game_biz}",
            ),
            "gameRecordCard": EndpointSpec(
                url=f"{self.host_record}game_record/app/card/wapi/getGameRecordCard",
            ),
            "bbsForumPosts": EndpointSpec(
                url=f"{self.host_bbs}post/wapi/getForumPostList",
                query=f"forum_id={HYG_BBS_FORUM_OFFICIAL}&gids={HYG_BBS_GIDS}&is_good=false&is_hot=false&page_size=10&sort_type=1",
                no_ds=True,
            ),
            "bbsHomeNew": EndpointSpec(
                url=f"{self.host_bbs}apihub/api/home/new",
                query=f"gids={HYG_BBS_GIDS}&parts=1%2C3%2C4&device=OnePlus%20IN2025&cpu=placeholder&version=3",
                no_ds=True,
            ),
            "bbsUserFullInfo": EndpointSpec(
                url=f"{self.host_bbs}user/wapi/getUserFullInfo",
                no_ds=True,
                headers=dict(bbs_headers),
            ),
            "bbsSearchUser": EndpointSpec(
                url=f"{self.host_bbs}user/wapi/searchUser",
                no_ds=True,
                headers=dict(bbs_headers),
            ),
            "bbsPostFull": EndpointSpec(
                url=f"{self.host_bbs}post/wapi/getPostFull",
                no_ds=True,
                headers=dict(bbs_headers),
            ),
            "hygIndex": EndpointSpec(
                url=f"{self.host}event/game_record_hyg/api/hyg/index",
                query=f"uid={self.uid}&region={self.server}",
            ),
            "hygRoleBasicInfo": EndpointSpec(
                url=f"{self.host}event/game_record_hyg/api/hyg/role/basicInfo",
                query=f"uid={self.uid}&region={self.server}",
            ),
            "hygNpcBasic": EndpointSpec(
                url=f"{self.host}event/game_record_hyg/api/hyg/npc/basic",
                query=f"uid={self.uid}&region={self.server}",
            ),
            # @reserved placeholder endpoints
            "hygNote": EndpointSpec(
                url=f"{self.host_record}event/game_record_hyg/api/hyg/note",
                query=f"role_id={self.uid}&server={self.server}",
                reserved=True,
            ),
            "hygMonthly": EndpointSpec(
                url=f"{self.host}event/hyg_ledger/month_info",
                query=f"uid={self.uid}&region={self.server}",
                reserved=True,
            ),
        }
        endpoints.update(self._build_sign_endpoints())
        return endpoints

    def get_url_map(self, data: dict[str, Any] | None = None) -> dict[str, EndpointSpec]:
        req = data or {}
        product_name = str(req.get("productName") or self.device_cfg.get("productName") or "XQ-BC52_EEA")
        device_type = str(req.get("deviceType") or self.device_cfg.get("productType") or "XQ-BC52")
        model_name = str(req.get("modelName") or self.device_cfg.get("modelName") or "XQ-BC52")
        oaid = str(req.get("oaid") or self.uuid)
        os_version = str(req.get("osVersion") or self.device_cfg.get("osVersion") or "13")
        device_info = str(req.get("deviceInfo") or self.device_cfg.get("deviceInfo") or DEFAULT_DEVICE_CFG["deviceInfo"])
        board = str(req.get("board") or self.device_cfg.get("board") or "lahaina")

        parts = device_info.split("/")
        device_brand = parts[0] if parts and parts[0] else "Sony"
        device_display = parts[3] if len(parts) > 3 and parts[3] else "61.2.A.0.472A"
        now_ms = str(int(time.time() * 1000))

        if self.is_cn_server():
            device_endpoints: dict[str, EndpointSpec] = {
                "getFp": EndpointSpec(
                    url=f"{self.host_public_data}device-fp/api/getFp",
                    body={
                        "app_name": "bbs_cn",
                        "bbs_device_id": self.uuid,
                        "device_fp": "38d805c20d53d",
                        "device_id": "cc57c40f763ae4cc",
                        "ext_fields": json.dumps(
                            {
                                "proxyStatus": 1,
                                "isRoot": 0,
                                "romCapacity": "768",
                                "deviceName": model_name,
                                "productName": product_name,
                                "romRemain": "657",
                                "hostname": "BuildHost",
                                "screenSize": "1096x2434",
                                "isTablet": 0,
                                "aaid": self.uuid,
                                "model": model_name,
                                "brand": device_brand,
                                "hardware": "qcom",
                                "deviceType": device_type,
                                "devId": "REL",
                                "serialNumber": "unknown",
                                "sdCapacity": 224845,
                                "buildTime": "1692775759000",
                                "buildUser": "BuildUser",
                                "simState": 1,
                                "ramRemain": "115803",
                                "appUpdateTimeDiff": 1794929333391,
                                "deviceInfo": device_info,
                                "vaid": self.uuid,
                                "buildType": "user",
                                "sdkVersion": "33",
                                "ui_mode": "UI_MODE_TYPE_NORMAL",
                                "isMockLocation": 0,
                                "cpuType": "arm64-v8a",
                                "isAirMode": 0,
                                "ringMode": 2,
                                "chargeStatus": 1,
                                "manufacturer": device_brand,
                                "emulatorStatus": 0,
                                "appMemory": "768",
                                "osVersion": os_version,
                                "vendor": "unknown",
                                "accelerometer": "1.8478572x6.262017x7.4356966",
                                "sdRemain": 115675,
                                "buildTags": "release-keys",
                                "packageName": "com.mihoyo.hyperion",
                                "networkType": "WiFi",
                                "oaid": oaid,
                                "debugStatus": 1,
                                "ramCapacity": "224845",
                                "magnetometer": "-28.593752x2.775x80.7375",
                                "display": device_display,
                                "appInstallTimeDiff": 1740498108042,
                                "packageVersion": "2.44.0",
                                "gyroscope": "0.0030543238x-0.004123337x0.007788526",
                                "batteryStatus": 88,
                                "hasKeyboard": 0,
                                "board": board,
                            },
                            separators=(",", ":"),
                        ),
                        "platform": "2",
                        "seed_id": self.uuid,
                        "seed_time": now_ms,
                    },
                    no_ds=True,
                ),
                "hygAuthKey": EndpointSpec(
                    url=f"{self.host}binding/api/genAuthKey",
                    body={
                        "auth_appid": "webview_gacha",
                        "game_biz": self.game_biz,
                        "game_uid": self.uid,
                        "region": self.server,
                    },
                    ds_salt="web",
                ),
                "deviceLogin": EndpointSpec(
                    url=f"{self.host_bbs}apihub/api/deviceLogin",
                    body={
                        "app_version": "2.118.1",
                        "device_id": req.get("deviceId"),
                        "device_name": f"{device_brand}{model_name}",
                        "os_version": "33",
                        "platform": "Android",
                        "registration_id": _generate_seed(19),
                    },
                ),
                "saveDevice": EndpointSpec(
                    url=f"{self.host_bbs}apihub/api/saveDevice",
                    body={
                        "app_version": "2.118.1",
                        "device_id": req.get("deviceId"),
                        "device_name": f"{device_brand}{model_name}",
                        "os_version": "33",
                        "platform": "Android",
                        "registration_id": _generate_seed(19),
                    },
                ),
            }
        else:
            device_endpoints = {
                "getFp": EndpointSpec(
                    url=f"{self.host_public_data}device-fp/api/getFp",
                    body={
                        "app_name": "bbs_oversea",
                        "device_fp": "38d7f4c72b736",
                        "device_id": "cc57c40f763ae4cc",
                        "ext_fields": json.dumps(
                            {
                                "proxyStatus": 1,
                                "isRoot": 0,
                                "romCapacity": "768",
                                "deviceName": model_name,
                                "productName": product_name,
                                "romRemain": "738",
                                "hostname": "BuildHost",
                                "screenSize": "1096x2434",
                                "isTablet": 0,
                                "model": model_name,
                                "brand": device_brand,
                                "hardware": "qcom",
                                "deviceType": device_type,
                                "devId": "REL",
                                "serialNumber": "unknown",
                                "sdCapacity": 224845,
                                "buildTime": "1692775759000",
                                "buildUser": "BuildUser",
                                "simState": 1,
                                "ramRemain": "115710",
                                "appUpdateTimeDiff": 1794929519098,
                                "deviceInfo": device_info,
                                "buildType": "user",
                                "sdkVersion": "33",
                                "ui_mode": "UI_MODE_TYPE_NORMAL",
                                "isMockLocation": 0,
                                "cpuType": "arm64-v8a",
                                "isAirMode": 0,
                                "ringMode": 2,
                                "app_set_id": self.uuid,
                                "chargeStatus": 3,
                                "manufacturer": device_brand,
                                "emulatorStatus": 0,
                                "appMemory": "768",
                                "osVersion": os_version,
                                "vendor": "unknown",
                                "accelerometer": "0.2865405x7.4273214x6.939784",
                                "sdRemain": 115582,
                                "buildTags": "release-keys",
                                "packageName": "com.mihoyo.hoyolab",
                                "networkType": "WiFi",
                                "debugStatus": 1,
                                "ramCapacity": "224845",
                                "magnetometer": "13.81875x-14.6625x82.443756",
                                "display": device_display,
                                "appInstallTimeDiff": 1740498134990,
                                "packageVersion": "2.44.0",
                                "gyroscope": "-0.20586143x-0.11514801x-0.019089524",
                                "batteryStatus": 88,
                                "hasKeyboard": 0,
                                "board": board,
                            },
                            separators=(",", ":"),
                        ),
                        "hoyolab_device_id": self.uuid,
                        "platform": "2",
                        "seed_id": self.uuid,
                        "seed_time": now_ms,
                    },
                    no_ds=True,
                ),
                "AuthKeyByCookieToken": EndpointSpec(
                    url=f"{self.account_api_os}binding/api/genAuthKeyByCookieToken",
                    body={
                        "auth_appid": "webview_gacha",
                        "game_biz": self.game_biz,
                        "game_uid": self.uid,
                        "region": self.server,
                    },
                ),
            }

        cdkey_val = str(req.get("cdkey") or "").strip()
        sdk_host = HYG_SDK_URL if self.is_cn_server() else HYG_SDK_OS_URL
        cdkey_headers: dict[str, str] = {
            "Accept": "application/json",
            "x-rpc-client_type": "5",
            "x-rpc-game_biz": self.game_biz,
        }
        if self.is_cn_server():
            cdkey_headers["x-rpc-app_id"] = "bll8iq97cem8"

        base_map: dict[str, EndpointSpec] = {
            **device_endpoints,
            "hygGachaRecord": EndpointSpec(
                url=f"{self.host_record}event/game_record_hyg/api/hyg/gacha_record",
                query=(
                    f"lang=zh-cn&uid={self.uid}&region={self.server}"
                    f"&gacha_type={req.get('gachaType', req.get('type', ''))}&end_id={req.get('endId', 0)}"
                ),
                reserved=True,
            ),
            "hygExchangeCdkey": EndpointSpec(
                url=f"{sdk_host}/common/apicdkey/api/webExchangeCdkeyRisk",
                body={
                    "cdkey": cdkey_val,
                    "game_biz": self.game_biz,
                    "region": self.server,
                    "uid": self.uid,
                    "lang": "zh-cn",
                },
                headers=dict(cdkey_headers),
                no_ds=True,
            ),
            "hygExchangeCdkeyFallback": EndpointSpec(
                url=f"{sdk_host}/common/apicdkey/api/webExchangeCdkey",
                query=(
                    f"uid={self.uid}&region={self.server}&cdkey={quote(cdkey_val, safe='')}"
                    f"&game_biz={self.game_biz}&lang=zh-cn&t={now_ms}"
                ),
                headers=dict(cdkey_headers),
                no_ds=True,
            ),
            **self.hyg_url_map,
        }

        if req.get("actId") is not None:
            base_map.update(self._build_sign_endpoints(str(req["actId"])))

        merged_overrides = {**self.endpoint_overrides, **(req.get("endpointOverrides") or {})}
        for ep_key, patch in merged_overrides.items():
            if not isinstance(patch, dict):
                continue
            existing = base_map.get(ep_key)
            if existing is not None:
                base_map[ep_key] = EndpointSpec(
                    url=str(patch.get("url", existing.url)),
                    query=str(patch.get("query", existing.query)),
                    body=patch.get("body", existing.body),
                    headers={**existing.headers, **(patch.get("headers") or {})},
                    no_ds=bool(patch.get("no_ds", patch.get("noDs", existing.no_ds))),
                    ds_salt=str(patch.get("ds_salt", patch.get("dsSalt", existing.ds_salt))),
                    reserved=bool(patch.get("reserved", existing.reserved)),
                )
            elif patch.get("url"):
                base_map[ep_key] = EndpointSpec(
                    url=str(patch["url"]),
                    query=str(patch.get("query") or ""),
                    body=patch.get("body"),
                    headers=dict(patch.get("headers") or {}),
                    no_ds=bool(patch.get("no_ds", patch.get("noDs", False))),
                    ds_salt=str(patch.get("ds_salt", patch.get("dsSalt", ""))),
                    reserved=bool(patch.get("reserved", False)),
                )

        return base_map
