"""Miyoushe / HoYoLAB API client for Petit Planet (hyg_cn / hyg_global)."""

from __future__ import annotations

import hashlib
import json
import logging
import random
import re
import secrets
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any
from urllib.parse import quote

from ..http_client import AsyncHttpClient
from ..storage import redact_secrets
from .constants import (
    DS_SALT_CN,
    DS_SALT_OS,
    DS_SALT_WEB,
    HYG_BBS_GIDS,
    HYG_GAME_BIZ_CN,
    HYG_GAME_BIZ_OS,
    HYG_SERVER_CN,
)
from .errors import MysError
from .tool import DEFAULT_DEVICE_CFG, HygApiTool

logger = logging.getLogger("astrbot_plugin_planet")

_LTUID_V2_RE = re.compile(r"(?:^|;)\s*(?:ltuid_v2|account_id_v2)=(\d+)\s*(?=;|$)")
_LTUID_V1_RE = re.compile(r"(?:^|;)\s*(?:ltuid|account_id|stuid)=(\d+)\s*(?=;|$)")

MysFetcher = Callable[[str, str, dict[str, str], str | None, int], Awaitable[dict[str, Any]]]
CaptchaHandler = Callable[[dict[str, Any], str, dict[str, Any]], Awaitable[dict[str, Any] | None]]


def _random_alnum(length: int = 6) -> str:
    alphabet = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789"
    return "".join(secrets.choice(alphabet) for _ in range(length))


def _md5_hex(text: str) -> str:
    return hashlib.md5(text.encode("utf-8")).hexdigest()


@dataclass
class BuiltMysRequest:
    url: str
    method: str
    headers: dict[str, str]
    body: str | None = None
    reserved: bool = False


