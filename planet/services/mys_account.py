"""Miyoushe personal account service layer (fully implemented, strictly gated by config.enable_mys_account_commands).

SECURITY NOTES:
- Never log raw Cookie strings, tokens, or credentials.
- Cookies are persisted in an isolated 0600 file via AccountService.
- User-facing command routing and LLM tools MUST NOT expose this service when
  `config.enable_mys_account_commands` is False (the default).
"""

from __future__ import annotations

import asyncio
import re
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from ..http_client import AsyncHttpClient
from ..models.types import RedeemCode, ReservedAccountNote, ReservedGachaSummary
from ..mysapi import (
    HYG_GAME_BIZ_CN,
    HYG_GAME_ID,
    HYG_SERVER_CN,
    HYG_SIGN_ACT_ID,
    MysError,
    MysHygApi,
)
from ..sources.manager import DataSourceManager
from ..storage import redact_secrets
from .account import AccountService
from .catalog import CatalogService

ROLE_PROBE_SERVERS = (HYG_SERVER_CN, "prod_official_asia")

MysApiFactory = Callable[..., MysHygApi]


@dataclass
class ResolvedHygContext:
    ok: bool
    reason: str = ""
    uid: str = ""
    cookie: str = ""
    mys_uid: str = ""
    game_name: str = ""
    region: str = ""
    device: str = ""
    api: MysHygApi | None = None
    role: dict[str, Any] | None = None


def classify_redeem_error(err: Exception) -> tuple[str, str, str]:
    """Return (kind, label, detail) for cdkey exchange errors."""
    code = err.code if isinstance(err, MysError) else None
    if isinstance(err, MysError):
        raw_result = err.result if isinstance(err.result, dict) else {}
        raw_message = raw_result.get("message")
        raw_msg = redact_secrets(str(raw_message or "")).strip()
    else:
        raw_msg = redact_secrets(str(err or "")).strip()

    if code in (-2017, -2018):
        return "already", "已使用", raw_msg or "兑换码已被使用或已兑换过同类型礼包"
    if code == -2001:
        return "invalid", "已过期", raw_msg or "兑换码已过期"
    if code in (-2003, -2004):
        return "invalid", "无效码", raw_msg or "无效的兑换码"
    if code in (-1071, -100) or re.search(r"(登录|login|cookie)", raw_msg, re.I):
        return "auth", "登录失效", "米游社 Cookie 已失效，请重新绑定 Cookie"
    if code == -2016:
        return "ratelimit", "请求频繁", raw_msg or "兑换过于频繁，请稍后再试"
    return "error", "失败", raw_msg or "未知错误"


def is_code_compatible_with_server(code: RedeemCode, *, is_cn: bool) -> bool:
    server_text = f"{code.server} {code.origin}".strip()
    is_os_only = bool(re.search(r"国际|海外|global|\bos\b", server_text, re.I))
    is_cn_only = bool(re.search(r"国服|\bcn\b", server_text, re.I))
    if is_cn:
        return not is_os_only
    return is_os_only or (not is_cn_only and not code.server and code.origin != "官方")


