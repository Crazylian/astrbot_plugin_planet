"""Unified command router migrating all Petitopia/Planet-Plugin commands with strict scope & MYS gating."""

from __future__ import annotations

import math
import re
from typing import Any, Literal

from .. import __version__
from ..config import PluginConfig
from ..data.loader import PlanetDataLoader
from ..help_registry import build_help_modules, find_help_module
from ..models.types import BindAccount, CommandContext, HandlerResult, PluginMessage
from ..prefix import strip_command_prefix, strip_leading_hash_prefixes
from ..safety import (
    build_credential_check_views,
    contains_mys_cookie_signature,
    contains_sensitive_credential_in_views,
)
from ..scope import (
    normalize_group_push_umo,
    validate_group_event_umo,
    validate_private_umo,
)
from ..services.account import AccountService
from ..services.catalog import (
    WARN_BETA_TEXT,
    CatalogService,
    calc_birthday_countdown,
    format_recipe_ingredients,
    grade_color,
    grade_name,
)
from ..services.community import (
    ACTIVITY_DISCLAIMER,
    PETITMAKER_URL,
    CommunityService,
    build_snapshot_scope_key,
    format_bj_short,
    format_short_time,
)
from ..services.mys_account import MysAccountService
from ..services.reminder import ReminderService
from ..storage import redact_secrets

_KIND_META: dict[str, tuple[str, str]] = {
    "official": ("官方公告", "gold"),
    "guide": ("精品攻略", "mint"),
    "hot": ("社区热帖", "blue"),
}

_MYS_CREDENTIAL_BIND_RE = re.compile(
    r"^(?:"
    r"(?:ck|cookie)\s*绑定[\s:：;；=＝]*(?P<p1>[^\s:：;；=＝][\s\S]*)"
    r"|绑定(?:ck|cookie)[\s:：;；=＝]*(?P<p2>[^\s:：;；=＝][\s\S]*)"
    r"|绑定\s+(?:(?:ck|cookie)[\s:：;；=＝]+(?P<p3>[^\s:：;；=＝][\s\S]*)|(?P<p4>(?:ck|cookie)[^\s]*[=＝][\s\S]*))"
    r")$",
    re.I,
)

_MYS_CREDENTIAL_UPDATE_RE = re.compile(
    r"^(?:"
    r"(?:ck|cookie)\s*更新[\s:：;；=＝]*[^\s:：;；=＝][\s\S]*"
    r"|更新(?:ck|cookie)[\s:：;；=＝]*[^\s:：;；=＝][\s\S]*"
    r"|更新\s+(?:(?:ck|cookie)[\s:：;；=＝]+[^\s:：;；=＝][\s\S]*|(?:ck|cookie)[^\s]*[=＝][\s\S]*)"
    r")$",
    re.I,
)

_MYS_CREDENTIAL_FIRST_TOKEN_RE = re.compile(r"^(?:ck|cookie)(?:$|[\s:：;；=＝])", re.I)
_ACCOUNT_ARGS_PATTERN = r"\s+(?:(\S.*?)\s+)?(\d{6,12})\s+([A-Za-z0-9]{4,16})"


def _account_label(account: BindAccount) -> str:
    game_name = (account.game_name or "").strip()
    return f"{game_name} · UID {account.uid}" if game_name else f"UID {account.uid}"


def _extract_mys_bind_payload(cmd: str) -> str | None:
    m = _MYS_CREDENTIAL_BIND_RE.fullmatch(cmd)
    if not m:
        return None
    for key in ("p1", "p2", "p3", "p4"):
        val = m.group(key)
        if val is not None and val.strip():
            return val.strip()
    return None


def _is_mys_credential_command(cmd: str) -> bool:
    if _extract_mys_bind_payload(cmd) is not None:
        return True
    if _MYS_CREDENTIAL_UPDATE_RE.fullmatch(cmd) is not None:
        return True
    if cmd.startswith(("绑定", "更新")) and contains_mys_cookie_signature(cmd):
        return True
    return False


def _looks_like_mys_credential_arg(text: str) -> bool:
    s = str(text or "").strip()
    if not s:
        return False
    return bool(contains_mys_cookie_signature(s) or _MYS_CREDENTIAL_FIRST_TOKEN_RE.match(s))


def _fmt_stat_count(n: int | None) -> str:
    if n is None:
        return ""
    return f"{n / 10000:.1f}w" if n >= 10000 else str(n)


def _pick_preferred_names(
    candidates: list[str],
    preferred: tuple[str, ...],
    *,
    limit: int = 3,
) -> list[str]:
    seen: list[str] = []
    for name in candidates:
        s = str(name or "").strip()
        if s and s not in seen:
            seen.append(s)
    if not seen:
        return []
    chosen = [p for p in preferred if p in seen]
    for name in seen:
        if len(chosen) >= limit:
            break
        if name not in chosen:
            chosen.append(name)
    return chosen[:limit]


def _paginate_groups(
    groups: list[dict[str, Any]],
    *,
    page_no: int,
    page_size: int = 100,
) -> tuple[list[dict[str, Any]], int, int, int]:
    total = sum(len(g.get("items") or []) for g in groups)
    pages: list[list[dict[str, Any]]] = [[]]
    count = 0
    for g in groups:
        items = g.get("items") or []
        if count > 0 and count + len(items) > page_size:
            pages.append([])
            count = 0
        pages[-1].append(g)
        count += len(items)
    total_pages = max(1, len(pages))
    clamped_page = max(1, min(page_no, total_pages))
    return pages[clamped_page - 1], clamped_page, total_pages, total