class MysHygApi:
    """Petit Planet Miyoushe / HoYoLAB API client with DS signing, region detection, and safe logging."""

    def __init__(
        self,
        uid: str | int = "0",
        cookie: str = "",
        *,
        server: str | None = None,
        game_biz: str | None = None,
        device: str | None = None,
        bbs_base_url: str | None = None,
        device_cfg: dict[str, Any] | None = None,
        timeout_ms: int = 10000,
        endpoint_overrides: dict[str, dict[str, Any]] | None = None,
        fetcher: MysFetcher | None = None,
        http_client: AsyncHttpClient | None = None,
        captcha_handler: CaptchaHandler | None = None,
    ) -> None:
        self.uid = str(uid if uid is not None else "")
        self.cookie = str(cookie or "")
        self.device_id = device or str(uuid.uuid4())
        self.device_cfg = {**DEFAULT_DEVICE_CFG, **(device_cfg or {})}
        self.timeout_ms = timeout_ms
        self._fetcher = fetcher
        self._http_client = http_client
        self._captcha_handler = captcha_handler
        self._memory_cache: dict[str, dict[str, Any]] = {}

        self.server = server or self.get_server()
        self.game_biz = game_biz or (HYG_GAME_BIZ_CN if self.server == HYG_SERVER_CN else HYG_GAME_BIZ_OS)
        self.api_tool = HygApiTool(
            self.uid,
            self.server,
            game_biz=self.game_biz,
            bbs_base_url=bbs_base_url,
            device_cfg=self.device_cfg,
            endpoint_overrides=endpoint_overrides,
        )

    @staticmethod
    def get_ltuid(cookie: str = "") -> str:
        ck = str(cookie or "")
        m = _LTUID_V2_RE.search(ck)
        if m:
            return m.group(1)
        m2 = _LTUID_V1_RE.search(ck)
        return m2.group(1) if m2 else ""

    def get_server(self) -> str:
        prefix = self.uid[:-8] if len(self.uid) > 8 else ""
        mapping = {
            "6": "prod_official_us",
            "7": "prod_official_eu",
            "8": "prod_official_asia",
            "9": "prod_official_cht",
            # Legacy ten-digit overseas UID mappings
            "10": "prod_gf_us",
            "15": "prod_gf_eu",
            "13": "prod_gf_jp",
            "17": "prod_gf_sg",
        }
        return mapping.get(prefix, HYG_SERVER_CN)

    def get_ds(self, query: str = "", body: str = "", *, timestamp: int | None = None, rand_int: int | None = None) -> str:
        salt = DS_SALT_CN if self.server == HYG_SERVER_CN else DS_SALT_OS
        t = int(time.time()) if timestamp is None else int(timestamp)
        r = random.randint(100000, 999999) if rand_int is None else int(rand_int)
        sign = _md5_hex(f"salt={salt}&t={t}&r={r}&b={body}&q={query}")
        return f"{t},{r},{sign}"

    def get_ds2(self, *, timestamp: int | None = None, rand_str: str | None = None) -> str:
        t = int(time.time()) if timestamp is None else int(timestamp)
        r = _random_alnum(6) if rand_str is None else rand_str
        sign = _md5_hex(f"salt={DS_SALT_WEB}&t={t}&r={r}")
        return f"{t},{r},{sign}"

    def get_headers(self, query: str = "", body: str = "") -> dict[str, str]:
        os_version = str(self.device_cfg.get("osVersion") or "13")
        model_name = str(self.device_cfg.get("modelName") or "XQ-BC52")
        device_info = str(self.device_cfg.get("deviceInfo") or DEFAULT_DEVICE_CFG["deviceInfo"])
        parts = device_info.split("/")
        device_display = parts[3] if len(parts) > 3 and parts[3] else "61.2.A.0.472A"

        if self.server == HYG_SERVER_CN:
            app_version = "2.118.1"
            ua = (
                f"Mozilla/5.0 (Linux; Android {os_version}; {model_name} Build/{device_display}; wv) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/111.0.5563.116 "
                f"Mobile Safari/537.36 miHoYoBBS/{app_version}"
            )
            origin = "https://act.mihoyo.com"
            referer = "https://act.mihoyo.com/"
        else:
            app_version = "4.23.0"
            ua = (
                f"Mozilla/5.0 (Linux; Android {os_version}; {model_name} Build/{device_display}; wv) "
                "AppleWebKit/537.36 (KHTML, like Gecko) Version/4.0 Chrome/111.0.5563.116 "
                f"Mobile Safari/537.36 miHoYoBBSOversea/{app_version}"
            )
            origin = "https://act.hoyolab.com"
            referer = "https://act.hoyolab.com/"

        return {
            "x-rpc-app_version": app_version,
            "User-Agent": ua,
            "x-rpc-sys_version": os_version,
            "x-rpc-client_type": "2",
            "x-rpc-channel": "mihoyo",
            "Referer": referer,
            "DS": self.get_ds(query, body),
            "Origin": origin,
        }

    def build_request(self, endpoint_type: str, data: dict[str, Any] | None = None) -> BuiltMysRequest | None:
        req_data = {**(data or {}), "deviceId": (data or {}).get("deviceId") or self.device_id}
        url_map = self.api_tool.get_url_map(req_data)
        target = url_map.get(endpoint_type)
        if target is None:
            return None

        url = target.url
        base_parts = [part for part in (target.query or "").split("&") if part]
        extra_parts: list[str] = []
        raw_extra = req_data.get("query")
        if raw_extra:
            if isinstance(raw_extra, dict):
                for k, v in raw_extra.items():
                    if v is None:
                        extra_parts.append(str(k))
                    elif isinstance(v, bool):
                        extra_parts.append(f"{k}={'true' if v else 'false'}")
                    elif isinstance(v, (list, tuple)):
                        for item in v:
                            extra_parts.append(f"{k}[]={item}")
                    else:
                        extra_parts.append(f"{k}={v}")
            else:
                extra_parts.extend(part for part in str(raw_extra).split("&") if part)
        # Merge overrides by key so callers can override endpoint defaults without duplicate query keys.
        extra_keys = {part.split("=", 1)[0] for part in extra_parts}
        merged_parts = [part for part in base_parts if part.split("=", 1)[0] not in extra_keys]
        merged_parts.extend(extra_parts)
        ds_query = "&".join(merged_parts)
        if ds_query:
            url += f"&{ds_query}" if "?" in url else f"?{ds_query}"

        body_obj = dict(target.body) if target.body is not None else None
        body_str = json.dumps(body_obj, ensure_ascii=False, separators=(",", ":")) if body_obj is not None else ""

        headers = self.get_headers(ds_query, body_str)
        if target.headers:
            headers.update(target.headers)
        if isinstance(req_data.get("headers"), dict):
            headers.update(req_data["headers"])
        if req_data.get("deviceFp"):
            headers["x-rpc-device_fp"] = str(req_data["deviceFp"])
        if self.cookie:
            headers["cookie"] = self.cookie
        if req_data.get("deviceId"):
            headers["x-rpc-device_id"] = str(req_data["deviceId"])

        device_info = str(req_data.get("deviceInfo") or self.device_cfg.get("deviceInfo") or DEFAULT_DEVICE_CFG["deviceInfo"])
        model_name = str(req_data.get("modelName") or self.device_cfg.get("modelName") or "XQ-BC52")
        parts = device_info.split("/")
        device_brand = parts[0] if parts and parts[0] else "Sony"
        headers["x-rpc-device_name"] = f"{device_brand} {model_name}"
        headers["x-rpc-device_model"] = model_name
        headers["x-rpc-csm_source"] = "myself"

        if endpoint_type == "hygAuthKey":
            headers["DS"] = self.get_ds2()
            headers["Host"] = "api-takumi.mihoyo.com"
        elif target.ds_salt == "web":
            headers["DS"] = self.get_ds2()
        elif not target.ds_salt:
            headers["DS"] = self.get_ds(ds_query, body_str)

        if target.no_ds:
            headers.pop("DS", None)
            if body_obj is not None and endpoint_type != "hygExchangeCdkey" and req_data.get("deviceId"):
                body_obj["device_id"] = str(req_data["deviceId"])
                body_str = json.dumps(body_obj, ensure_ascii=False, separators=(",", ":"))

        method = "POST" if body_obj is not None else "GET"
        if method == "POST":
            headers["Content-Type"] = "application/json"

        return BuiltMysRequest(
            url=url,
            method=method,
            headers=headers,
            body=body_str if method == "POST" else None,
            reserved=bool(target.reserved),
        )

    async def check_code(
        self,
        res: dict[str, Any] | None,
        endpoint_type: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        if not isinstance(res, dict):
            raise RuntimeError("米游社接口返回数据为空")
        try:
            retcode = int(res.get("retcode", -1))
        except (TypeError, ValueError):
            retcode = -1
        res["retcode"] = retcode

        if str(retcode) in ("1034", "10035", "10041") and self._captcha_handler is not None:
            logger.info("[HYG] UID:%s encountered captcha (%s), invoking captcha handler", self.uid, retcode)
            recovered = await self._captcha_handler(res, endpoint_type, data or {})
            if isinstance(recovered, dict):
                res = recovered
                try:
                    retcode = int(res.get("retcode", retcode))
                except (TypeError, ValueError):
                    pass
                res["retcode"] = retcode

        if retcode == 0:
            return res
        raise MysError(retcode, self.uid, res)

    async def get_data(
        self,
        endpoint_type: str,
        data: dict[str, Any] | None = None,
        *,
        cached: bool = False,
    ) -> dict[str, Any]:
        req_data = dict(data or {})
        built = self.build_request(endpoint_type, req_data)
        if built is None:
            raise ValueError(f"[HYG] 未知米游社接口类型：{endpoint_type}")

        cache_key = f"{endpoint_type}:{built.url}:{built.body or ''}"
        if cached and cache_key in self._memory_cache:
            return self._memory_cache[cache_key]

        if self._fetcher is not None:
            res = await self._fetcher(
                built.url,
                built.method,
                built.headers,
                built.body,
                self.timeout_ms,
            )
        else:
            client = self._http_client or AsyncHttpClient(default_timeout_ms=self.timeout_ms)
            owns_client = self._http_client is None
            try:
                http_res = await client.fetch_json(
                    built.url,
                    method=built.method,
                    headers=built.headers,
                    body=built.body,
                    timeout_ms=self.timeout_ms,
                )
            finally:
                if owns_client:
                    await client.close()

            if isinstance(http_res.data, dict):
                res = http_res.data
            elif http_res.ok:
                res = {"retcode": 0, "message": "OK", "data": http_res.data}
            else:
                raise RuntimeError(redact_secrets(http_res.error or f"米游社请求失败 (HTTP {http_res.status})"))

        checked = await self.check_code(res, endpoint_type, req_data)
        if cached:
            self._memory_cache[cache_key] = checked
        return checked

    async def get_user_game_roles(self, list_all: bool = False) -> dict[str, Any]:
        return await self.get_data("hygUserList" if list_all else "hygUser")

    async def get_game_record_card(self, ltuid: str | None = None) -> dict[str, Any]:
        uid = ltuid or self.get_ltuid(self.cookie)
        if not uid:
            raise ValueError("[HYG] 缺少米游社 UID (ltuid)，请先绑定 Cookie")
        return await self.get_data("gameRecordCard", {"query": {"uid": uid}})

    async def get_bbs_user_full_info(self, mys_uid: str) -> dict[str, Any]:
        return await self.get_data("bbsUserFullInfo", {"query": {"uid": mys_uid, "gids": HYG_BBS_GIDS}})

    async def search_bbs_user(self, keyword: str) -> dict[str, Any]:
        return await self.get_data("bbsSearchUser", {"query": {"keyword": quote(keyword, safe=""), "gids": HYG_BBS_GIDS}})

    async def get_hyg_index(self) -> dict[str, Any]:
        return await self.get_data("hygIndex")

    async def get_hyg_role_basic_info(self) -> dict[str, Any]:
        return await self.get_data("hygRoleBasicInfo")

    async def get_hyg_npc_basic(self) -> dict[str, Any]:
        return await self.get_data("hygNpcBasic")

    async def get_sign_home(self, act_id: str | None = None) -> dict[str, Any]:
        return await self.get_data("hygSignHome", {"actId": act_id} if act_id is not None else {})

    async def get_sign_info(self, act_id: str | None = None) -> dict[str, Any]:
        return await self.get_data("hygSignInfo", {"actId": act_id} if act_id is not None else {})

    async def sign(self, act_id: str | None = None) -> dict[str, Any]:
        return await self.get_data("hygSign", {"actId": act_id} if act_id is not None else {})

    async def exchange_cdkey(self, cdkey: str) -> dict[str, Any]:
        code = str(cdkey or "").strip()
        if not code:
            raise ValueError("[HYG] 兑换码不能为空")
        try:
            return await self.get_data("hygExchangeCdkey", {"cdkey": code})
        except MysError:
            raise
        except Exception:
            return await self.get_data("hygExchangeCdkeyFallback", {"cdkey": code})

    async def get_device_fp(self) -> dict[str, Any]:
        return await self.get_data("getFp")

    async def device_login(self, device_id: str | None = None) -> dict[str, Any]:
        return await self.get_data("deviceLogin", {"deviceId": device_id} if device_id else {})

    async def save_device(self, device_id: str | None = None) -> dict[str, Any]:
        return await self.get_data("saveDevice", {"deviceId": device_id} if device_id else {})