class MysAccountService:
    """Complete underlying Miyoushe personal account service (bind CK, profile, sign, cdkey, reserved)."""

    def __init__(
        self,
        account_service: AccountService,
        catalog_service: CatalogService,
        source_manager: DataSourceManager,
        http_client: AsyncHttpClient,
        *,
        device_cfg: dict[str, Any] | None = None,
        api_factory: MysApiFactory | None = None,
        batch_delay_sec: float = 6.0,
    ) -> None:
        self.accounts = account_service
        self.catalog = catalog_service
        self.source_manager = source_manager
        self.http = http_client
        self.device_cfg = device_cfg or {}
        self._api_factory = api_factory
        self.batch_delay_sec = max(0.0, float(batch_delay_sec))

    def create_api(
        self,
        uid: str = "0",
        cookie: str = "",
        *,
        server: str | None = None,
        device: str | None = None,
    ) -> MysHygApi:
        if self._api_factory is not None:
            return self._api_factory(uid, cookie, server=server, device=device)
        return MysHygApi(
            uid,
            cookie,
            server=server,
            device=device,
            device_cfg=self.device_cfg,
            http_client=self.http,
        )

    @staticmethod
    def _extract_roles(res: dict[str, Any]) -> list[dict[str, Any]]:
        rows = (res.get("data") or {}).get("list")
        if not isinstance(rows, list):
            return []
        return [r for r in rows if isinstance(r, dict) and r.get("game_uid")]

    async def _fetch_verified_roles(self, api: MysHygApi) -> list[dict[str, Any]]:
        res = await api.get_user_game_roles(list_all=True)
        if res.get("retcode") != 0 or not isinstance((res.get("data") or {}).get("list"), list):
            raise RuntimeError("无法验证米游社角色列表")
        return self._extract_roles(res)

    async def resolve_user_context(self, user_id: str) -> ResolvedHygContext:
        local = self.accounts.get_mys_bind(user_id)
        if not local or not local.cookie:
            return ResolvedHygContext(
                ok=False,
                reason="未检测到米游社 Cookie，请私聊发送「p绑定ck <Cookie>」。",
            )
        mys_uid = local.mys_uid or MysHygApi.get_ltuid(local.cookie)
        active = self.accounts.get_active(user_id)
        target_uid = active.uid if active else ""
        servers: list[str | None]
        if target_uid:
            servers = [active.region if (active and active.region) else (local.region or None)]
        else:
            seen_s: list[str | None] = []
            for s in ([local.region] if local.region else []) + list(ROLE_PROBE_SERVERS):
                if s not in seen_s:
                    seen_s.append(s)
            servers = seen_s

        for srv in servers:
            probe = self.create_api(target_uid or "0", local.cookie, server=srv, device=local.device_id or None)
            try:
                roles = await self._fetch_verified_roles(probe)
            except Exception:
                roles = []
            if target_uid:
                role = next((r for r in roles if str(r.get("game_uid")) == target_uid), None)
            else:
                role = next((r for r in roles if r.get("is_chosen")), roles[0] if roles else None)
            if role:
                uid = str(role["game_uid"])
                region = str(role.get("region") or probe.server)
                api = self.create_api(uid, local.cookie, server=region, device=local.device_id or None)
                return ResolvedHygContext(
                    ok=True,
                    uid=uid,
                    cookie=local.cookie,
                    mys_uid=mys_uid,
                    game_name=str(role.get("nickname") or (active.game_name if active and active.uid == uid else "")),
                    region=api.server,
                    device=local.device_id,
                    api=api,
                    role=role,
                )

        if target_uid:
            return ResolvedHygContext(
                ok=False,
                reason=f"未找到可用于星布谷地 UID {target_uid} 的 Cookie，请重新私聊发送「p绑定ck <Cookie>」。",
            )
        return ResolvedHygContext(
            ok=False,
            reason="未能确认米游社 Cookie 对应的星布谷地角色，请私聊重新发送「p绑定ck <Cookie>」。",
        )

    async def bind_cookie(self, user_id: str, cookie: str, *, is_group: bool = False, nickname: str = "") -> dict[str, Any]:
        ck = (cookie or "").strip()
        if not ck:
            return {"ok": False, "text": "用法：p绑定ck <米游社Cookie>（建议私聊发送）"}
        ltuid = MysHygApi.get_ltuid(ck)
        if not ltuid:
            return {"ok": False, "text": "Cookie 格式无效：未检测到 ltuid / account_id / stuid 字段，请检查后重试。"}

        roles: list[dict[str, Any]] = []
        verified = False
        verified_server = ""
        for srv in ROLE_PROBE_SERVERS:
            try:
                roles = await self._fetch_verified_roles(self.create_api("0", ck, server=srv))
                verified = True
                if roles:
                    verified_server = srv
                    break
            except Exception:
                # Never overwrite existing binding or expose upstream credential text.
                continue

        if not verified:
            return {
                "ok": False,
                "text": "无法验证米游社 Cookie，未修改原有绑定。请检查 Cookie 是否有效，或稍后私聊重试。",
            }

        chosen = next((r for r in roles if r.get("is_chosen")), roles[0] if roles else None)
        self.accounts.set_mys_bind(
            user_id,
            cookie=ck,
            mys_uid=ltuid,
            region=str(chosen.get("region") or verified_server) if chosen else "",
            level=int(chosen["level"]) if chosen and chosen.get("level") is not None else None,
        )

        for role in roles:
            uid = str(role.get("game_uid") or "").strip()
            if not uid:
                continue
            self.accounts.upsert_binding(
                user_id,
                game_name=str(role.get("nickname") or "星布谷地旅人"),
                uid=uid,
                nickname=nickname,
                region=str(role.get("region") or verified_server),
                region_name=str(role.get("region_name") or ""),
                level=int(role.get("level") or 0),
                set_active=bool(role.get("is_chosen")),
            )

        rows = [{"label": "米游社 UID", "value": ltuid}]
        if chosen:
            rows.append({"label": "星布谷地角色", "value": f"{chosen.get('nickname', '未知')} (UID {chosen.get('game_uid')})"})
            rows.append(
                {
                    "label": "区服 / 等级",
                    "value": f"{chosen.get('region_name') or chosen.get('region') or '国服'} · Lv.{chosen.get('level', '-')}",
                }
            )
        else:
            rows.append({"label": "角色同步", "value": "Cookie 已保存，但未检测到星布谷地角色。"})

        notice_lines = [
            "现在可以使用 p资料 / p战绩 / p签到。" if chosen else "请先在米游社绑定星布谷地角色，再使用资料、签到或兑换功能。"
        ]
        if is_group:
            notice_lines.append("出于账号安全考虑，建议立即撤回群内的 Cookie 消息，后续请私聊绑定。")
        notice = "\n".join(notice_lines)
        fallback = "\n".join(["【米游社 Cookie 绑定成功】", *(f"{r['label']}：{r['value']}" for r in rows), notice])
        return {
            "ok": True,
            "text": fallback,
            "template_data": {
                "enTitle": "MYS ACCOUNT",
                "title": "米游社账号绑定成功",
                "subtitle": f"{chosen.get('nickname')} · UID {chosen.get('game_uid')}" if chosen else f"米游社 UID {ltuid}",
                "sourceLabel": "米游社 API",
                "sections": [{"title": "绑定详情", "badge": "已同步角色" if chosen else "未检测到角色", "badgeType": "mint", "rows": rows}],
                "notice": notice,
            },
        }

    def unbind_cookie(self, user_id: str) -> str:
        ok = self.accounts.clear_mys_bind(user_id)
        return "已解除当前 QQ 的米游社 Cookie 绑定。" if ok else "你当前未绑定米游社 Cookie。"

    async def query_profile(
        self,
        *,
        target_user_id: str,
        arg: str = "",
        is_other: bool = False,
    ) -> dict[str, Any]:
        mys_uid = ""
        cookie = ""
        device = ""
        game_uid = ""
        game_region = ""
        hyg_card: dict[str, Any] | None = None
        hyg_role: dict[str, Any] | None = None
        user_info: dict[str, Any] | None = None
        first_err = ""

        if arg:
            if re.fullmatch(r"\d{5,12}", arg):
                mys_uid = arg
            else:
                try:
                    sres = await self.create_api("0").search_bbs_user(arg)
                    users = (sres.get("data") or {}).get("users") or []
                    if not users or not users[0].get("uid"):
                        return {"ok": False, "text": f"未在米游社搜索到昵称为「{arg}」的用户。"}
                    mys_uid = str(users[0]["uid"])
                except Exception as exc:
                    return {"ok": False, "text": f"搜索米游社用户失败：{redact_secrets(str(exc))}"}
            try:
                pub_res = await self.create_api("0").get_bbs_user_full_info(mys_uid)
                user_info = (pub_res.get("data") or {}).get("user_info")
            except Exception as exc:
                first_err = redact_secrets(str(exc))
        else:
            ctx = await self.resolve_user_context(target_user_id)
            if not ctx.ok or ctx.api is None:
                return {
                    "ok": False,
                    "text": (
                        "未能确认对方的星布谷地绑定，可使用「p资料 <米游社UID或昵称>」查询公开资料。"
                        if is_other
                        else ctx.reason
                    ),
                }
            cookie, mys_uid, game_uid, game_region, device = ctx.cookie, ctx.mys_uid, ctx.uid, ctx.region, ctx.device
            hyg_role = ctx.role
            try:
                card_res = await ctx.api.get_game_record_card(mys_uid)
                cards = (card_res.get("data") or {}).get("list") or []
                hyg_card = next(
                    (c for c in cards if int(c.get("game_id") or 0) == HYG_GAME_ID and str(c.get("game_role_id")) == game_uid),
                    None,
                )
            except Exception as exc:
                first_err = redact_secrets(str(exc))

        hyg_index: dict[str, Any] | None = None
        hyg_basic: dict[str, Any] | None = None
        if cookie and game_uid:
            api = self.create_api(game_uid, cookie, server=game_region or None, device=device or None)
            idx_r, basic_r = await asyncio.gather(
                api.get_hyg_index(),
                api.get_hyg_role_basic_info(),
                return_exceptions=True,
            )
            if isinstance(idx_r, dict):
                hyg_index = idx_r.get("data")
            if isinstance(basic_r, dict):
                hyg_basic = basic_r.get("data")

        if not any((user_info, hyg_card, hyg_role, hyg_index, hyg_basic)):
            return {"ok": False, "text": f"查询米游社资料失败：{first_err or '未获取到米游社资料'}"}

        raw_stats = [
            {"name": str(i.get("name") or "-"), "value": str(i.get("value") if i.get("value") is not None else "-")}
            for i in ((hyg_card or {}).get("data") or [])
            if isinstance(i, dict)
        ]

        def _find_stat(pat: str) -> str | None:
            return next((s["value"] for s in raw_stats if re.search(pat, s["name"])), None)

        login_days = _find_stat(r"入住天数|已入住") or (
            str(hyg_basic["cumulative_login_days"])
            if hyg_basic and hyg_basic.get("cumulative_login_days") is not None
            else "-"
        )
        neighbor_cnt = _find_stat(r"友邻") or (
            str(len(hyg_index["npc_list"])) if hyg_index and isinstance(hyg_index.get("npc_list"), list) else "-"
        )
        tree_level = (
            (hyg_basic or {}).get("planet_tree_level")
            or (hyg_role or {}).get("level")
            or (hyg_card or {}).get("level")
        )
        house_score = _find_stat(r"房屋评分") or "-"
        card_stats = (
            [
                {"name": "已入住", "value": f"{login_days}天".replace("天天", "天")},
                {"name": "入住友邻数", "value": str(neighbor_cnt)},
                {"name": "露卡树", "value": f"{tree_level}级" if tree_level is not None else "-"},
                {"name": "房屋评分", "value": str(house_score)},
            ]
            if (hyg_card or hyg_basic)
            else []
        )

        raw_galaxy = str((hyg_basic or {}).get("galaxy_name") or "").strip()
        galaxy_name = (raw_galaxy if raw_galaxy.endswith("星系") else f"{raw_galaxy}星系") if raw_galaxy else ""

        codex = (hyg_index or {}).get("codex")
        collection_summary = None
        category_stats: list[dict[str, str]] = []
        if isinstance(codex, dict):
            total_p = codex.get("total_progress") or {}
            collection_summary = {
                "title": "万象收藏",
                "score": str(codex["codex_score"]) if codex.get("codex_score") is not None else "",
                "collected": f"{total_p['cur']}/{total_p['total']}" if total_p.get("cur") is not None and total_p.get("total") is not None else "",
                "rate": f"{total_p['percent']}%" if total_p.get("percent") is not None else "",
            }
            category_stats = [
                {"name": str(i.get("name") or "-"), "value": f"{i.get('cur', 0)}/{i.get('total', 0)}"}
                for i in (codex.get("list") or [])
                if isinstance(i, dict)
            ]

        display_name = (
            (hyg_basic or {}).get("nickname")
            or (hyg_role or {}).get("nickname")
            or (hyg_card or {}).get("nickname")
            or (user_info or {}).get("nickname")
            or "星布谷地旅人"
        )
        display_region = (
            (hyg_role or {}).get("region_name")
            or (hyg_card or {}).get("region_name")
            or ("国服" if game_region == HYG_SERVER_CN else game_region)
        )
        display_level = (hyg_role or {}).get("level") or (hyg_card or {}).get("level") or tree_level

        title = f"{display_name} · 星布谷地名片"
        fb = [f"【{title}】"]
        if galaxy_name:
            fb.append(f"当前星系：{galaxy_name}")
        if game_uid:
            lvl_txt = f" · Lv.{display_level}" if display_level is not None else ""
            fb.append(f"角色：{display_name} (UID {game_uid} · {display_region or '国服'}{lvl_txt})")
        for s in card_stats:
            fb.append(f"  · {s['name']}：{s['value']}")
        if collection_summary:
            parts = [
                f"收藏值 {collection_summary['score']}" if collection_summary["score"] else "",
                f"已收集 {collection_summary['collected']}" if collection_summary["collected"] else "",
                f"收集度 {collection_summary['rate']}" if collection_summary["rate"] else "",
            ]
            fb.append(f"万象收藏：{' · '.join(p for p in parts if p)}")
        for s in category_stats:
            fb.append(f"  · {s['name']}：{s['value']}")

        return {
            "ok": True,
            "text": "\n".join(fb),
            "template_data": {
                "enTitle": "MYS PLANET PROFILE",
                "title": title,
                "subtitle": f"UID {game_uid} · {display_region}" if game_uid else f"米游社 UID {mys_uid}",
                "sourceLabel": "米游社战绩名片" if cookie else "米游社公开资料",
                "nickname": display_name,
                "galaxyName": galaxy_name,
                "cardStats": card_stats,
                "collectionSummary": collection_summary,
                "categoryStats": category_stats,
            },
        }

    async def sign_calendar(self, user_id: str) -> dict[str, Any]:
        ctx = await self.resolve_user_context(user_id)
        api = ctx.api if ctx.ok and ctx.api else self.create_api("0")
        try:
            home_res = await api.get_sign_home()
        except Exception as exc:
            return {"ok": False, "text": f"获取星布谷地签到奖励日历失败：{redact_secrets(str(exc))}"}

        sign_info: dict[str, Any] | None = None
        if ctx.ok and ctx.api:
            try:
                sign_info = (await ctx.api.get_sign_info()).get("data")
            except Exception:
                sign_info = None

        status_text = (
            f"今日已签到 · 本月累计 {sign_info.get('total_sign_day', 0)} 天"
            if sign_info and sign_info.get("is_sign")
            else (
                f"今日未签到 · 本月已签 {sign_info.get('total_sign_day', 0)} 天"
                if sign_info
                else "本月签到奖励预览（发送「p签到」即可打卡）"
            )
        )
        return self._build_sign_result(
            home=home_res.get("data") or {},
            sign_info=sign_info or {},
            uid=ctx.uid if ctx.ok else "",
            game_name=ctx.game_name if ctx.ok else "",
            just_signed=False,
            status_text=status_text,
        )

    async def daily_sign(self, user_id: str) -> dict[str, Any]:
        ctx = await self.resolve_user_context(user_id)
        if not ctx.ok or ctx.api is None:
            return {"ok": False, "text": ctx.reason}

        just_signed = False
        try:
            info_res = await ctx.api.get_sign_info()
            sign_info = dict(info_res.get("data") or {})
            if sign_info.get("is_sign"):
                status_text = f"今日已完成签到 · 本月累计 {sign_info.get('total_sign_day', 0)} 天"
            else:
                await ctx.api.sign()
                just_signed = True
                try:
                    refreshed = await ctx.api.get_sign_info()
                    sign_info = dict(refreshed.get("data") or sign_info)
                except Exception:
                    sign_info["is_sign"] = True
                    sign_info["total_sign_day"] = int(sign_info.get("total_sign_day") or 0) + 1
                status_text = f"签到成功！本月累计签到 {sign_info.get('total_sign_day', 1)} 天"
        except Exception as exc:
            return {"ok": False, "text": f"米游社签到失败：{redact_secrets(str(exc))}"}

        try:
            home = (await ctx.api.get_sign_home()).get("data") or {}
        except Exception:
            home = {}

        return self._build_sign_result(
            home=home,
            sign_info=sign_info,
            uid=ctx.uid,
            game_name=ctx.game_name,
            just_signed=just_signed,
            status_text=status_text,
        )

    @staticmethod
    def _build_sign_result(
        *,
        home: dict[str, Any],
        sign_info: dict[str, Any],
        uid: str,
        game_name: str,
        just_signed: bool,
        status_text: str,
    ) -> dict[str, Any]:
        awards_raw = home.get("awards") if isinstance(home.get("awards"), list) else []
        total_signed = int(sign_info.get("total_sign_day") or 0)
        is_signed_today = bool(sign_info.get("is_sign"))
        awards = []
        for idx, a in enumerate(awards_raw):
            day = idx + 1
            awards.append(
                {
                    "day": day,
                    "name": str(a.get("name") or "奖励"),
                    "cnt": int(a.get("cnt") or 1),
                    "icon": str(a.get("icon") or ""),
                    "signed": total_signed > 0 and day <= total_signed,
                    "isToday": (day == total_signed) if is_signed_today else (day == total_signed + 1),
                }
            )
        today_award = next((a for a in awards if a["isToday"]), awards[0] if awards else None)
        month = home.get("month") or datetime.now(timezone.utc).month
        title = f"星布谷地 · {month}月米游社签到"
        subtitle = f"{game_name + ' · ' if game_name else ''}UID {uid}" if uid else f"活动 ID {HYG_SIGN_ACT_ID}"
        fb = [f"【{title}】", status_text]
        if today_award:
            fb.append(f"今日奖励：{today_award['name']} ×{today_award['cnt']}")
        if awards:
            head = "、".join(f"D{a['day']} {a['name']}×{a['cnt']}" for a in awards[:5])
            fb.append(f"本月共 {len(awards)} 天奖励，前 5 天：{head}")
        return {
            "ok": True,
            "text": "\n".join(fb),
            "template_data": {
                "enTitle": "MYS DAILY SIGN",
                "title": title,
                "subtitle": subtitle,
                "sourceLabel": "米游社 luna/sign",
                "statusText": status_text,
                "justSigned": just_signed,
                "isSignedToday": is_signed_today,
                "totalSigned": total_signed,
                "todayAward": today_award,
                "awards": awards,
            },
        }

    async def redeem_single_code(self, user_id: str, cdkey: str) -> str:
        code = (cdkey or "").strip()
        if not code:
            return "用法：p兑换码使用 <兑换码>\n如需一键兑换所有可用官方兑换码，请发送：p一键兑换"
        ctx = await self.resolve_user_context(user_id)
        if not ctx.ok or ctx.api is None:
            return ctx.reason

        role_desc = f"{ctx.game_name} (UID {ctx.uid})" if ctx.game_name else f"UID {ctx.uid}"
        upper = code.upper()
        try:
            res = await ctx.api.exchange_cdkey(code)
            msg = str((res.get("data") or {}).get("msg") or "兑换成功，奖励已发放至游戏内邮箱。")
            used = self.accounts.get_used_cdkeys(ctx.uid)
            used.add(upper)
            self.accounts.save_used_cdkeys(ctx.uid, used)
            return f"【星布谷地兑换成功】\n角色：{role_desc}\n兑换码：{code}\n结果：{msg}"
        except Exception as exc:
            kind, label, detail = classify_redeem_error(exc)
            if kind == "already":
                used = self.accounts.get_used_cdkeys(ctx.uid)
                used.add(upper)
                self.accounts.save_used_cdkeys(ctx.uid, used)
            return f"【星布谷地兑换{label}】\n角色：{role_desc}\n兑换码：{code}\n原因：{detail}"

    async def redeem_all_codes(self, user_id: str) -> dict[str, Any]:
        ctx = await self.resolve_user_context(user_id)
        if not ctx.ok or ctx.api is None:
            return {"ok": False, "text": ctx.reason}

        active, _ = await self.catalog.get_active_codes()
        if not active:
            return {"ok": False, "text": "当前暂无生效中的官方兑换码。"}

        is_cn = ctx.region == HYG_SERVER_CN or ctx.api.game_biz == HYG_GAME_BIZ_CN
        targets = [c for c in active if is_code_compatible_with_server(c, is_cn=is_cn)]
        skipped = [c for c in active if not is_code_compatible_with_server(c, is_cn=is_cn)]
        if not targets:
            return {"ok": False, "text": f"当前暂无适用于{'国服' if is_cn else '国际服'}的生效兑换码。"}

        used = self.accounts.get_used_cdkeys(ctx.uid)
        results: list[dict[str, str]] = []
        pending = [c for c in targets if c.code.strip().upper() not in used]
        cached = [c for c in targets if c.code.strip().upper() in used]

        for item in cached:
            results.append(
                {
                    "code": item.code,
                    "reward": item.reward,
                    "status": "already",
                    "label": "已兑换(缓存)",
                    "detail": "此前已兑换，已自动跳过",
                }
            )

        auth_aborted = False
        dirty = False
        for idx, item in enumerate(pending):
            if idx > 0 and self.batch_delay_sec > 0:
                await asyncio.sleep(self.batch_delay_sec)
            try:
                resp = await ctx.api.exchange_cdkey(item.code)
                used.add(item.code.strip().upper())
                dirty = True
                results.append(
                    {
                        "code": item.code,
                        "reward": item.reward,
                        "status": "success",
                        "label": "兑换成功",
                        "detail": str((resp.get("data") or {}).get("msg") or "奖励已发放至游戏内邮箱"),
                    }
                )
            except Exception as exc:
                kind, label, detail = classify_redeem_error(exc)
                if kind == "auth":
                    auth_aborted = True
                    results.append(
                        {"code": item.code, "reward": item.reward, "status": "failed", "label": label, "detail": detail}
                    )
                    break
                if kind == "already":
                    used.add(item.code.strip().upper())
                    dirty = True
                results.append(
                    {
                        "code": item.code,
                        "reward": item.reward,
                        "status": "already" if kind == "already" else "failed",
                        "label": label,
                        "detail": detail,
                    }
                )

        if dirty:
            self.accounts.save_used_cdkeys(ctx.uid, used)

        ok_cnt = sum(1 for r in results if r["status"] == "success")
        already_cnt = sum(1 for r in results if r["status"] == "already")
        fail_cnt = sum(1 for r in results if r["status"] == "failed")
        icons = {"success": "✅", "already": "⏭️", "failed": "❌"}

        lines = [
            "【星布谷地 · 一键兑换结果】",
            f"角色：{ctx.game_name + ' · ' if ctx.game_name else ''}UID {ctx.uid} ({'国服' if is_cn else ctx.region})",
            f"统计：成功 {ok_cnt} · 已使用 {already_cnt} · 失败 {fail_cnt}"
            + (f" · 跳过非本服 {len(skipped)}" if skipped else ""),
            *(f"{icons[r['status']]} {r['code']}（{r['reward']}）：{r['label']} - {r['detail']}" for r in results),
        ]
        if skipped:
            lines.append(f"跳过非本服兑换码：{'、'.join(s.code for s in skipped)}")
        sections: list[dict[str, Any]] = [
            {
                "title": "兑换明细",
                "badge": f"成功 {ok_cnt} 个" if ok_cnt > 0 else "无新增兑换",
                "badgeType": "mint" if ok_cnt > 0 else "gold",
                "rows": [
                    {
                        "label": f"{icons[r['status']]} {r['code']}",
                        "value": f"{r['label']}（{r['reward']}）· {r['detail']}",
                    }
                    for r in results
                ],
            }
        ]
        if skipped:
            sections.append(
                {
                    "title": "已跳过（非当前区服）",
                    "badge": f"{len(skipped)} 个",
                    "badgeType": "blue",
                    "rows": [
                        {
                            "label": s.code,
                            "value": f"{s.server or '其他区服'} · {s.reward}",
                        }
                        for s in skipped
                    ],
                }
            )
        subtitle = (
            f"{ctx.game_name + ' · ' if ctx.game_name else ''}UID {ctx.uid} ({'国服' if is_cn else ctx.region}) · "
            f"成功 {ok_cnt}/{len(results)} · 已使用 {already_cnt} · 失败 {fail_cnt}"
            + (f" · 跳过非本服 {len(skipped)}" if skipped else "")
        )
        return {
            "ok": True,
            "text": "\n".join(lines),
            "auth_aborted": auth_aborted,
            "template_data": {
                "enTitle": "BATCH REDEEM",
                "title": "星布谷地 · 一键兑换结果",
                "subtitle": subtitle,
                "sourceLabel": "米游社 apicdkey",
                "sections": sections,
                "notice": "提示：检测到 Cookie 失效，已提前中止剩余兑换。" if auth_aborted else "",
            },
        }

    # ---------- @reserved placeholder service methods ----------

    async def get_reserved_gacha_summary(self, uid: str) -> ReservedGachaSummary | None:
        res = await self.source_manager.query_first("gacha", lambda a, ctx: a.get_gacha_summary(uid, ctx))
        return res.data if res.ok else None

    async def get_reserved_account_note(self, uid: str) -> ReservedAccountNote | None:
        res = await self.source_manager.query_first("account", lambda a, ctx: a.get_account_note(uid, ctx))
        return res.data if res.ok else None