class PlanetRouter:
    """Routes stripped Planet commands to services and builds renderable + text-fallback results."""

    def __init__(
        self,
        config: PluginConfig,
        loader: PlanetDataLoader,
        accounts: AccountService,
        catalog: CatalogService,
        community: CommunityService,
        mys_account: MysAccountService,
        reminder: ReminderService,
    ) -> None:
        self.config = config
        self.loader = loader
        self.accounts = accounts
        self.catalog = catalog
        self.community = community
        self.mys_account = mys_account
        self.reminder = reminder

    def _require_local_bind(
        self, ctx: CommandContext, *, require_star_code: bool = True
    ) -> tuple[BindAccount | None, HandlerResult | None]:
        acc = self.accounts.get_active(ctx.user_id)
        if not acc or not acc.uid or (require_star_code and not acc.star_code):
            msg = (
                "发布/提交类功能需先绑定账号（UID + 星空码），请发送：\n"
                "p绑定 [游戏名] <UID> <星空码>\n例：p绑定 100000001 XBGD1234"
                if require_star_code
                else "加入组队需先绑定星布谷地 UID，请发送：p绑定 [游戏名] <UID> <星空码>（例：p绑定 100000001 XBGD1234）"
            )
            return None, HandlerResult.plain(msg)
        return self.accounts.with_publish_identity(acc, current_name=ctx.user_name), None

    def _resolve_target_user(self, ctx: CommandContext) -> tuple[bool, str, bool, str]:
        at_other = next((uid for uid in ctx.at_user_ids if uid and uid != ctx.user_id), "")
        if not at_other:
            return True, ctx.user_id, False, ""
        if not self.config.query_others and not ctx.is_admin:
            return False, at_other, True, "当前配置已关闭查询他人信息，仅支持查询自己的数据。"
        return True, at_other, True, ""

    def _credential_intercept_result(self, ctx: CommandContext) -> HandlerResult:
        if not self.config.enable_mys_account_commands:
            tip = (
                "米游社个人账号功能当前未开启，已拦截本条消息以防凭证发往模型；如在群聊中误发，请尽快撤回并重置 Cookie。"
                if ctx.is_group
                else "米游社个人账号功能当前未开启，已拦截本条消息以防凭证发往模型。"
            )
            return HandlerResult.plain(tip)
        tip = (
            "检测到疑似米游社 Cookie 凭据，本地游戏账号绑定已拦截且未写入本地绑定；如在群聊中误发，请尽快撤回并重置 Cookie。"
            if ctx.is_group
            else "检测到疑似米游社 Cookie 凭据，本地游戏账号绑定已拦截且未写入本地绑定；请使用米游社绑定指令（如 p绑定ck <Cookie>）。"
        )
        return HandlerResult.plain(tip)

    def _extract_command_candidates(self, ctx: CommandContext) -> tuple[str | None, list[str]]:
        """Extract primary stripped command and all wake/original candidates for credential guard."""
        prefixes = self.config.command_prefixes
        allow_mys = self.config.enable_mys_account_commands

        primary_candidates: list[str] = []
        raw_sources: list[str] = [ctx.raw_message]
        if ctx.consumed_wake_prefix and ctx.raw_message:
            raw_sources.append(f"{ctx.consumed_wake_prefix}{ctx.raw_message}")
        if ctx.original_message and ctx.original_message not in raw_sources:
            raw_sources.append(ctx.original_message)

        for src in raw_sources:
            stripped = strip_command_prefix(src, prefixes, allow_mys_attached=allow_mys)
            if stripped and stripped not in primary_candidates:
                primary_candidates.append(stripped)

        primary_cmd = primary_candidates[0] if primary_candidates else None

        guard_candidates = list(primary_candidates)
        if ctx.is_wake_stripped:
            hash_stripped_prefixes = strip_leading_hash_prefixes(prefixes)
            if hash_stripped_prefixes:
                for src in raw_sources:
                    stripped = strip_command_prefix(src, hash_stripped_prefixes, allow_mys_attached=allow_mys)
                    if stripped and stripped not in guard_candidates:
                        guard_candidates.append(stripped)

        return primary_cmd, guard_candidates

    def build_credential_intercept_result(self, ctx: CommandContext) -> HandlerResult:
        """Public side-effect-free builder for credential interception notice."""
        return self._credential_intercept_result(ctx)

    def match_credential_command(self, ctx: CommandContext) -> str | None:
        """Side-effect-free check for credential-bearing MYS bind commands.

        Returns the matched stripped command string if `ctx` contains a credential bind
        pattern, or None otherwise. Performs no storage writes, no account lookups, and no I/O.
        """
        _, guard_candidates = self._extract_command_candidates(ctx)
        for candidate in guard_candidates:
            if _is_mys_credential_command(candidate):
                return candidate
        return None

    async def route(self, ctx: CommandContext) -> HandlerResult | None:
        """Return HandlerResult if handled, or None to silently ignore and pass through."""
        if not self.config.is_scope_allowed(is_group=ctx.is_group, group_id=ctx.group_id):
            return None
        if ctx.umo:
            umo_ok = (
                validate_group_event_umo(
                    ctx.umo,
                    ctx.group_id,
                    expected_platform_id=ctx.platform_id or None,
                    platform_name=ctx.platform_name,
                    sender_id=ctx.user_id,
                    session_isolated=ctx.session_isolated,
                )
                if ctx.is_group
                else validate_private_umo(ctx.umo, expected_platform_id=ctx.platform_id or None)
            )
            if not umo_ok:
                return None

        cmd, guard_candidates = self._extract_command_candidates(ctx)

        # 0. Security guard FIRST (before local bind & all business commands):
        # intercept credential-bearing MYS bind commands so cookies never write to bind.json,
        # never echo back, and never pass through to AstrBot's default LLM pipeline.
        for candidate in guard_candidates:
            if not _is_mys_credential_command(candidate):
                continue
            if not self.config.enable_mys_account_commands:
                return self._credential_intercept_result(ctx)
            payload = _extract_mys_bind_payload(candidate)
            if payload is not None:
                res = await self.mys_account.bind_cookie(
                    ctx.user_id, payload, is_group=ctx.is_group, nickname=ctx.user_name
                )
                if res.get("ok") and res.get("template_data"):
                    return HandlerResult.render("card.html", res["template_data"], res["text"])
                return HandlerResult.plain(res["text"])
            return self._credential_intercept_result(ctx)

        if not cmd:
            return None

        # 1. Help
        m = re.fullmatch(r"(?:帮助|help|菜单)(?:\s+(.+))?", cmd, re.I)
        if m:
            return self._handle_help(ctx, (m.group(1) or "").strip())

        # 2. Local Account Binding (strictly gated by config.enable_account_binding)
        if self.config.enable_account_binding:
            m = re.fullmatch(rf"绑定{_ACCOUNT_ARGS_PATTERN}", cmd)
            if m:
                return self._handle_bind(
                    ctx, (m.group(1) or "").strip(), m.group(2), m.group(3), is_update=False
                )

            m = re.fullmatch(rf"更新{_ACCOUNT_ARGS_PATTERN}", cmd)
            if m:
                return self._handle_bind(
                    ctx, (m.group(1) or "").strip(), m.group(2), m.group(3), is_update=True
                )

            m = re.fullmatch(r"切换\s+(\d{6,12})", cmd)
            if m:
                _, msg, _ = self.accounts.switch_active(ctx.user_id, m.group(1))
                return HandlerResult.plain(msg)

            m = re.fullmatch(r"解绑(?:\s+(\d{6,12}))?", cmd)
            if m:
                _, msg = self.accounts.unbind(ctx.user_id, m.group(1))
                return HandlerResult.plain(msg)

            if re.fullmatch(r"(?:我的|绑定信息)", cmd):
                return self._handle_my_info(ctx)

        # 3. Static Codex / Lists / Recipes / Flowers / Neighbors / Starsea / Guides
        m = re.fullmatch(r"(海洋生物|海岸生物|陆地生物|花卉|友邻|菜谱|家具|服饰)列表(?:\s+(\d+))?", cmd)
        if m:
            return self._handle_codex_list(m.group(1), int(m.group(2) or 1))

        m = re.fullmatch(r"(图鉴|物品|生物|服装)(?:\s+(.+))?", cmd)
        if m:
            return self._handle_codex_detail((m.group(2) or "").strip(), cmd_alias=m.group(1))

        m = re.fullmatch(r"菜谱(?:\s+(.+))?", cmd)
        if m:
            return self._handle_recipe((m.group(1) or "").strip())

        m = re.fullmatch(r"(?:花卉|花|花朵杂交|花卉杂交)(?:\s+(.+))?", cmd)
        if m:
            return self._handle_flower_detail((m.group(1) or "").strip())

        m = re.fullmatch(r"(?:友邻|好感)(?:\s+(\S+))?", cmd)
        if m:
            return self._handle_neighbor((m.group(1) or "").strip())

        if re.fullmatch(r"星屿列表", cmd):
            return self._handle_island_list()

        m = re.fullmatch(r"星屿特产(?:\s+(.+))?", cmd)
        if m:
            return self._handle_island_specialty((m.group(1) or "").strip())

        m = re.fullmatch(r"星屿(?:\s+(\S+))?", cmd)
        if m:
            return self._handle_island_detail((m.group(1) or "").strip())

        m = re.fullmatch(r"(?:攻略|开荒)(?:\s+(.+))?", cmd)
        if m:
            return self._handle_guides((m.group(1) or "").strip())

        # 4. Community: Veg Price / Shop / Flowers Seed / Trade / Team / Invite / Ranking / Activity / Workshop / AI QA
        if re.fullmatch(r"(?:今日)?菜价\s*发布(?:\s+.*)?", cmd):
            if not self.config.enable_account_binding:
                return None
            m = re.fullmatch(r"(?:今日)?菜价\s*发布\s+(\S+)\s+(\S+)\s+(\S+)", cmd)
            if m:
                bind, err = self._require_local_bind(ctx)
                if err or bind is None:
                    return err
                _, msg = await self.community.publish_veg_prices(
                    bind, [m.group(1), m.group(2), m.group(3)], user_id=ctx.user_id, group_id=ctx.group_id
                )
                return HandlerResult.plain(msg)

        m = re.fullmatch(r"(?:今日)?菜价(?:\s+(.+))?", cmd)
        if m:
            return await self._handle_veg_price((m.group(1) or "").strip())

        if re.fullmatch(r"(?:商店|格连商店|格林商店)\s*发布(?:\s+.*)?", cmd):
            if not self.config.enable_account_binding:
                return None
            m = re.fullmatch(r"(?:商店|格连商店|格林商店)\s*发布\s+(.+)", cmd)
            if m:
                bind, err = self._require_local_bind(ctx)
                if err or bind is None:
                    return err
                names = [n.strip() for n in m.group(1).split() if n.strip()]
                res = await self.community.publish_shop_items(
                    bind, names, user_id=ctx.user_id, group_id=ctx.group_id
                )
                if res.get("blocked") or not res.get("ok") or not res.get("rows"):
                    return HandlerResult.plain(str(res.get("text") or ""))
                rows = list(res.get("rows") or [])
                page_size = 100
                total = len(rows)
                total_pages = max(1, math.ceil(total / page_size))
                sub = rows[:page_size]
                title = str(res.get("title") or "格连商店 · 发布结果")
                subtitle = (
                    f"第 1/{total_pages} 页 · 共 {total} 项"
                    if total_pages > 1
                    else f"共 {total} 项"
                )
                foot = (
                    f"翻页指令：p商店 <页码>（第 1/{total_pages} 页，共 {total} 项）"
                    if total_pages > 1
                    else "使用星空码访问星球即可"
                )
                return HandlerResult.render(
                    "datalist.html",
                    {
                        "enTitle": "GLENN SHOP · PUBLISH",
                        "title": title,
                        "subtitle": subtitle,
                        "cols": 4,
                        "cmd": "商店",
                        "banner": {"kind": "brand"},
                        "groups": [{"items": sub}],
                        "foot": foot,
                    },
                    str(res.get("text") or ""),
                )

        m = re.fullmatch(r"(?:商店|格连商店|格林商店)\s*详细(?:\s*(\d+))?", cmd)
        if m:
            return await self._handle_shop(keyword="", page_no=int(m.group(1) or 1), dedup=False)

        if re.fullmatch(r"(?:商店|格连商店|格林商店)\s*小栖地相关", cmd):
            try:
                text = await self.community.get_shop_habitat_summary()
            except Exception as exc:
                text = f"读取小栖地商品失败：{redact_secrets(str(exc))}"
            return HandlerResult.plain(text)

        m = re.fullmatch(r"花卉种子(?:\s+(.+))?", cmd)
        if m:
            try:
                text = await self.community.get_featured_flower_seeds((m.group(1) or "").strip())
            except Exception as exc:
                text = f"读取花卉种子失败：{redact_secrets(str(exc))}"
            return HandlerResult.plain(text)

        m = re.fullmatch(r"(?:商店|格连商店|格林商店)(?:\s+(.+))?", cmd)
        if m:
            arg = (m.group(1) or "").strip()
            pm = re.fullmatch(r"(\d+)(?:\s+(.+))?", arg)
            page_no = int(pm.group(1)) if pm else 1
            kw = (pm.group(2) or "").strip() if pm else arg
            return await self._handle_shop(keyword=kw, page_no=page_no, dedup=True)

        if re.fullmatch(r"(?:寄售|求购)\s*发布(?:\s+.*)?", cmd):
            if not self.config.enable_account_binding:
                return None
            m = re.fullmatch(r"(寄售|求购)\s*发布\s+(\S+)(?:\s+(\d+))?(?:\s+([\d.]+))?", cmd)
            if m:
                bind, err = self._require_local_bind(ctx)
                if err or bind is None:
                    return err
                kind: Literal["寄售", "求购"] = "寄售" if m.group(1) == "寄售" else "求购"
                msg = await self.community.publish_trade(
                    bind,
                    kind=kind,
                    item_name=m.group(2),
                    count=int(m.group(3) or 1),
                    price=m.group(4),
                    user_id=ctx.user_id,
                    group_id=ctx.group_id,
                )
                return HandlerResult.plain(msg)

        m = re.fullmatch(r"(寄售|求购)(?:\s+(.+))?", cmd)
        if m:
            kind2: Literal["寄售", "求购"] = "寄售" if m.group(1) == "寄售" else "求购"
            arg = (m.group(2) or "").strip()
            pm = re.fullmatch(r"(\d+)(?:\s+(.+))?", arg)
            page_no = int(pm.group(1)) if pm else 1
            kw = (pm.group(2) or "").strip() if pm else arg
            return await self._handle_trade_list(kind2, keyword=kw, page_no=page_no)

        if re.fullmatch(r"组队\s*(?:加入|发布)(?:\s+.*)?", cmd):
            if not self.config.enable_account_binding:
                return None
            m = re.fullmatch(r"组队\s*加入\s*(\d+)", cmd)
            if m:
                bind, err = self._require_local_bind(ctx, require_star_code=False)
                if err or bind is None:
                    return err
                msg = await self.community.join_team(
                    int(m.group(1)),
                    bind,
                    scope_key=self._snapshot_scope_key(ctx),
                )
                return HandlerResult.plain(msg)

            m = re.fullmatch(r"组队\s*发布\s+(\S+)\s+(\S+)\s+(\d+)\s+(.+)", cmd)
            if m:
                bind, err = self._require_local_bind(ctx)
                if err or bind is None:
                    return err
                msg = await self.community.publish_team(
                    bind,
                    game=m.group(1),
                    title=m.group(2),
                    max_players=int(m.group(3)),
                    time_str=m.group(4).strip(),
                    user_id=ctx.user_id,
                    group_id=ctx.group_id,
                )
                return HandlerResult.plain(msg)

        if re.fullmatch(r"组队", cmd):
            return await self._handle_team_list(
                scope_key=self._snapshot_scope_key(ctx),
                record_snapshot=True,
            )

        m = re.fullmatch(r"邀请码\s+(\S+)", cmd)
        if m:
            if not self.config.enable_account_binding:
                return None
            active = self.accounts.get_active(ctx.user_id)
            bind = (
                self.accounts.with_publish_identity(active, current_name=ctx.user_name)
                if active
                else None
            )
            msg = await self.community.share_invite(
                m.group(1), bind=bind, user_id=ctx.user_id, group_id=ctx.group_id
            )
            return HandlerResult.plain(msg)

        if re.fullmatch(r"邀请码", cmd):
            try:
                text = await self.community.list_invites()
            except Exception as exc:
                text = f"读取邀请码失败：{redact_secrets(str(exc))}"
            return HandlerResult.plain(text)

        if re.fullmatch(r"排行\s+提交(?:\s+.*)?", cmd):
            if not self.config.enable_account_binding:
                return None
            m = re.fullmatch(r"排行\s+提交\s+(\S+)\s+(\d+(?:\.\d+)?)(?:\s+(\d+))?", cmd)
            if m:
                bind, err = self._require_local_bind(ctx)
                if err or bind is None:
                    return err
                if not ctx.image_urls:
                    return HandlerResult.plain(
                        "提交巨物记录需附带游戏内截图图片！请发送图片并附带指令：p排行 提交 <物种名> <尺寸> <捕获次数>"
                    )
                if not m.group(3):
                    return HandlerResult.plain("请填写捕获次数（例：p排行 提交 草鱼 65.5 3，并附带截图）")
                msg = await self.community.submit_ranking(
                    bind,
                    species=m.group(1),
                    size_cm=float(m.group(2)),
                    catch_count=int(m.group(3)),
                    image_url=ctx.image_urls[0],
                    user_id=ctx.user_id,
                    group_id=ctx.group_id,
                )
                return HandlerResult.plain(msg)

        m = re.fullmatch(r"排行(?:\s+(\S+))?", cmd)
        if m:
            return await self._handle_ranking(m.group(1))

        m = re.fullmatch(r"社区活动\s+(\d+)", cmd)
        if m:
            return await self._handle_activity_detail(
                int(m.group(1)),
                scope_key=self._snapshot_scope_key(ctx),
            )

        m = re.fullmatch(r"社区活动\s+(.+)", cmd)
        if m:
            return await self._handle_activity_search(
                m.group(1).strip(),
                scope_key=self._snapshot_scope_key(ctx),
                record_snapshot=False,
            )

        if re.fullmatch(r"社区活动", cmd):
            return await self._handle_activity_list(
                scope_key=self._snapshot_scope_key(ctx),
                record_snapshot=True,
            )

        m = re.fullmatch(r"谷地工坊(?:\s+(.+))?", cmd)
        if m:
            return await self._handle_workshop((m.group(1) or "").strip())

        m = re.fullmatch(r"智能问答(?:\s+([\s\S]+))?", cmd)
        if m:
            question = (m.group(1) or "").strip()
            if not question:
                return HandlerResult.plain(self._ai_qa_usage_hint())
            qa_views = build_credential_check_views(
                question,
                ctx.raw_message,
                ctx.original_message,
                segment_groups=(ctx.text_segments, ctx.raw_text_segments),
            )
            text = await self.community.ask_ai_qa(question, extra_texts=qa_views)
            return HandlerResult.plain(text)

        if cmd.startswith("智能问答") and contains_sensitive_credential_in_views(
            cmd,
            ctx.raw_message,
            ctx.original_message,
            segment_groups=(ctx.text_segments, ctx.raw_text_segments),
        ):
            return HandlerResult.plain(self.community.qa_credential_block_message())

        # 5. Public Redeem Codes & Public Miyoushe BBS News (no Cookie required, always enabled)
        if re.fullmatch(r"(?:兑换码|code)", cmd, re.I):
            return await self._handle_query_codes()

        if re.fullmatch(r"资讯订阅", cmd):
            if not ctx.is_group or not ctx.group_id:
                return HandlerResult.plain("资讯订阅仅支持在群聊中设置。")
            if not ctx.is_admin:
                return HandlerResult.plain("权限不足：仅群管理员或 Bot 主人可开关资讯推送。")
            push_umo = self._resolve_push_umo(ctx)
            _, msg = self.reminder.toggle_news_subscription(
                ctx.group_id,
                push_umo,
                platform_id=ctx.platform_id,
                platform_name=ctx.platform_name,
            )
            return HandlerResult.plain(msg)

        if re.fullmatch(r"(?:资讯|(?:官方)?公告|(?:社区)?热帖|攻略帖)", cmd):
            return await self._handle_public_news(cmd)

        # 6. Group Reminders
        m = re.fullmatch(r"提醒\s*(开|关)\s*(活动|菜价|截止)", cmd)
        if m:
            if not ctx.is_group or not ctx.group_id:
                return HandlerResult.plain("提醒开关仅支持在群聊中设置。")
            type_map = {"活动": "activity", "菜价": "veg", "截止": "deadline"}
            push_umo = self._resolve_push_umo(ctx)
            msg = self.reminder.set_group_reminder(
                ctx.group_id,
                push_umo,
                type_map[m.group(2)],
                enabled=(m.group(1) == "开"),
                platform_id=ctx.platform_id,
                platform_name=ctx.platform_name,
            )
            return HandlerResult.plain(msg)

        if re.fullmatch(r"提醒(?:\s*设置)?", cmd):
            return HandlerResult.plain(
                self.reminder.get_group_status_text(ctx.group_id, platform_id=ctx.platform_id)
            )

        # 7. Miyoushe Personal Account Commands — STRICT HARD GATE
        if self.config.enable_mys_account_commands:
            mys_result = await self._route_mys_account(ctx, cmd)
            if mys_result is not None:
                return mys_result

        # Unrecognized suffix: return None so normal chat / LLM continues undisturbed.
        return None

    # ---------- Individual handlers ----------

    @staticmethod
    def _snapshot_scope_key(ctx: CommandContext | None, *, namespace: str = "cmd") -> str:
        if ctx is None:
            return "__default__"
        return build_snapshot_scope_key(
            platform_id=ctx.platform_id,
            platform_name=ctx.platform_name,
            is_group=ctx.is_group,
            group_id=ctx.group_id,
            user_id=ctx.user_id,
            umo=ctx.umo,
            namespace=namespace,
        )

    def _resolve_push_umo(self, ctx: CommandContext) -> str:
        if ctx.push_umo:
            return ctx.push_umo
        if not ctx.is_group or not ctx.group_id or not ctx.umo or not ctx.platform_id:
            return ""
        return normalize_group_push_umo(
            ctx.umo,
            ctx.group_id,
            platform_name=ctx.platform_name,
            expected_platform_id=ctx.platform_id,
            sender_id=ctx.user_id,
            session_isolated=ctx.session_isolated,
        )

    def _handle_help(self, ctx: CommandContext, module_query: str) -> HandlerResult:
        include_binding = self.config.enable_account_binding
        include_mys = self.config.enable_mys_account_commands
        modules = build_help_modules(
            include_account_binding=include_binding,
            include_mys_account=include_mys,
            include_admin=ctx.is_admin,
        )
        focus_title = "星布谷地指令帮助"
        menu_title = "星布谷地 · 功能菜单"
        if module_query:
            target = find_help_module(
                module_query,
                include_account_binding=include_binding,
                include_mys_account=include_mys,
                include_admin=ctx.is_admin,
            )
            if target is None:
                names = "、".join(m.title for m in modules)
                return HandlerResult.plain(f"未找到模块「{module_query}」。可用模块：{names}")
            modules = [target]
            focus_title = f"{target.title} · 模块帮助"
            menu_title = focus_title

        prefix_str = " / ".join(self.config.command_prefixes)
        lines = [
            f"【{focus_title} v{__version__}】",
            f"前缀支持：{prefix_str}（发送 p帮助 <模块名> 查看分组）",
            "",
        ]
        for mod in modules:
            lines.append(f"▸ {mod.icon} {mod.title}")
            for it in mod.items:
                cmds = " / ".join(f"p{c}" for c in it.commands)
                lines.append(f"  - {it.title}：{cmds}")
        lines.append("\n注：非官方玩家自制插件，仅供学习使用，数据以游戏内实际为准。")

        tmpl_modules = [
            {
                "id": m.id,
                "title": m.title,
                "icon": m.icon,
                "items": [
                    {
                        "title": it.title,
                        "desc": it.desc,
                        "commands": it.commands,
                        "need_bind": it.need_bind,
                        "admin_only": it.admin_only,
                    }
                    for it in m.items
                ],
            }
            for m in modules
        ]
        left_modules: list[dict[str, Any]] = []
        right_modules: list[dict[str, Any]] = []
        if len(tmpl_modules) > 1:
            weights = [
                48
                + sum(
                    62
                    + min(3, max(1, len(it["desc"]) // 26)) * 15
                    + min(3, len(it["commands"])) * 9
                    for it in mod["items"]
                )
                for mod in tmpl_modules
            ]
            best_split = 1
            best_score: tuple[int, int] | None = None
            for split_at in range(1, len(tmpl_modules)):
                left_weight = sum(weights[:split_at]) + 16 * (split_at - 1)
                right_weight = sum(weights[split_at:]) + 16 * (
                    len(tmpl_modules) - split_at - 1
                )
                score = (max(left_weight, right_weight), abs(left_weight - right_weight))
                if best_score is None or score < best_score:
                    best_score = score
                    best_split = split_at
            left_modules = tmpl_modules[:best_split]
            right_modules = tmpl_modules[best_split:]

        total_items = sum(len(m["items"]) for m in tmpl_modules)
        fallback_text = "\n".join(lines)
        if self.config.render_enabled:
            fallback_text += (
                "\n（图片渲染不可用，已回退文字；可安装 Playwright 或检查 AstrBot 文转图配置）"
            )
        return HandlerResult.render(
            "help.html",
            {
                "enTitle": "PLANET HELPER",
                "title": menu_title,
                "subtitle": (
                    f"{len(tmpl_modules)} 个模块 · {total_items} 项功能 ｜ "
                    f"v{__version__} ｜ 发送 p帮助 <模块名> 查看分组"
                ),
                "helpData": tmpl_modules,
                "left_modules": left_modules,
                "right_modules": right_modules,
                "prefix_list": list(self.config.command_prefixes),
                "version": __version__,
                "hero_img_name": "bg.jpg",
                "is_single_module": len(tmpl_modules) == 1,
                "page_width": 1000,
            },
            fallback_text,
        )

    def _handle_bind(
        self, ctx: CommandContext, game_name: str, uid: str, star_code: str, *, is_update: bool
    ) -> HandlerResult:
        # Secondary defense: never persist or echo Miyoushe credentials into local bind.json.
        if (
            _looks_like_mys_credential_arg(game_name)
            or _looks_like_mys_credential_arg(uid)
            or _looks_like_mys_credential_arg(star_code)
        ):
            return self._credential_intercept_result(ctx)
        acc, total, existed = self.accounts.upsert_binding(
            ctx.user_id,
            game_name=game_name,
            uid=uid,
            star_code=star_code,
            nickname=ctx.user_name,
        )
        action_label = "更新" if (is_update and existed) else "绑定"
        display_name = acc.game_name or "未填写"
        fallback = "\n".join(
            [
                f"【{action_label}成功】",
                f"游戏名：{display_name}",
                f"UID：{acc.uid}",
                f"星空码：{acc.star_code}",
                f"当前账号：{acc.uid}（共 {total} 个绑定）",
            ]
        )
        return HandlerResult.render(
            "card.html",
            {
                "enTitle": "PLANET ACCOUNT",
                "title": f"账号{action_label}成功",
                "subtitle": _account_label(acc),
                "sourceLabel": "本地数据存储",
                "sections": [
                    {
                        "title": "绑定详情",
                        "badge": "已绑定",
                        "badgeType": "mint",
                        "rows": [
                            {"label": "游戏名", "value": display_name},
                            {"label": "游戏 UID", "value": acc.uid},
                            {"label": "星空码", "value": acc.star_code},
                            {"label": "当前账号", "value": f"{acc.uid}（共 {total} 个）"},
                        ],
                    }
                ],
                "notice": "绑定后即可使用 p商店 发布 / p寄售 发布 / p求购 发布 / p菜价 发布 / p组队 发布 等功能。",
            },
            fallback,
        )

    def _handle_my_info(self, ctx: CommandContext) -> HandlerResult:
        ok, target_qq, is_other, err_msg = self._resolve_target_user(ctx)
        if not ok:
            return HandlerResult.plain(err_msg)
        active_uid, accounts = self.accounts.list_bindings(target_qq)
        if not accounts:
            return HandlerResult.plain(
                f"对方（{target_qq}）尚未绑定星布谷地账号。"
                if is_other
                else "你尚未在 Planet 本地绑定账号。发送「p绑定 [游戏名] <UID> <星空码>」即可绑定。"
            )
        active = next((a for a in accounts if a.uid == active_uid), accounts[0])
        rows = [
            {
                "label": f"{'★ ' if a.uid == active_uid else ''}{_account_label(a)}",
                "value": f"星空码 {a.star_code or '未填'}",
            }
            for a in accounts
        ]
        hint = "可用 p切换 <UID> 切换本地当前账号。" if len(accounts) > 1 and not is_other else ""
        fallback_lines = [
            f"【{'他人' if is_other else '我的'}绑定信息】",
            f"当前账号：{_account_label(active)}",
            f"星空码：{active.star_code or '未绑定'}",
            f"共 {len(accounts)} 个绑定：",
            *(
                f"  {'★' if a.uid == active_uid else '·'} {_account_label(a)} / {a.star_code or '-'}"
                for a in accounts
            ),
        ]
        if hint:
            fallback_lines.append(hint)
        return HandlerResult.render(
            "card.html",
            {
                "enTitle": "PROFILE",
                "title": "星友账号信息" if is_other else "我的账号信息",
                "subtitle": _account_label(active),
                "sourceLabel": "本地数据存储",
                "sections": [{"title": f"已绑定账号（{len(accounts)}）", "badge": "★ 当前", "badgeType": "mint", "rows": rows}],
                "notice": hint or None,
            },
            "\n".join(fallback_lines),
        )

    def _codex_usage_hint(self, cmd_alias: str = "图鉴") -> str:
        _, _, sea_rows = self.catalog.list_codex_category("海洋生物")
        _, _, land_rows = self.catalog.list_codex_category("陆地生物")
        _, _, furniture_rows = self.catalog.list_codex_category("家具")
        _, _, clothing_rows = self.catalog.list_codex_category("服饰")

        creature_names = [str(r.get("name") or "") for r in (*sea_rows, *land_rows) if isinstance(r, dict)]
        furniture_names = [str(r.get("name") or "") for r in furniture_rows if isinstance(r, dict)]
        clothing_names = [str(r.get("name") or "") for r in clothing_rows if isinstance(r, dict)]
        crop_names = [
            str(v.get("name") or "")
            for g in (self.loader.get_crops_full().get("crops") or [])
            if isinstance(g, dict)
            for v in (g.get("varieties") or [])
            if isinstance(v, dict)
        ]
        catalog_items = self.loader.get_catalog_full().get("items") or []
        item_names = [
            *crop_names,
            *(str(i.get("name") or "") for i in catalog_items if isinstance(i, dict)),
            *(str(i.get("name") or "") for i in self.loader.get_static_items() if isinstance(i, dict)),
        ]

        fish_ex = _pick_preferred_names(creature_names, ("草鱼", "红鲑", "三色锦鲤"), limit=3)
        crop_item_ex = _pick_preferred_names(item_names, ("番茄", "树胶", "土豆"), limit=2)
        furn_ex = _pick_preferred_names(furniture_names, ("手工图桌", "藤编置物筐"), limit=2)
        cloth_ex = _pick_preferred_names(clothing_names, ("露草农服", "菱纹双纽毛衣", "新雨短衫"), limit=3)

        if cmd_alias == "生物":
            examples = fish_ex[:3]
        elif cmd_alias == "服装":
            examples = cloth_ex[:3]
        elif cmd_alias == "物品":
            examples = list(dict.fromkeys([*crop_item_ex[:2], *furn_ex[:1], *fish_ex[:1]]))[:4]
        else:
            examples = list(dict.fromkeys([*fish_ex[:1], *crop_item_ex[:1], *furn_ex[:1], *cloth_ex[:1]]))[:4]

        example_text = (
            "、".join(f"p{cmd_alias} {name}" for name in examples)
            if examples
            else f"p{cmd_alias} <名称>"
        )
        return (
            f"用法：p{cmd_alias} <名称> 查询物品/生物/家具/服饰/作物/花卉/菜谱图鉴"
            "（支持模糊匹配，也可用 p图鉴 / p物品 / p生物 / p服装）\n"
            f"示例：{example_text}\n"
            "相关列表：p海洋生物列表、p陆地生物列表、p服饰列表、p家具列表、p菜谱、p花卉"
        )

    def _ai_qa_usage_hint(self) -> str:
        return (
            "用法：p智能问答 <你的问题> 咨询星布谷地玩法、物品、菜谱或开荒攻略\n"
            "示例：p智能问答 怎么钓鱼？、p智能问答 树胶能卖吗、p智能问答 第3天干什么\n"
            "也可直接使用「p图鉴 <名称>」「p菜谱 <菜名/食材>」「p攻略」快速查询。"
        )

    def _handle_codex_detail(self, query: str, *, cmd_alias: str = "图鉴") -> HandlerResult:
        if not query:
            return HandlerResult.plain(self._codex_usage_hint(cmd_alias))
        found = self.catalog.find_codex_entry(query)
        if not found:
            return HandlerResult.plain(f"图鉴未找到「{query}」。可发送对应列表指令（如 p海洋生物列表）浏览。")

        kind = found["kind"]
        item = found["item"]
        desc = str(item.get("description") or item.get("desc") or "")
        rows: list[dict[str, Any]] = []
        subtitle = ""

        if kind == "catalog":
            subtitle = f"{item.get('category', '')} · {item.get('subcategory', '')}".strip(" ·")
            rows = [
                {"label": "分类", "value": item.get("category") or "-"},
                {"label": "子类", "value": item.get("subcategory") or "-"},
                {"label": "品质", "value": grade_name(item.get("quality"))},
            ]
            for fact in ((item.get("details") or {}).get("facts") or [])[:8]:
                if isinstance(fact, dict) and fact.get("label") != "原始品质":
                    rows.append({"label": fact.get("label", ""), "value": fact.get("value", "")})
        elif kind == "creature":
            subtitle = f"{item.get('subcategory', '')} · {grade_name(item.get('quality'), 'SAB')}"
            rows = [
                {"label": "地区", "value": item.get("region") or "-"},
                {"label": "出没地", "value": item.get("habitat") or "-"},
                {"label": "季节", "value": item.get("season") or "-"},
                {"label": "时间", "value": item.get("time") or "-"},
                {"label": "天气", "value": item.get("weather") or "-"},
                {"label": "品质", "value": grade_name(item.get("quality"), "SAB")},
            ]
        elif kind == "flower":
            subtitle = f"{item.get('family', '')} · {grade_name(item.get('grade'))}"
            rows = [
                {"label": "花种", "value": item.get("family") or "-"},
                {"label": "颜色", "value": "、".join(item.get("colors") or []) or "-"},
                {"label": "品质", "value": grade_name(item.get("grade"))},
                {"label": "产地", "value": item.get("area") or "-"},
            ]
        elif kind == "recipe":
            subtitle = " · ".join(p for p in (item.get("category"), item.get("cooker")) if p)
            stamina_val = "-" if item.get("stamina") is None else str(item["stamina"])
            rows = [
                {"label": "分类", "value": item.get("category") or "-"},
                {"label": "烹饪", "value": item.get("cooker") or "-"},
                {"label": "体力", "value": stamina_val},
                {"label": "品质", "value": grade_name(item.get("quality"), "SAB"), "grade": item.get("quality") or ""},
            ]
            if item.get("type") and item.get("type") != item.get("category"):
                rows.append({"label": "类型", "value": str(item["type"])})
            buff = item.get("buff")
            if isinstance(buff, dict) and buff.get("name"):
                rows.append({"label": "效果", "value": f"{buff.get('name')}{buff.get('tier', '')}"})
            neighbor = item.get("neighbor")
            neighbor_name = (
                neighbor.get("name")
                if isinstance(neighbor, dict)
                else (str(neighbor).strip() if neighbor else "")
            )
            if neighbor_name:
                rows.append({"label": "专属友邻", "value": str(neighbor_name)})
        elif kind == "crop":
            subtitle = f"{found.get('crop_kind', '')} · {item.get('variant', '')}".strip(" ·")
            rows = [
                {"label": "作物", "value": found.get("crop_kind") or "-"},
                {"label": "品种", "value": item.get("variant") or "-"},
                {"label": "品质", "value": grade_name(item.get("quality"))},
            ]
        else:
            ob = item.get("obtain") or {}
            subtitle = f"{item.get('category', '')} · {item.get('quality', '')}".strip(" ·")
            rows = [
                {"label": "地点", "value": ob.get("place") or "-"},
                {"label": "时段/天气", "value": f"{ob.get('time', '-')} / {ob.get('weather', '-')}"},
                {"label": "用途", "value": "、".join(item.get("usage") or []) or "-"},
                {"label": "留存建议", "value": item.get("sellPriority") or "-"},
            ]

        fallback_lines = [f"【{item['name']}】", subtitle, *(f"{r['label']}：{r['value']}" for r in rows)]
        if desc:
            fallback_lines.extend(["", desc])
        color = grade_color(item.get("quality") or item.get("grade"), "SAB" if kind in ("creature", "recipe") else "SABC")
        return HandlerResult.render(
            "detail.html",
            {
                "enTitle": "CODEX",
                "title": item["name"],
                "subtitle": subtitle,
                "sourceLabel": "本机星谷图鉴",
                "titleColor": color,
                "img_name": item["name"],
                "rows": rows,
                "desc": desc,
                "banner": {"kind": "warn", "text": WARN_BETA_TEXT},
            },
            "\n".join(fallback_lines),
        )

    def _handle_codex_list(self, kind: str, page_no: int = 1) -> HandlerResult:
        if kind == "花卉":
            charts = self.catalog.get_all_flower_charts()
            if not charts:
                return HandlerResult.plain("暂无花卉杂交数据。")
            for ch in charts:
                for nd in ch["nodes"]:
                    nd["img_name"] = nd["name"]
            max_w = max((c["width"] for c in charts), default=760)
            fb = "\n".join(
                ["【花卉杂交全流程】", *(f"▸ {c['family']}：{len(c['nodes'])} 个节点" for c in charts)]
            )
            return HandlerResult.render(
                "flowerchart.html",
                {
                    "enTitle": "HYBRID CHART",
                    "title": "花卉杂交全流程",
                    "subtitle": f"{len(charts)} 个花种",
                    "banner": {"kind": "warn", "text": WARN_BETA_TEXT},
                    "charts": charts,
                    "page_width": max(820, max_w + 60),
                },
                fb,
            )

        title, cols, rows = self.catalog.list_codex_category(kind)
        if not rows:
            return HandlerResult.plain(f"{kind}暂无数据。")

        page_size = 90
        total_pages = max(1, math.ceil(len(rows) / page_size))
        cur_page = max(1, min(page_no, total_pages))
        sub = rows[(cur_page - 1) * page_size : cur_page * page_size]
        subtitle = (
            f"第 {cur_page}/{total_pages} 页 · 共 {len(rows)} 项"
            if total_pages > 1
            else f"共 {len(rows)} 项"
        )
        foot = f"翻页：p{kind}列表 <页码>（第 {cur_page}/{total_pages} 页）" if total_pages > 1 else f"共 {len(rows)} 项"
        items_text = "、".join(r["name"] for r in sub)
        fb = f"【{title}】{subtitle}\n{items_text}\n{foot}"
        return HandlerResult.render(
            "datalist.html",
            {
                "enTitle": "PLANET CODEX",
                "title": title,
                "subtitle": subtitle,
                "cols": cols,
                "banner": {"kind": "warn", "text": WARN_BETA_TEXT},
                "groups": [{"items": sub}],
                "foot": foot,
            },
            fb,
        )

    def _handle_recipe(self, query: str) -> HandlerResult:
        res = self.catalog.find_recipe_or_by_ingredient(query)
        if res["mode"] == "empty":
            return HandlerResult.plain(
                f"共收录 {res['total']} 道菜谱。用法：\n"
                "p菜谱 <菜名> 查看详情\n"
                "p菜谱 <食材名> 反查可用该食材做的菜（含蔬菜/水果类通用）\n"
                "或发送「p菜谱列表」查看全部。"
            )
        if res["mode"] == "detail" and res["recipe"]:
            r = res["recipe"]
            stamina_val = "-" if r.get("stamina") is None else str(r["stamina"])
            rows = [
                {"label": "分类", "value": r.get("category") or "-"},
                {"label": "烹饪", "value": r.get("cooker") or "-"},
                {"label": "体力", "value": stamina_val},
                {"label": "品质", "value": grade_name(r.get("quality"), "SAB"), "grade": r.get("quality") or ""},
            ]
            if r.get("type") and r.get("type") != r.get("category"):
                rows.append({"label": "类型", "value": str(r["type"])})
            if isinstance(r.get("buff"), dict) and r["buff"].get("name"):
                rows.append({"label": "效果", "value": f"{r['buff']['name']}{r['buff'].get('tier', '')}"})
            if r.get("cuisine"):
                rows.append({"label": "风味", "value": str(r["cuisine"])})
            neighbor = r.get("neighbor")
            neighbor_name = (
                neighbor.get("name")
                if isinstance(neighbor, dict)
                else (str(neighbor).strip() if neighbor else "")
            )
            if neighbor_name:
                rows.append({"label": "专属友邻", "value": str(neighbor_name)})
            ings = [
                {
                    "name": "/".join(i.get("names") or []),
                    "meta": grade_name(i.get("quality"), "SAB"),
                    "img_name": (i.get("names") or [""])[0],
                    "color": grade_color(i.get("quality"), "SAB"),
                }
                for i in (r.get("ingredients") or [])
                if isinstance(i, dict)
            ]
            fb = [
                f"【菜谱 · {r['name']}】",
                *(f"{row['label']}：{row['value']}" for row in rows),
            ]
            if r.get("description"):
                fb.extend(["", str(r["description"])])
            if ings:
                fb.append("食材：" + format_recipe_ingredients(r))
            return HandlerResult.render(
                "detail.html",
                {
                    "enTitle": "RECIPE",
                    "title": r["name"],
                    "subtitle": " · ".join(p for p in (r.get("category"), r.get("cooker")) if p),
                    "sourceLabel": "本机菜谱图鉴",
                    "titleColor": grade_color(r.get("quality"), "SAB"),
                    "img_name": r["name"],
                    "rows": rows,
                    "desc": r.get("description") or "",
                    "groups": [{"label": "所需食材", "count": len(ings), "items": ings}] if ings else [],
                    "banner": {"kind": "warn", "text": WARN_BETA_TEXT},
                },
                "\n".join(fb),
            )

        matches = res["matches"]
        if not matches:
            return HandlerResult.plain(f"菜谱未找到「{query}」（按菜名或食材均无匹配）。")
        displayed = matches[:60]
        rows = [
            {
                "name": r["name"],
                "meta": " · ".join(
                    p
                    for p in (
                        str(r.get("category") or "").strip(),
                        str(r.get("cooker") or "").strip(),
                        f"体力{'-' if r.get('stamina') is None else r['stamina']}",
                    )
                    if p
                ),
                "lines": [f"配方：{format_recipe_ingredients(r)}"],
                "img_name": r["name"],
                "color": grade_color(r.get("quality"), "SAB"),
            }
            for r in displayed
        ]
        cols = 2 if len(rows) <= 6 else 3
        fb = "\n".join(
            [
                f"【含「{query}」的菜谱（共 {len(matches)} 道）】",
                *(
                    f"· {r['name']}（{r.get('category') or '-'} · {r.get('cooker') or '-'} · 体力{'-' if r.get('stamina') is None else r['stamina']}）｜配方：{format_recipe_ingredients(r)}"
                    for r in matches[:25]
                ),
            ]
        )
        return HandlerResult.render(
            "datalist.html",
            {
                "enTitle": "RECIPE SEARCH",
                "title": f"含「{query}」的菜谱（含通用分类）",
                "subtitle": f"共 {len(matches)} 道",
                "cols": cols,
                "banner": {"kind": "warn", "text": WARN_BETA_TEXT},
                "groups": [{"items": rows}],
                "foot": "发送 p菜谱 <菜名> 查看单道菜谱详情",
            },
            fb,
        )

    def _flower_usage_hint(self) -> str:
        flowers = self.loader.get_flowers_full().get("flowers") or []
        flower_names = [
            str(f.get("name") or "").strip()
            for f in flowers
            if isinstance(f, dict) and str(f.get("name") or "").strip()
        ]
        preferred = [n for n in ("白冰凌花", "红冰凌花", "黄向日葵") if n in flower_names]
        examples = preferred or flower_names[:3]
        example_text = "、".join(f"p花 {n}" for n in examples[:3]) if examples else "p花 <花卉名>"
        total_part = f"共收录 {len(flower_names)} 种花卉。" if flower_names else ""
        return (
            f"{total_part}用法：p花 <花卉名> 或 p花卉 <花卉名> 查看属性与杂交路线\n"
            f"示例：{example_text}\n"
            "或发送「p花卉列表」查看全部花卉杂交全流程，「p花卉种子」查询特色花卉种子。"
        )

    def _handle_flower_detail(self, query: str) -> HandlerResult:
        if not query:
            return HandlerResult.plain(self._flower_usage_hint())
        hit, chart = self.catalog.find_flower_and_chart(query)
        if not hit:
            return HandlerResult.plain(
                f"未找到花卉「{query}」。可发送「p花卉列表」查看全部花卉，或试试「p花 白冰凌花」「p花 红冰凌花」。"
            )
        recipes_txt = self.catalog.get_flower_recipes_text(hit.get("family") or "", hit.get("name"))
        fb_lines = [
            f"【花卉 · {hit['name']}】",
            f"花种：{hit.get('family') or '-'}｜颜色：{'、'.join(hit.get('colors') or []) or '-'}｜品质：{grade_name(hit.get('grade'))}",
            f"产地：{hit.get('area') or '-'}",
        ]
        if recipes_txt:
            fb_lines.append("杂交路线：")
            fb_lines.extend(recipes_txt)
        if not chart:
            return HandlerResult.plain("\n".join(fb_lines))
        for nd in chart["nodes"]:
            nd["img_name"] = nd["name"]
        attrs = [
            {"label": "花种", "value": hit.get("family") or "-"},
            {"label": "颜色", "value": "、".join(hit.get("colors") or []) or "-"},
            {"label": "品质", "value": grade_name(hit.get("grade"))},
            {"label": "产地", "value": hit.get("area") or "-"},
        ]
        return HandlerResult.render(
            "flowerchart.html",
            {
                "enTitle": "FLOWER",
                "title": f"花卉 · {hit['name']}",
                "subtitle": f"{hit.get('family') or ''} · 杂交培育路线",
                "banner": {"kind": "warn", "text": WARN_BETA_TEXT},
                "hero": {
                    "img_name": hit["name"],
                    "name": hit["name"],
                    "sub": f"{hit.get('family') or ''} · {grade_name(hit.get('grade'))}",
                    "attrs": attrs,
                },
                "charts": [chart],
                "page_width": max(820, chart["width"] + 60),
            },
            "\n".join(fb_lines),
        )

    def _neighbor_usage_hint(self) -> str:
        neighbors = self.loader.get_neighbors_full()
        names = [
            str(n.get("name") or "").strip()
            for n in neighbors
            if isinstance(n, dict) and str(n.get("name") or "").strip()
        ]
        examples = _pick_preferred_names(names, ("云果", "缇卡", "热贝尔"), limit=3)
        example_text = "、".join(f"p友邻 {name}" for name in examples) if examples else "p友邻 <名字>"
        total_part = f"共收录 {len(names)} 位友邻。" if names else ""
        return (
            f"{total_part}用法：p友邻 <名字> 或 p好感 <名字> 查看友邻好感档案与送礼攻略\n"
            f"示例：{example_text}\n"
            "或发送「p友邻列表」查看全部友邻。"
        )

    def _handle_neighbor(self, query: str) -> HandlerResult:
        if not query:
            return HandlerResult.plain(self._neighbor_usage_hint())
        n = self.catalog.find_neighbor(query)
        if not n:
            return HandlerResult.plain(f"未找到友邻「{query}」。可发送「p友邻列表」查看全部。")
        _, bd_cd = calc_birthday_countdown(str(n.get("birthday") or ""))
        rows = [
            {"label": "出身", "value": n.get("origin") or "-"},
            {"label": "生日", "value": f"{n.get('birthday') or '-'}（{bd_cd}）"},
            {"label": "职业", "value": n.get("job") or "-"},
        ]
        g = n.get("giftGuide") or {}
        gift_items = [
            {"name": k, "meta": g.get(k) or "-"} for k in ("功能", "喜爱", "好感", "反感")
        ]
        like_items = [
            {"name": lk["name"], "img_name": lk["name"]}
            for lk in (n.get("likes") or [])[:8]
            if isinstance(lk, dict) and lk.get("name")
        ]
        fb = [
            f"【友邻 · {n['name']}】",
            f"出身：{n.get('origin') or '-'}｜职业：{n.get('job') or '-'}｜生日：{n.get('birthday') or '-'}（{bd_cd}）",
            f"能力：{n.get('intro_title') or '-'}",
            "送礼攻略：",
            *(f"  {k}：{g.get(k) or '-'}" for k in ("功能", "喜爱", "好感", "反感")),
        ]
        if n.get("intro_text"):
            fb.extend(["", str(n["intro_text"])])
        groups = [{"label": "送礼攻略", "count": 4, "items": gift_items}]
        if like_items:
            groups.append({"label": "喜爱礼物", "count": len(like_items), "items": like_items})
        return HandlerResult.render(
            "detail.html",
            {
                "enTitle": "NEIGHBOR",
                "title": n["name"],
                "subtitle": f"{n.get('origin', '')} · {n.get('job', '')}".strip(" ·"),
                "sourceLabel": "本机友邻图鉴",
                "img_name": n["name"],
                "rows": rows,
                "desc": f"{'能力：' + n['intro_title'] + chr(10) if n.get('intro_title') else ''}{n.get('intro_text') or ''}",
                "groups": groups,
                "banner": {"kind": "warn", "text": WARN_BETA_TEXT},
            },
            "\n".join(fb),
        )

    def _handle_island_list(self) -> HandlerResult:
        regions = self.catalog.list_starsea_regions()
        if not regions:
            return HandlerResult.plain("暂无星屿数据。")
        messages: list[PluginMessage] = []
        for reg in regions:
            fb_lines = [
                f"【星海地图 · {reg['title']}】",
                *(f"{i['no']}. {i['name']}（{i['type']}）｜特产：{i['specialty']}" for i in reg["islands"]),
                f"可能出现友邻：{'、'.join(n['name'] for n in reg['neighbors'])}",
            ]
            messages.append(
                PluginMessage(
                    text="\n".join(fb_lines),
                    template="starseamap.html",
                    template_data={
                        "enTitle": "STARSEA",
                        "title": "星海地图",
                        "subtitle": reg["title"],
                        "banner": {"kind": "warn", "text": WARN_BETA_TEXT},
                        "region": reg,
                    },
                )
            )
        return HandlerResult(messages=messages)

    def _island_usage_hint(self) -> str:
        regions = self.catalog.list_starsea_regions()
        all_islands = [
            isl
            for reg in regions
            for isl in (reg.get("islands") or [])
            if isinstance(isl, dict)
        ]
        island_names = [str(isl.get("name") or "").strip() for isl in all_islands if str(isl.get("name") or "").strip()]
        examples = _pick_preferred_names(island_names, ("夜栀之屿", "竹音流水之屿", "望洋之屿"), limit=3)
        example_text = "、".join(f"p星屿 {name}" for name in examples) if examples else "p星屿 <岛屿名>"
        total_part = f"共收录 {len(regions)} 个星区、{len(island_names)} 座星屿。" if island_names else ""
        return (
            f"{total_part}用法：p星屿 <岛屿名> 查看单岛物种产出与特产图鉴\n"
            f"示例：{example_text}\n"
            "也可发送「p星屿列表」查看全部星海地图，或「p星屿特产 <特产/材料名>」按特产反查星屿。"
        )

    def _island_specialty_usage_hint(self) -> str:
        regions = self.catalog.list_starsea_regions()
        all_islands = [
            isl
            for reg in regions
            for isl in (reg.get("islands") or [])
            if isinstance(isl, dict)
        ]
        island_names = [str(isl.get("name") or "").strip() for isl in all_islands if str(isl.get("name") or "").strip()]
        island_examples = _pick_preferred_names(island_names, ("夜栀之屿", "竹音流水之屿", "望洋之屿"), limit=3)

        specialty_tokens: list[str] = []
        for isl in all_islands:
            raw_sp = str(isl.get("specialty") or "").strip()
            for part in re.split(r"[/／、，,]+", raw_sp):
                token = part.strip()
                if token and token not in ("无", "-") and token not in specialty_tokens:
                    specialty_tokens.append(token)
        sp_examples = _pick_preferred_names(specialty_tokens, ("龙血木", "冰凌花", "竹子"), limit=3)
        sp_example_text = (
            "、".join(f"p星屿特产 {sp}" for sp in sp_examples)
            if sp_examples
            else "p星屿特产 <特产/材料名>"
        )
        island_hint = (
            f"参考星屿：{'、'.join(island_examples)}（可发送 p星屿 <岛屿名> 查看单岛详情）\n"
            if island_examples
            else ""
        )
        return (
            "用法：p星屿特产 <特产/材料名> 按特产或物种反查所在星屿\n"
            f"示例：{sp_example_text}\n"
            f"{island_hint}"
            "或发送「p星屿列表」查看全部星屿与特产总览。"
        )

    def _handle_island_detail(self, query: str) -> HandlerResult:
        if not query:
            return HandlerResult.plain(self._island_usage_hint())
        single = self.catalog.find_island(query)
        if not single:
            return HandlerResult.plain(f"未找到岛屿「{query}」。可发送「p星屿列表」查看全部。")
        isl = single["island"]
        sp_names = [s["name"] for s in single["species"]]
        note_suffix = f" ｜ 备注：{isl['note']}" if isl.get("note") else ""
        fb = "\n".join(
            [
                f"【{single['region_title']} · {isl['name']}】",
                f"编号：{isl['no']} ｜ 类型：{isl['type']}",
                f"特产：{isl['specialty']}{note_suffix}",
                f"物种 {len(sp_names)} 种：{'、'.join(sp_names)}",
                f"可能出现友邻：{'、'.join(n['name'] for n in single['neighbors'])}",
            ]
        )
        return HandlerResult.render(
            "starseamap.html",
            {
                "enTitle": "STARSEA",
                "title": f"星屿 · {isl['name']}",
                "subtitle": single["region_title"],
                "banner": {"kind": "warn", "text": WARN_BETA_TEXT},
                "single": single,
            },
            fb,
        )

    def _handle_island_specialty(self, query: str) -> HandlerResult:
        if not query:
            return HandlerResult.plain(self._island_specialty_usage_hint())
        lines = self.catalog.search_islands_by_specialty(query)
        if not lines:
            return HandlerResult.plain(f"未找到含「{query}」的岛屿特产/物种。")
        return HandlerResult.plain("\n".join([f"【星屿特产反查：{query}】", *lines]))

    def _handle_guides(self, query: str) -> HandlerResult:
        guides = self.catalog.query_guides(query)
        if not guides:
            return HandlerResult.plain(f"未找到与「{query}」相关的攻略条目。可发送「p开荒」查看前 7 天开荒清单。")
        if not query:
            sections = [
                {
                    "title": f"第 {g['day']} 天 · {g['name']}",
                    "badge": f"{len(g.get('tasks') or [])} 项任务",
                    "badgeType": "mint",
                    "rows": [
                        {"label": f"[{t.get('priority', '中')}]", "value": t.get("title", "")}
                        for t in (g.get("tasks") or [])[:3]
                    ],
                }
                for g in guides
            ]
            fb = "\n".join(
                [
                    "【星布谷地开荒攻略总览（前 7 天）】",
                    *(
                        f"▸ 第{g['day']}天：{'；'.join(t.get('title', '') for t in (g.get('tasks') or [])[:2])}"
                        for g in guides
                    ),
                    "\n发送「p开荒 第1天」或「p攻略 <关键词>」查看详细任务与避坑建议。",
                ]
            )
            return HandlerResult.render(
                "card.html",
                {
                    "enTitle": "PLANET GUIDE",
                    "title": "星布谷地开荒攻略",
                    "subtitle": "发送「p开荒 第N天」查看每日详情与避坑清单",
                    "sourceLabel": "本地开荒知识库",
                    "sections": sections,
                },
                fb,
            )

        g = guides[0]
        rows = [
            {"label": f"任务（{t.get('priority', '中')}）", "value": f"{t.get('title', '')}（完成：{t.get('doneCondition', '-')}）"}
            for t in (g.get("tasks") or [])
        ]
        pitfalls = [{"label": f"避坑 {i}", "value": p} for i, p in enumerate(g.get("pitfalls") or [], 1)]
        fb_lines = [
            f"【{g['name']}】",
            *(f"· [{t.get('priority', '中')}] {t.get('title', '')}" for t in (g.get("tasks") or [])),
        ]
        if g.get("pitfalls"):
            fb_lines.append("避坑提示：")
            fb_lines.extend(f"  ⚠ {p}" for p in g["pitfalls"])
        sections = [{"title": "重点任务", "badge": f"Day {g.get('day', '')}", "badgeType": "gold", "rows": rows}]
        if pitfalls:
            sections.append({"title": "避坑指南", "badge": "注意", "badgeType": "warn", "rows": pitfalls})
        return HandlerResult.render(
            "card.html",
            {
                "enTitle": "PLANET GUIDE",
                "title": g["name"],
                "subtitle": str(g.get("source") or "本地开荒攻略"),
                "sourceLabel": "本地开荒知识库",
                "sections": sections,
            },
            "\n".join(fb_lines),
        )

    async def _handle_veg_price(self, arg: str) -> HandlerResult:
        pm = re.fullmatch(r"图片(?:\s*(\d+))?", arg)
        image_mode = bool(pm)
        page_no = int(pm.group(1) or 1) if pm else 1
        kw = "" if image_mode else arg
        return await self.build_veg_price_result(kw, image_mode=image_mode, page_no=page_no)

    async def build_veg_price_result(
        self, crop: str = "", *, image_mode: bool = False, page_no: int = 1
    ) -> HandlerResult:
        kw = (crop or "").strip()
        view = await self.community.get_veg_prices_view(kw)
        crops = view["crops"]
        presets = view["presets"]
        hint = (
            f"\n发布格式：p菜价 发布 <价1> <价2> <价3>（顺序：{'，'.join(f'{i + 1}={c}' for i, c in enumerate(presets))}）"
            if presets and self.config.enable_account_binding
            else ""
        )
        if not crops:
            if view.get("error"):
                return HandlerResult.plain(f"当前暂无菜价数据（上游接口暂不可用，请稍后再试）。{hint}")
            if kw:
                return HandlerResult.plain(f"本轮暂无「{kw}」的菜价数据。{hint}")
            return HandlerResult.plain(f"本轮暂无菜价数据，请稍后再试。{hint}")

        title = f"菜价 · {kw}" if kw else "今日菜价"
        subtitle = f"{view['round_label']} · 距下次刷新 {view['countdown']} · {view['source_name']}{'（Mock）' if view['is_mock'] else ''}"

        if image_mode:
            rows = []
            for entry in crops:
                for row in entry["top5"]:
                    p_str = int(row["price"]) if float(row["price"]).is_integer() else row["price"]
                    meta = " · ".join(
                        p for p in (f"星空码 {row['star']}" if row["star"] and row["star"] != "-" else "", row["author"]) if p
                    )
                    rows.append({"name": f"{entry['crop']} · {p_str}", "meta": meta, "img_name": entry["crop"]})
            page_size = 60
            total_pages = max(1, math.ceil(len(rows) / page_size))
            cur = max(1, min(page_no, total_pages))
            sub = rows[(cur - 1) * page_size : cur * page_size]
            foot = (
                f"第 {cur}/{total_pages} 页 · 发送 p菜价 图片 <页码> 翻页"
                if not kw
                else f"第 {cur}/{total_pages} 页 · 共 {len(rows)} 条菜价记录"
            )
            fb_lines = [
                f"【{title}】{subtitle}",
                *(f"· {r['name']}（{r['meta']}）" if r.get("meta") else f"· {r['name']}" for r in sub),
            ]
            if total_pages > 1:
                fb_lines.append(foot)
            fb = "\n".join(fb_lines)
            return HandlerResult.render(
                "datalist.html",
                {
                    "enTitle": "VEG PRICE",
                    "title": title,
                    "subtitle": subtitle,
                    "cols": 3,
                    "banner": {"kind": "brand"},
                    "groups": [{"items": sub}],
                    "foot": foot,
                },
                fb,
            )

        lines = [f"【{title}】{subtitle}", "使用星空码访问星球即可"]
        for entry in crops[:12]:
            lines.append(f"\n▸ {entry['crop']}菜价排行（前5）：")
            for idx, row in enumerate(entry["top5"], 1):
                p_str = int(row["price"]) if float(row["price"]).is_integer() else row["price"]
                lines.append(f"  {idx}. {row['star']}  {p_str}碎钱")
        if hint:
            lines.append(hint)
        return HandlerResult.plain("\n".join(lines))

    async def _handle_shop(self, *, keyword: str, page_no: int, dedup: bool) -> HandlerResult:
        try:
            groups, empty_msg = await self.community.get_shop_groups(keyword=keyword, dedup=dedup)
        except Exception as exc:
            return HandlerResult.plain(f"使用星空码访问星球即可\n读取格连商店失败：{redact_secrets(str(exc))}")
        if not groups:
            return HandlerResult.plain(f"使用星空码访问星球即可\n{empty_msg}")

        page_groups, cur_page, total_pages, total = _paginate_groups(groups, page_no=page_no, page_size=80)
        title = "格连商店" if dedup else "格连商店 · 详细（未去重）"
        if keyword:
            title = f"{title} · {keyword}"
        subtitle = f"第 {cur_page}/{total_pages} 页 · 共 {total} 件" if total_pages > 1 else f"共 {total} 件"
        note_text = "商品数据：已去重（同名商品仅显示一次）" if dedup else "商品数据：未去重（含重复商品）"
        detail_hint = "指令：p商店 详细 查看未去重完整数据" if dedup else "指令：p商店 查看去重图"
        cmd_base = "商店" if dedup else "商店 详细"
        page_hint = (
            f"翻页指令：p{cmd_base} <页码>{f' {keyword}' if keyword else ''}（第 {cur_page}/{total_pages} 页）"
            if total_pages > 1
            else ""
        )
        fb_lines = [f"【{title}】{subtitle}", note_text]
        star_lines: list[str] = []
        seen_star_codes: set[str] = set()
        for g in page_groups:
            fb_lines.append(f"{g['label']}（{g['count']}）：{'、'.join(it['name'] for it in g['items'])}")
            code = str(g.get("star_code") or "").strip()
            code_key = code.upper()
            if code and code_key not in seen_star_codes:
                seen_star_codes.add(code_key)
                item_names = [
                    str(it.get("name") or "").strip()
                    for it in (g.get("items") or [])
                    if str(it.get("name") or "").strip()
                ]
                if not item_names:
                    star_lines.append(code)
                elif len(item_names) > 3:
                    star_lines.append(f"{code}（{'、'.join(item_names[:3])} 等{len(item_names)}件）")
                else:
                    star_lines.append(f"{code}（{'、'.join(item_names)}）")
        fb_lines.append(detail_hint)
        if page_hint:
            fb_lines.append(page_hint)
        star_caption = "星空码（方便复制）：\n" + "\n".join(star_lines) if star_lines else ""
        return HandlerResult.render(
            "shopboard.html",
            {
                "enTitle": "GLENN SHOP",
                "title": title,
                "subtitle": subtitle,
                "deduped": dedup,
                "noteText": note_text,
                "groups": page_groups,
                "detailHint": detail_hint,
                "pageHint": page_hint,
                "banner": {"kind": "brand"},
            },
            "\n".join(fb_lines),
            caption=star_caption,
        )

    async def _handle_trade_list(
        self, kind: Literal["寄售", "求购"], *, keyword: str, page_no: int
    ) -> HandlerResult:
        rows, empty_msg = await self.community.list_trades(kind, keyword=keyword)
        if not rows:
            return HandlerResult.plain(f"使用星空码访问星球即可\n{empty_msg}")
        page_size = 60
        total_pages = max(1, math.ceil(len(rows) / page_size))
        cur = max(1, min(page_no, total_pages))
        sub = rows[(cur - 1) * page_size : cur * page_size]
        title = f"星光小站 · {kind}{f' · {keyword}' if keyword else ''}"
        subtitle = f"第 {cur}/{total_pages} 页 · 共 {len(rows)} 条" if total_pages > 1 else f"共 {len(rows)} 条"
        trade_lines = [
            f"· {r['name']}（{r['meta']}）" if r.get("meta") else f"· {r['name']}"
            for r in sub
        ]
        foot = f"翻页：p{kind} <页码>{f' {keyword}' if keyword else ''}"
        fb_parts = [
            f"【{title}】{subtitle}",
            "使用星空码访问星球即可",
            *trade_lines,
        ]
        if total_pages > 1:
            fb_parts.append(f"{foot}（第 {cur}/{total_pages} 页）")
        fb = "\n".join(fb_parts)
        return HandlerResult.render(
            "datalist.html",
            {
                "enTitle": "CONSIGNMENT" if kind == "寄售" else "WANTED",
                "title": title,
                "subtitle": subtitle,
                "cols": 3,
                "banner": {"kind": "brand"},
                "groups": [{"items": sub}],
                "foot": foot,
            },
            fb,
        )

    async def _handle_team_list(
        self,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = True,
        from_llm: bool = False,
    ) -> HandlerResult:
        try:
            items = await self.community.list_teams(
                scope_key=scope_key,
                record_snapshot=record_snapshot,
            )
        except Exception as exc:
            return HandlerResult.plain(f"当前联机组队上游接口暂不可用：{redact_secrets(str(exc))}")
        if not items:
            if self.config.enable_account_binding:
                return HandlerResult.plain("暂无联机组队。可发送「p组队 发布 <类型> <名称> <人数> <月/日 时:分>」发起。")
            return HandlerResult.plain("当前暂无联机组队。")
        rows = []
        fb = ["【联机组队】"]
        for idx, t in enumerate(items, 1):
            mates = [
                m.get("displayName") or m.get("nickname") or ""
                for m in (t.get("members") or [])
                if isinstance(m, dict) and not m.get("isHost")
            ]
            mate_str = "、".join(x for x in mates if x) or "暂无"
            lines = [
                f"发起人：{t.get('authorName') or '-'}",
                f"UID：{t.get('authorUid') or '-'}",
                f"星空码：{t.get('starCode') or '-'}",
                f"队员：{mate_str}",
                f"人数：{t.get('memberCount') or 1}/{t.get('maxPlayers') or '-'}",
            ]
            if t.get("startAt"):
                lines.append(f"开始：{format_bj_short(t['startAt'])}")
            rows.append({"name": f"#{idx} {t.get('title', '')}（{t.get('game', '')}）", "lines": lines})
            fb.append(
                f"#{idx} {t.get('title', '')}（{t.get('game', '')}）｜发起人 {t.get('authorName') or '-'}｜"
                f"星空码 {t.get('starCode') or '-'}｜人数 {t.get('memberCount') or 1}/{t.get('maxPlayers') or '-'}"
            )
        foot = "使用星空码访问星球即可"
        if self.config.enable_account_binding:
            if from_llm or not record_snapshot:
                fb.append("如需加入队伍，请先发送「p组队」获取当前群的可操作编号。")
                foot = "如需加入队伍，请先发送 p组队 获取当前群的可操作编号"
            else:
                fb.append("发送「p组队 加入 <编号>」即可加入。")
                foot = "p组队 加入 <编号> 加入"
        return HandlerResult.render(
            "datalist.html",
            {
                "enTitle": "TEAM UP",
                "title": "联机组队",
                "subtitle": f"共 {len(items)} 支",
                "banner": {"kind": "brand"},
                "cols": 2,
                "groups": [{"items": rows}],
                "foot": foot,
            },
            "\n".join(fb),
        )

    async def _handle_ranking(self, species: str | None) -> HandlerResult:
        res = await self.community.query_ranking(species)
        entries = sorted(
            [e for e in (res.data or []) if e.status == "approved"],
            key=lambda e: e.size_cm,
            reverse=True,
        )[:12]
        if not entries:
            if not res.ok and res.error and "暂无可用数据" not in res.error:
                return HandlerResult.plain("当前巨物排行榜上游接口暂不可用，请稍后再试。")
            if species:
                if self.config.enable_account_binding:
                    return HandlerResult.plain(
                        f"暂无「{species}」的上榜记录。发送「p排行 提交 {species} <尺寸> <捕获次数>」并附带截图抢占榜首！"
                    )
                return HandlerResult.plain(f"当前暂无「{species}」的巨物排行记录。")
            return HandlerResult.plain("当前暂无巨物排行记录。")
        title = f"{species} · 巨物排行榜" if species else "星布谷地巨物总榜"
        src_label = f"{res.meta.source_name}{'（Mock）' if res.meta.is_mock else ''}"
        fb_lines = [
            f"【{title}】（来源：{src_label}）",
            *(
                f"#{i} {e.species} [{e.category}] — {e.size_cm} cm（捕获 {e.catch_count} 次 · {e.player_name}）"
                for i, e in enumerate(entries, 1)
            ),
        ]
        if self.config.enable_account_binding:
            fb_lines.append("\n提交记录：p排行 提交 <物种名> <尺寸> <捕获次数>（需附图片）")
        fb = "\n".join(fb_lines)
        tmpl_entries = [
            {
                "species": e.species,
                "category": e.category,
                "sizeCm": e.size_cm,
                "catchCount": e.catch_count,
                "playerName": e.player_name,
                "img_name": e.species,
            }
            for e in entries
        ]
        return HandlerResult.render(
            "ranking.html",
            {
                "enTitle": "GIANT RANKING",
                "title": title,
                "subtitle": "按尺寸（cm）降序 · 同玩家同物种仅保留最大尺寸记录",
                "sourceLabel": src_label,
                "isMock": res.meta.is_mock,
                "banner": {"kind": "brand"},
                "entries": tmpl_entries,
            },
            fb,
        )

    async def _handle_activity_list(
        self,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = True,
        from_llm: bool = False,
    ) -> HandlerResult:
        try:
            acts = await self.community.list_activities(
                scope_key=scope_key,
                record_snapshot=record_snapshot,
            )
        except Exception as exc:
            return HandlerResult.plain(f"读取社区活动失败：{redact_secrets(str(exc))}")
        if not acts:
            return HandlerResult.plain("当前暂无进行中的社区活动。")
        rows = [
            {
                "name": f"#{idx} {a.get('title', '')}",
                "meta": (
                    f"{a.get('startTime', '')} ~ {a['endTime']}"
                    if a.get("endTime")
                    else str(a.get("startTime", ""))
                ),
            }
            for idx, a in enumerate(acts, 1)
        ]
        detail_prompt = (
            "\n继续直接询问对应活动编号（如「查看活动 1 详情」）即可查看详情"
            if from_llm
            else "\n发送「p社区活动 <编号>」查看详情"
        )
        foot = (
            "直接询问对应活动编号查看详情"
            if from_llm
            else "p社区活动 <编号> 查看详情"
        )
        fb = "\n".join(
            [
                "【社区活动】",
                *(f"#{idx} {a.get('title', '')}｜{a.get('startTime', '')}~{a.get('endTime', '')}" for idx, a in enumerate(acts, 1)),
                detail_prompt,
                ACTIVITY_DISCLAIMER,
            ]
        )
        return HandlerResult.render(
            "datalist.html",
            {
                "enTitle": "EVENTS",
                "title": "社区活动",
                "subtitle": f"共 {len(acts)} 个",
                "banner": {"kind": "brand"},
                "cols": 3,
                "groups": [{"items": rows}],
                "warnText": ACTIVITY_DISCLAIMER,
                "foot": foot,
            },
            fb,
        )

    async def _handle_activity_search(
        self,
        query: str,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = False,
    ) -> HandlerResult:
        try:
            hits = await self.community.search_activities(
                query,
                scope_key=scope_key,
                record_snapshot=record_snapshot,
            )
        except Exception as exc:
            return HandlerResult.plain(f"读取社区活动失败：{redact_secrets(str(exc))}")
        if not hits:
            return HandlerResult.plain(f"未找到与「{query}」相关的社区活动。")
        rows = [
            {"name": a.get("title", ""), "meta": f"{a.get('startTime', '')} {a.get('reward', '')[:24]}".strip()}
            for a in hits
        ]
        fb = "\n".join(
            [f"【社区活动 · {query}】", *(f"· {a.get('title', '')}（{a.get('startTime', '')}）" for a in hits), ACTIVITY_DISCLAIMER]
        )
        return HandlerResult.render(
            "datalist.html",
            {
                "enTitle": "EVENTS",
                "title": f"社区活动 · {query}",
                "subtitle": f"共 {len(hits)} 个",
                "banner": {"kind": "brand"},
                "cols": 3,
                "groups": [{"items": rows}],
                "warnText": ACTIVITY_DISCLAIMER,
            },
            fb,
        )

    async def _handle_activity_detail(
        self,
        no: int,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = True,
        from_llm: bool = False,
    ) -> HandlerResult:
        a = await self.community.get_activity_by_no(
            no,
            scope_key=scope_key,
            record_snapshot=record_snapshot,
        )
        if not a:
            if from_llm:
                return HandlerResult.plain(
                    f"未找到活动 #{no}，请先询问社区活动列表获取当前有效活动编号。"
                )
            return HandlerResult.plain(f"未找到活动 #{no}，请先发送「p社区活动」查看列表。")
        text = "\n".join(
            [
                f"【社区活动 · {a.get('title', '')}】",
                f"活动编号：#{no}" + (f" ｜ 主办方：{a['organizer']}" if a.get("organizer") else ""),
                f"报名：{a.get('signupTime') or '-'}",
                f"开始：{a.get('startTime') or '-'} ｜ 结束：{a.get('endTime') or '-'}",
                f"参与方式：{a.get('link') or '见主办方公告'}",
                f"活动奖励：{str(a.get('reward') or '-').replace(chr(10), ' / ')}",
                f"活动详情：{a.get('detail') or '-'}",
                "",
                ACTIVITY_DISCLAIMER,
            ]
        )
        imgs = [a["imageUrl"]] if a.get("imageUrl") else []
        return HandlerResult(messages=[PluginMessage(text=text, image_urls=imgs)])

    async def _handle_workshop(self, keyword: str = "") -> HandlerResult:
        kw = (keyword or "").strip()
        try:
            items = await self.community.list_planet_shares(kw)
        except Exception as exc:
            return HandlerResult.plain(f"当前谷地工坊上游接口暂不可用：{redact_secrets(str(exc))}")
        if not items:
            if kw:
                return HandlerResult.plain(f"谷地工坊未找到与「{kw}」相关的星球分享。\n工坊工具：{PETITMAKER_URL}")
            return HandlerResult.plain(f"谷地工坊暂无内容。\n工坊工具：{PETITMAKER_URL}")
        title = f"谷地工坊 · {kw}" if kw else "谷地工坊"
        rows = []
        fb_lines = [f"【{title}】共 {len(items)} 条"]
        for i, p in enumerate(items, 1):
            author = str(p.get("author") or p.get("authorName") or "").strip()
            desc = str(p.get("desc") or p.get("description") or "").strip()
            meta = " · ".join(part for part in (author, desc[:36] if desc else "") if part)
            rows.append({"name": p.get("title") or "星球分享", "meta": meta})
            if i <= 25:
                tail = f"（{meta}）" if meta else ""
                fb_lines.append(f"{i}. {p.get('title') or '星球分享'}{tail}")
        fb_lines.append(f"工坊工具：{PETITMAKER_URL}")
        foot = (
            f"工坊工具：{PETITMAKER_URL}"
            if kw
            else f"支持 p谷地工坊 <关键词> 筛选 ｜ 工坊工具：{PETITMAKER_URL}"
        )
        return HandlerResult.render(
            "datalist.html",
            {
                "enTitle": "WORKSHOP",
                "title": title,
                "subtitle": f"共 {len(items)} 条",
                "banner": {"kind": "brand"},
                "cols": 3,
                "groups": [{"items": rows}],
                "foot": foot,
            },
            "\n".join(fb_lines),
        )

    async def _handle_query_codes(self) -> HandlerResult:
        active, res = await self.catalog.get_active_codes()
        if not active:
            return HandlerResult.plain("当前暂无生效中的官方兑换码。")
        fb = "\n".join(
            [
                "【星布谷地有效兑换码】",
                *(
                    f"▸ {c.code}{f'【{c.server}】' if c.server else ''}\n"
                    f"  奖励：{c.reward}{f' | 有效期至：{c.valid_until}' if c.valid_until else ''}"
                    f"{f'{chr(10)}  说明：{c.note}' if c.note else ''}"
                    for c in active
                ),
            ]
        )
        sections = [
            {
                "title": f"{c.code}【{c.server}】" if c.server else c.code,
                "badge": c.server or (f"有效至 {c.valid_until}" if c.valid_until else "长期有效"),
                "badgeType": "mint",
                "rows": [
                    {"label": "奖励内容", "value": c.reward},
                    *([{"label": "服务器", "value": c.server}] if c.server else []),
                    *([{"label": "说明", "value": c.note}] if c.note else []),
                ],
            }
            for c in active
        ]
        return HandlerResult.render(
            "card.html",
            {
                "enTitle": "REDEEM CODES",
                "title": "星布谷地官方兑换码",
                "subtitle": "自动隐藏已过期兑换码",
                "sourceLabel": res.meta.source_name,
                "isMock": res.meta.is_mock,
                "sections": sections,
            },
            fb,
        )

    async def _handle_public_news(self, cmd: str) -> HandlerResult:
        if "公告" in cmd:
            kind: Literal["all", "official", "hot", "guide"] = "official"
            title = "星布谷地官方公告"
            subtitle = "来源：米游社星布谷地官方版区 (gids=10, forum=949)"
        elif "热帖" in cmd:
            kind = "hot"
            title = "星布谷地社区热帖"
            subtitle = "来源：米游社星空街市热门讨论 (gids=10, forum=950)"
        elif "攻略" in cmd:
            kind = "guide"
            title = "星布谷地精品攻略"
            subtitle = "来源：米游社星空街市加精内容 (gids=10, forum=950)"
        else:
            kind = "all"
            title = "星布谷地公告与社区资讯"
            subtitle = "来源：米游社星布谷地公开版区 · 支持「p公告」「p热帖」「p攻略帖」分类查看"

        res = await self.community.query_public_news(kind=kind, limit=3)
        items = res.data or []
        if not items:
            return HandlerResult.plain("当前暂无最新资讯或上游接口暂不可用，请稍后再试。")
        is_mock = bool(res.meta.is_mock or all(n.is_mock for n in items))
        src_label = f"{res.meta.source_name}{'（Mock）' if is_mock else ''}"
        fb_lines = [f"【{title}】（来源：{src_label}）"]
        for n in items:
            meta = " · ".join(p for p in (n.origin, format_short_time(n.published_at)) if p)
            meta_part = f"（{meta}）" if meta else ""
            fb_lines.append(
                f"▸ [{_KIND_META.get(n.kind, ('资讯', 'mint'))[0]}] {n.title}\n"
                f"  摘要：{n.summary}\n"
                f"  链接：{n.url}{meta_part}"
            )
        fb = "\n".join(fb_lines)
        tmpl_items = []
        for n in items:
            label_default, badge_type = _KIND_META.get(n.kind, ("资讯", "mint"))
            stats = []
            if n.view_count is not None:
                stats.append(f"浏览 {_fmt_stat_count(n.view_count)}")
            if n.like_count is not None:
                stats.append(f"点赞 {_fmt_stat_count(n.like_count)}")
            if n.reply_count is not None:
                stats.append(f"评论 {_fmt_stat_count(n.reply_count)}")
            tmpl_items.append(
                {
                    "title": n.title,
                    "summary": n.summary,
                    "url": n.url,
                    "cover": n.cover,
                    "author": n.author,
                    "origin": n.origin,
                    "isTop": n.is_top,
                    "badge": n.label or label_default,
                    "badgeType": badge_type,
                    "publishedText": format_short_time(n.published_at),
                    "statsText": " · ".join(stats),
                }
            )
        return HandlerResult.render(
            "news.html",
            {
                "enTitle": "PLANET NEWS",
                "title": title,
                "subtitle": subtitle,
                "sourceLabel": src_label,
                "isMock": is_mock,
                "items": tmpl_items,
                "notice": "发送「p资讯订阅」可在本群开启/关闭米游社官方公告定时推送。",
            },
            fb,
        )

    # ---------- Public read-only query builders (reused by LLM tools) ----------

    def build_codex_detail_result(self, query: str, *, cmd_alias: str = "图鉴") -> HandlerResult:
        return self._handle_codex_detail((query or "").strip(), cmd_alias=cmd_alias)

    def build_codex_list_result(self, kind: str, page_no: int = 1) -> HandlerResult:
        if kind == "星屿":
            return self._handle_island_list()
        return self._handle_codex_list(kind, page_no)

    def build_recipe_result(self, query: str) -> HandlerResult:
        return self._handle_recipe((query or "").strip())

    def build_flower_detail_result(self, query: str) -> HandlerResult:
        return self._handle_flower_detail((query or "").strip())

    def build_neighbor_result(self, query: str) -> HandlerResult:
        return self._handle_neighbor((query or "").strip())

    def build_island_list_result(self) -> HandlerResult:
        return self._handle_island_list()

    def build_island_detail_result(self, query: str) -> HandlerResult:
        return self._handle_island_detail((query or "").strip())

    def build_island_specialty_result(self, query: str) -> HandlerResult:
        return self._handle_island_specialty((query or "").strip())

    async def build_shop_result(
        self, *, keyword: str = "", page_no: int = 1, dedup: bool = True
    ) -> HandlerResult:
        return await self._handle_shop(keyword=(keyword or "").strip(), page_no=page_no, dedup=dedup)

    async def build_trade_list_result(
        self, kind: Literal["寄售", "求购"], *, keyword: str = "", page_no: int = 1
    ) -> HandlerResult:
        return await self._handle_trade_list(kind, keyword=(keyword or "").strip(), page_no=page_no)

    async def build_team_list_result(
        self,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = False,
        from_llm: bool = True,
    ) -> HandlerResult:
        return await self._handle_team_list(
            scope_key=scope_key,
            record_snapshot=record_snapshot,
            from_llm=from_llm,
        )

    async def build_ranking_result(self, species: str | None = None) -> HandlerResult:
        return await self._handle_ranking((species or "").strip() or None)

    async def build_activity_list_result(
        self,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = True,
        from_llm: bool = True,
    ) -> HandlerResult:
        return await self._handle_activity_list(
            scope_key=scope_key,
            record_snapshot=record_snapshot,
            from_llm=from_llm,
        )

    async def build_activity_search_result(
        self,
        query: str,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = False,
    ) -> HandlerResult:
        return await self._handle_activity_search(
            (query or "").strip(),
            scope_key=scope_key,
            record_snapshot=record_snapshot,
        )

    async def build_activity_detail_result(
        self,
        no: int,
        *,
        scope_key: str = "__default__",
        record_snapshot: bool = True,
        from_llm: bool = True,
    ) -> HandlerResult:
        return await self._handle_activity_detail(
            no,
            scope_key=scope_key,
            record_snapshot=record_snapshot,
            from_llm=from_llm,
        )

    async def build_workshop_result(self, keyword: str = "") -> HandlerResult:
        return await self._handle_workshop((keyword or "").strip())

    # ---------- Gated Miyoushe Personal Account Router ----------

    async def _route_mys_account(self, ctx: CommandContext, cmd: str) -> HandlerResult | None:
        """Only invoked when `config.enable_mys_account_commands` is explicitly True."""
        payload = _extract_mys_bind_payload(cmd)
        if payload is not None:
            res = await self.mys_account.bind_cookie(
                ctx.user_id, payload, is_group=ctx.is_group, nickname=ctx.user_name
            )
            if res.get("ok") and res.get("template_data"):
                return HandlerResult.render("card.html", res["template_data"], res["text"])
            return HandlerResult.plain(res["text"])

        if re.fullmatch(r"(?:解绑|删除)\s*(?:ck|cookie)", cmd, re.I):
            return HandlerResult.plain(self.mys_account.unbind_cookie(ctx.user_id))

        m = re.fullmatch(r"(?:米游社资料|资料|战绩|名片)(?:\s+(.+))?", cmd)
        if m:
            arg = (m.group(1) or "").strip()
            target_id = ctx.user_id
            is_other = False
            if not arg:
                ok, target_id, is_other, err_msg = self._resolve_target_user(ctx)
                if not ok:
                    return HandlerResult.plain(err_msg)
            res = await self.mys_account.query_profile(
                target_user_id=target_id, arg=arg, is_other=is_other
            )
            if res.get("ok") and res.get("template_data"):
                return HandlerResult.render("mys_profile.html", res["template_data"], res["text"])
            return HandlerResult.plain(res["text"])

        if re.fullmatch(r"(?:米游社)?签到奖励", cmd):
            res = await self.mys_account.sign_calendar(ctx.user_id)
            if res.get("ok") and res.get("template_data"):
                return HandlerResult.render("mys_sign.html", res["template_data"], res["text"])
            return HandlerResult.plain(res["text"])

        if re.fullmatch(r"(?:米游社)?签到", cmd):
            res = await self.mys_account.daily_sign(ctx.user_id)
            if res.get("ok") and res.get("template_data"):
                return HandlerResult.render("mys_sign.html", res["template_data"], res["text"])
            return HandlerResult.plain(res["text"])

        if re.fullmatch(r"(?:一键兑换(?:码)?|全部兑换|兑换全部|兑换码一键(?:使用|兑换)|一键使用兑换码)", cmd):
            res = await self.mys_account.redeem_all_codes(ctx.user_id)
            if res.get("ok") and res.get("template_data"):
                return HandlerResult.render("card.html", res["template_data"], res["text"])
            return HandlerResult.plain(res["text"])

        m = re.fullmatch(r"(?:兑换码使用|使用兑换码|兑换|cdk-u|cdk)(?:\s+(.+))?", cmd, re.I)
        if m:
            text = await self.mys_account.redeem_single_code(ctx.user_id, (m.group(1) or "").strip())
            return HandlerResult.plain(text)

        return None
