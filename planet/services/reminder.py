"""Scheduled group reminders (veg price 11:00/19:00, activity/deadline 10m, Miyoushe news 30m).

Features:
- All groups default to OFF until explicitly enabled per `(platform_id, group_id)` pair.
- Subscriptions, dedup keys, and `news_since` baselines are strictly scoped to
  `<platform_id>:<group_id>` with independent persisted `platform_id`, `platform_name`,
  `group_id`, and `umo` fields so multi-instance bots with identical group IDs never
  cross-deliver or overwrite each other.
- Enforces `config.enabled_groups` whitelist and adapter-protocol UMO validation on both
  save and push; legacy entries lacking independent `platform_id` binding are skipped
  safely with a warning instead of blindly trusting disk UMOs.
- Distinguishes missing state file vs read/parse errors so transient I/O or corrupt files
  never clobber existing subscriptions.
- Decouples unpersisted in-memory pending dedup buffers from fixed-size eviction: both
  in-memory pending entries and persisted dedup maps use time-window expiration (7 days
  for veg/activity reminders, 30 days for news pushes) rather than fixed-count truncation,
  preventing duplicate pushes within the same process even across >1,000 active groups
  (cross-process crash recovery remains bounded by the non-transactional boundary between
  external IM delivery and local JSON persistence).
- Enforces strict small clock-skew tolerance (`MAX_CLOCK_SKEW_SEC = 5m`) for news push
  eligibility and baseline self-healing so future-dated anomalies never block normal posts.
- Isolates per-group push failures so one group error never interrupts others.
- Cleanly cancels background asyncio tasks on plugin unload (`stop()`).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import re
import threading
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta, timezone
from typing import Any, TypeVar

from ..config import PluginConfig
from ..scope import (
    is_valid_platform_id,
    make_subscription_key,
    normalize_platform_name,
    parse_subscription_key,
    parse_umo,
    resolve_group_delivery_target,
    validate_group_umo,
)
from ..sources.adapters.miyoushe import MAX_CLOCK_SKEW_SEC, is_valid_timestamp_window
from ..sources.adapters.xbgd import BJ_TZ
from ..storage import JsonStore, JsonStoreReadError, redact_secrets
from .community import ACTIVITY_DISCLAIMER, CommunityService, extract_ticket_prices

_T = TypeVar("_T")
_MISSING = object()

logger = logging.getLogger("astrbot_plugin_planet")

REMINDER_STATE_FILE = "reminder_state.json"

# Time-window retention for persisted and unpersisted dedup keys (never fixed-count eviction).
SENT_KEY_RETENTION_SEC = 7 * 86400
PUSHED_NEWS_RETENTION_SEC = 30 * 86400

REMINDER_TYPES: dict[str, str] = {
    "activity": "活动提醒",
    "veg": "菜价刷新提醒",
    "deadline": "活动截止提醒",
}

SendGroupMessageFn = Callable[[str, str, str | None], Awaitable[bool]]

_DT_YMD_RE = re.compile(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T](\d{1,2}):(\d{2})")
_DT_MD_CN_RE = re.compile(r"(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{2})")


def _ref_unix_ts(now: datetime | None = None) -> float:
    current = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
    return current.timestamp()


def _normalize_dedup_map(raw_val: Any, field_name: str, default_ts: float) -> dict[str, float]:
    """Normalize persisted dedup structure (`dict[str, float]` or legacy `list[str]`) to timestamp map."""
    if raw_val is None:
        return {}
    if isinstance(raw_val, dict):
        out: dict[str, float] = {}
        for k, v in raw_val.items():
            if not isinstance(k, str) or not k:
                continue
            try:
                ts = float(v)
            except (TypeError, ValueError):
                ts = default_ts
            out[k] = ts
        return out
    if isinstance(raw_val, list):
        return {k: default_ts for k in raw_val if isinstance(k, str) and k}
    raise JsonStoreReadError(
        f"Reminder state {REMINDER_STATE_FILE} '{field_name}' must be a JSON object or list"
    )


def _prune_dedup_map(entries: dict[str, float], *, ref_ts: float, retention_sec: float) -> dict[str, float]:
    """Retain every dedup entry within `retention_sec` of `ref_ts` without fixed-count eviction."""
    return {k: ts for k, ts in entries.items() if (ref_ts - ts) <= retention_sec}


def parse_activity_time(raw: str, *, now: datetime | None = None) -> datetime | None:
    if not raw:
        return None
    s = str(raw).strip()
    m = _DT_YMD_RE.search(s)
    if m:
        try:
            return datetime(
                int(m.group(1)),
                int(m.group(2)),
                int(m.group(3)),
                int(m.group(4)),
                int(m.group(5)),
                tzinfo=BJ_TZ,
            )
        except ValueError:
            return None
    m2 = _DT_MD_CN_RE.search(s)
    if m2:
        current = (now or datetime.now(BJ_TZ)).astimezone(BJ_TZ)
        year = current.year
        try:
            dt = datetime(year, int(m2.group(1)), int(m2.group(2)), int(m2.group(3)), int(m2.group(4)), tzinfo=BJ_TZ)
        except ValueError:
            return None
        if dt < current - timedelta(days=1):
            try:
                dt = datetime(
                    year + 1, int(m2.group(1)), int(m2.group(2)), int(m2.group(3)), int(m2.group(4)), tzinfo=BJ_TZ
                )
            except ValueError:
                return None
        return dt
    return None


def _near_now(target: datetime, now: datetime, offset_sec: int, window_sec: int = 11 * 60) -> bool:
    expected = target - timedelta(seconds=offset_sec)
    return abs((now - expected).total_seconds()) <= window_sec


def _parse_iso_ts(
    iso: str,
    *,
    now: datetime | None = None,
    max_future_skew_sec: float = MAX_CLOCK_SKEW_SEC,
) -> float | None:
    """Parse an ISO-8601 timestamp into a validated Unix epoch float in [2020-01-01, now + max_future_skew_sec]."""
    raw = str(iso or "").strip()
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = dt.timestamp()
    if not is_valid_timestamp_window(ts, now=now, max_future_skew_sec=max_future_skew_sec):
        return None
    return ts


class ReminderService:
    """Manages per-(platform_id, group_id) reminder toggles, time-windowed dedup, and background tasks."""

    def __init__(
        self,
        config: PluginConfig,
        store: JsonStore,
        community: CommunityService,
        sender: SendGroupMessageFn | None = None,
    ) -> None:
        self.config = config
        self.store = store
        self.community = community
        self.sender = sender
        self._tasks: list[asyncio.Task[Any]] = []
        self._running = False
        self._state_lock = asyncio.Lock()
        self._io_lock = threading.RLock()
        self._inflight_keys: set[str] = set()
        # In-memory fallback dedup state for delivered pushes whose disk commit failed.
        # Maps dedup key -> first-recorded Unix timestamp; NEVER evicted by fixed count!
        # Protected by self._io_lock (and self._state_lock for async callers).
        self._pending_sent_keys: dict[str, float] = {}
        self._pending_pushed_news_ids: dict[str, float] = {}
        self._pending_news_since: dict[str, tuple[float, str]] = {}

    def _load_state_strict(self, *, now: datetime | None = None) -> dict[str, Any]:
        """Load reminder state strictly; return empty defaults ONLY when file does not exist."""
        raw = self.store.read_json_strict(REMINDER_STATE_FILE, _MISSING)
        if raw is _MISSING:
            return {"groups": {}, "sent_keys": {}, "pushed_news_ids": {}}
        if not isinstance(raw, dict):
            raise JsonStoreReadError(f"Reminder state {REMINDER_STATE_FILE} root must be a JSON object")
        groups = raw.get("groups")
        if groups is not None and not isinstance(groups, dict):
            raise JsonStoreReadError(f"Reminder state {REMINDER_STATE_FILE} 'groups' must be an object")
        default_ts = _ref_unix_ts(now)
        sent_keys = _normalize_dedup_map(raw.get("sent_keys"), "sent_keys", default_ts)
        pushed_news_ids = _normalize_dedup_map(raw.get("pushed_news_ids"), "pushed_news_ids", default_ts)
        return {
            "groups": dict(groups) if isinstance(groups, dict) else {},
            "sent_keys": sent_keys,
            "pushed_news_ids": pushed_news_ids,
        }

    def _save_state(self, state: dict[str, Any], *, now: datetime | None = None) -> bool:
        ref_ts = _ref_unix_ts(now)
        # Prune ONLY entries past their business validity time window (never fixed-count cap).
        state["sent_keys"] = _prune_dedup_map(
            dict(state.get("sent_keys") or {}),
            ref_ts=ref_ts,
            retention_sec=SENT_KEY_RETENTION_SEC,
        )
        state["pushed_news_ids"] = _prune_dedup_map(
            dict(state.get("pushed_news_ids") or {}),
            ref_ts=ref_ts,
            retention_sec=PUSHED_NEWS_RETENTION_SEC,
        )
        try:
            res = self.store.write_json(REMINDER_STATE_FILE, state)
        except Exception as exc:
            logger.error("Failed to persist reminder state %s: %s", REMINDER_STATE_FILE, redact_secrets(str(exc)))
            return False
        if res is False:
            logger.error("Reminder state persistence returned False for %s", REMINDER_STATE_FILE)
            return False
        return True

    def _has_pending(self) -> bool:
        with self._io_lock:
            return bool(
                self._pending_sent_keys
                or self._pending_pushed_news_ids
                or self._pending_news_since
            )

    def _prune_expired_pending_sync(self, *, ref_ts: float) -> None:
        """Expire unpersisted pending entries ONLY after business retention window (never by count)."""
        if self._pending_sent_keys:
            self._pending_sent_keys = _prune_dedup_map(
                self._pending_sent_keys,
                ref_ts=ref_ts,
                retention_sec=SENT_KEY_RETENTION_SEC,
            )
        if self._pending_pushed_news_ids:
            self._pending_pushed_news_ids = _prune_dedup_map(
                self._pending_pushed_news_ids,
                ref_ts=ref_ts,
                retention_sec=PUSHED_NEWS_RETENTION_SEC,
            )

    def _apply_pending_to_state(
        self,
        state: dict[str, Any],
        *,
        now: datetime | None = None,
    ) -> tuple[dict[str, float], dict[str, float], dict[str, tuple[float, str]]]:
        """Merge unpersisted in-memory dedup records into `state` (caller holds `_io_lock`)."""
        sent_snap = dict(self._pending_sent_keys)
        news_id_snap = dict(self._pending_pushed_news_ids)
        since_snap = dict(self._pending_news_since)

        sent_map: dict[str, float] = state["sent_keys"]
        for key, ts in sent_snap.items():
            prev_ts = sent_map.get(key)
            if prev_ts is None or ts < prev_ts:
                sent_map[key] = ts

        pushed_map: dict[str, float] = state["pushed_news_ids"]
        for pid, ts in news_id_snap.items():
            prev_ts = pushed_map.get(pid)
            if prev_ts is None or ts < prev_ts:
                pushed_map[pid] = ts

        groups = state.get("groups") or {}
        for sub_key, (p_ts, p_iso) in since_snap.items():
            grp = groups.get(sub_key)
            if isinstance(grp, dict) and grp.get("news"):
                ref_now = now or datetime.fromtimestamp(p_ts, tz=timezone.utc)
                cur_ts = _parse_iso_ts(
                    str(grp.get("news_since") or ""),
                    now=ref_now,
                    max_future_skew_sec=MAX_CLOCK_SKEW_SEC,
                )
                if cur_ts is None or p_ts > cur_ts:
                    grp["news_since"] = p_iso

        return sent_snap, news_id_snap, since_snap

    def _clear_flushed_pending(
        self,
        sent_snap: dict[str, float],
        news_id_snap: dict[str, float],
        since_snap: dict[str, tuple[float, str]],
    ) -> None:
        """Clear pending entries confirmed written to disk (caller holds `_io_lock`)."""
        for key, snap_ts in sent_snap.items():
            if self._pending_sent_keys.get(key) == snap_ts:
                self._pending_sent_keys.pop(key, None)
        for pid, snap_ts in news_id_snap.items():
            if self._pending_pushed_news_ids.get(pid) == snap_ts:
                self._pending_pushed_news_ids.pop(pid, None)
        for sub_key, snap_val in since_snap.items():
            if self._pending_news_since.get(sub_key) == snap_val:
                self._pending_news_since.pop(sub_key, None)

    def _flush_pending_sync(self, *, now: datetime | None = None) -> bool:
        with self._io_lock:
            if not (
                self._pending_sent_keys
                or self._pending_pushed_news_ids
                or self._pending_news_since
            ):
                return True
            try:
                state = self._load_state_strict(now=now)
            except Exception as exc:
                logger.error(
                    "Failed to read reminder state %s during pending flush (refusing overwrite): %s",
                    REMINDER_STATE_FILE,
                    redact_secrets(str(exc)),
                )
                self._prune_expired_pending_sync(ref_ts=_ref_unix_ts(now))
                return False
            sent_snap, news_id_snap, since_snap = self._apply_pending_to_state(state, now=now)
            saved = self._save_state(state, now=now)
            if saved:
                self._clear_flushed_pending(sent_snap, news_id_snap, since_snap)
            else:
                self._prune_expired_pending_sync(ref_ts=_ref_unix_ts(now))
            return saved

    async def _flush_pending(self, *, now: datetime | None = None) -> bool:
        async with self._state_lock:
            return self._flush_pending_sync(now=now)

    def _read_state_sync(self, *, now: datetime | None = None) -> dict[str, Any] | None:
        with self._io_lock:
            try:
                return self._load_state_strict(now=now)
            except Exception as exc:
                logger.error("Failed to read reminder state %s: %s", REMINDER_STATE_FILE, redact_secrets(str(exc)))
                return None

    def _mutate_state_sync(
        self,
        mutator: Callable[[dict[str, Any]], _T],
        *,
        now: datetime | None = None,
    ) -> tuple[_T | None, bool, bool]:
        """Atomically read-strict, merge pending, mutate, and persist state.

        Returns `(result, saved, read_ok)`. On read error, `write_json` is NEVER called so
        existing group subscriptions on disk are never overwritten with empty state.
        """
        with self._io_lock:
            try:
                state = self._load_state_strict(now=now)
            except Exception as exc:
                logger.error(
                    "Failed to read reminder state %s (refusing overwrite): %s",
                    REMINDER_STATE_FILE,
                    redact_secrets(str(exc)),
                )
                return None, False, False
            sent_snap, news_id_snap, since_snap = self._apply_pending_to_state(state, now=now)
            result = mutator(state)
            saved = self._save_state(state, now=now)
            if saved:
                self._clear_flushed_pending(sent_snap, news_id_snap, since_snap)
            return result, saved, True

    async def _read_state(self, *, now: datetime | None = None) -> dict[str, Any] | None:
        async with self._state_lock:
            return self._read_state_sync(now=now)

    def _ensure_group(
        self,
        state: dict[str, Any],
        *,
        platform_id: str,
        group_id: str,
        umo: str,
        platform_name: str = "",
    ) -> dict[str, Any]:
        pid = str(platform_id).strip()
        gid = str(group_id).strip()
        pname = normalize_platform_name(platform_name)
        sub_key = make_subscription_key(pid, gid)
        grp = state["groups"].setdefault(
            sub_key,
            {
                "platform_id": pid,
                "platform_name": pname,
                "group_id": gid,
                "umo": umo,
                "activity": False,
                "veg": False,
                "deadline": False,
                "news": False,
                "news_since": "",
            },
        )
        grp["platform_id"] = pid
        grp["group_id"] = gid
        if pname:
            grp["platform_name"] = pname
        elif "platform_name" not in grp:
            grp["platform_name"] = ""
        if umo:
            grp["umo"] = umo
        return grp

    def _validated_group_entry(self, sub_key: str, grp: Any) -> tuple[str, str, str] | None:
        """Cross-verify subscription key, independent `platform_id`/`group_id`, whitelist, and UMO.

        Returns `(platform_id, group_id, umo)` or None. Legacy entries lacking composite key or
        independent `platform_id` are never trusted blindly and are skipped with a warning.
        """
        if not isinstance(grp, dict):
            return None

        parsed_key = parse_subscription_key(sub_key)
        if parsed_key is None:
            logger.warning(
                "Skipping legacy reminder subscription %r without composite <platform_id>:<group_id> key; "
                "please re-enable reminders in that group.",
                sub_key,
            )
            return None
        key_pid, key_gid = parsed_key

        entry_pid = str(grp.get("platform_id") or "").strip()
        if not is_valid_platform_id(entry_pid):
            logger.warning(
                "Skipping reminder subscription %r missing independent platform_id field; "
                "please re-enable reminders in that group.",
                sub_key,
            )
            return None

        entry_gid = str(grp.get("group_id") or "").strip()
        if not entry_gid or entry_gid != key_gid:
            logger.warning(
                "Skipping reminder subscription %r due to missing/mismatched group_id (%r vs %r).",
                sub_key,
                entry_gid,
                key_gid,
            )
            return None

        if not self.config.is_group_allowed(key_gid):
            return None

        umo = str(grp.get("umo") or "").strip()
        parsed_umo = parse_umo(umo)
        if parsed_umo is None:
            logger.warning(
                "Skipping reminder push for %r due to invalid persisted UMO: %r",
                sub_key,
                umo,
            )
            return None

        if not (key_pid == entry_pid == parsed_umo.platform_id):
            logger.warning(
                "Skipping reminder push for %r due to platform_id mismatch (key=%r, entry=%r, umo=%r).",
                sub_key,
                key_pid,
                entry_pid,
                parsed_umo.platform_id,
            )
            return None

        entry_pname = normalize_platform_name(grp.get("platform_name"))
        if not validate_group_umo(
            umo,
            key_gid,
            expected_platform_id=entry_pid,
            expected_group_id=key_gid,
            platform_name=entry_pname,
        ):
            logger.warning(
                "Skipping reminder push for %r due to adapter-mismatched UMO %r (platform_name=%r).",
                sub_key,
                umo,
                entry_pname,
            )
            return None

        target_gid = resolve_group_delivery_target(
            parsed_umo.session_id,
            platform_name=entry_pname,
            expected_group_id=key_gid,
        )
        if not target_gid or target_gid != key_gid or not self.config.is_group_allowed(target_gid):
            logger.warning(
                "Skipping reminder push for %r due to delivery target mismatch (%r vs %r).",
                sub_key,
                target_gid,
                key_gid,
            )
            return None

        return entry_pid, key_gid, umo

    def get_group_status_text(self, group_id: str, *, platform_id: str = "") -> str:
        state = self._read_state_sync()
        if state is None:
            return "读取本群提醒设置失败，请稍后重试。"
        gid = str(group_id or "").strip()
        pid = str(platform_id or "").strip()
        grp: dict[str, Any] = {}
        if gid and is_valid_platform_id(pid):
            raw_grp = (state.get("groups") or {}).get(make_subscription_key(pid, gid))
            if isinstance(raw_grp, dict):
                grp = raw_grp
        lines = [
            f"{label}：默认关闭（本群{'已开启' if grp.get(key) else '未开启'}）"
            for key, label in REMINDER_TYPES.items()
        ]
        lines.append(f"米游社资讯订阅：默认关闭（本群{'已开启' if grp.get('news') else '未开启'}）")
        return (
            "【全局提醒设置】\n"
            + "\n".join(lines)
            + "\n\n开关：p提醒 开/关 活动|菜价|截止（菜价 11:00/19:00；活动与截止每 10 分钟检查）\n"
            + "资讯推送开关：p资讯订阅（每 30 分钟检查，仅群管理员/主人可操作）"
        )

    def set_group_reminder(
        self,
        group_id: str,
        umo: str,
        reminder_type: str,
        enabled: bool,
        *,
        platform_id: str = "",
        platform_name: str = "",
    ) -> str:
        if reminder_type not in REMINDER_TYPES:
            return "未知提醒类型，仅支持：活动 / 菜价 / 截止"
        gid = str(group_id or "").strip()
        if not self.config.is_group_allowed(gid):
            return "当前群未在允许白名单中，无法保存提醒设置。"
        pid = str(platform_id or "").strip()
        if not is_valid_platform_id(pid):
            return "当前群会话平台实例标识异常，无法保存提醒设置。"
        pname = normalize_platform_name(platform_name)
        umo_clean = str(umo or "").strip()
        if not validate_group_umo(
            umo_clean,
            gid,
            expected_platform_id=pid,
            expected_group_id=gid,
            platform_name=pname,
        ):
            return "当前群会话标识（UMO）异常，无法保存提醒设置。"

        def _apply(state: dict[str, Any]) -> None:
            grp = self._ensure_group(
                state,
                platform_id=pid,
                group_id=gid,
                umo=umo_clean,
                platform_name=pname,
            )
            grp[reminder_type] = bool(enabled)

        _, saved, read_ok = self._mutate_state_sync(_apply)
        if not read_ok:
            return f"读取本群「{REMINDER_TYPES[reminder_type]}」设置失败，未覆盖原有配置，请稍后重试。"
        if not saved:
            return f"保存本群「{REMINDER_TYPES[reminder_type]}」设置失败，请稍后重试。"
        return f"已{'开启' if enabled else '关闭'}本群「{REMINDER_TYPES[reminder_type]}」。"

    def toggle_news_subscription(
        self,
        group_id: str,
        umo: str,
        *,
        platform_id: str = "",
        platform_name: str = "",
        now: datetime | None = None,
    ) -> tuple[bool, str]:
        gid = str(group_id or "").strip()
        if not self.config.is_group_allowed(gid):
            return False, "当前群未在允许白名单中，无法保存资讯订阅设置。"
        pid = str(platform_id or "").strip()
        if not is_valid_platform_id(pid):
            return False, "当前群会话平台实例标识异常，无法保存资讯订阅设置。"
        pname = normalize_platform_name(platform_name)
        umo_clean = str(umo or "").strip()
        if not validate_group_umo(
            umo_clean,
            gid,
            expected_platform_id=pid,
            expected_group_id=gid,
            platform_name=pname,
        ):
            return False, "当前群会话标识（UMO）异常，无法保存资讯订阅设置。"

        sub_key = make_subscription_key(pid, gid)

        def _apply(state: dict[str, Any]) -> tuple[bool, bool]:
            grp = self._ensure_group(
                state,
                platform_id=pid,
                group_id=gid,
                umo=umo_clean,
                platform_name=pname,
            )
            prev = bool(grp.get("news"))
            if prev:
                grp["news"] = False
                grp["news_since"] = ""
                return prev, False
            grp["news"] = True
            grp["news_since"] = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
            return prev, True

        res, saved, read_ok = self._mutate_state_sync(_apply, now=now)
        if not read_ok or res is None:
            return False, "读取本群资讯订阅状态失败，未覆盖原有配置，请稍后重试。"
        prev, new_val = res
        if not saved:
            return prev, "保存本群资讯订阅设置失败，请稍后重试。"
        if not new_val:
            with self._io_lock:
                self._pending_news_since.pop(sub_key, None)
            return False, "已关闭本群星布谷地资讯定时推送。"
        return True, "已开启本群星布谷地资讯定时推送（只推开启后的新资讯）。"

    def _eligible_groups(
        self,
        state: dict[str, Any],
        flag: str,
    ) -> list[tuple[str, str, str, dict[str, Any]]]:
        out: list[tuple[str, str, str, dict[str, Any]]] = []
        for sub_key, grp in (state.get("groups") or {}).items():
            if not isinstance(grp, dict) or not grp.get(flag):
                continue
            verified = self._validated_group_entry(str(sub_key), grp)
            if verified is None:
                continue
            pid, gid, _ = verified
            out.append((str(sub_key), pid, gid, grp))
        return out

    async def _reserve_sent_key(
        self,
        sub_key: str,
        flag: str,
        dedup_key: str,
        *,
        now: datetime | None = None,
    ) -> str | None:
        """Re-check latest subscription, platform binding, UMO validity & dedup state under lock."""
        async with self._state_lock:
            with self._io_lock:
                try:
                    state = self._load_state_strict(now=now)
                except Exception as exc:
                    logger.error(
                        "Failed to read reminder state %s before send: %s",
                        REMINDER_STATE_FILE,
                        redact_secrets(str(exc)),
                    )
                    return None
                if dedup_key in self._inflight_keys or dedup_key in self._pending_sent_keys:
                    return None
                if dedup_key in (state.get("sent_keys") or {}):
                    return None
                grp = (state.get("groups") or {}).get(sub_key)
                if not isinstance(grp, dict) or not grp.get(flag):
                    return None
                verified = self._validated_group_entry(sub_key, grp)
                if verified is None:
                    return None
                _, _, umo = verified
                self._inflight_keys.add(dedup_key)
                return umo

    async def _release_inflight_key(self, key: str) -> None:
        async with self._state_lock:
            self._inflight_keys.discard(key)

    async def _commit_sent_key(
        self,
        dedup_key: str,
        *,
        now: datetime | None = None,
        attempt_flush: bool = True,
    ) -> bool:
        ref_ts = _ref_unix_ts(now)
        async with self._state_lock:
            with self._io_lock:
                self._pending_sent_keys.setdefault(dedup_key, ref_ts)
            if not attempt_flush:
                return False
            return self._flush_pending_sync(now=now)

    async def _commit_news_push(
        self,
        sub_key: str,
        news_id: str,
        next_since_ts: float,
        next_since_iso: str,
        *,
        now: datetime,
        attempt_flush: bool = True,
    ) -> bool:
        dedup = f"{sub_key}:{news_id}"
        ref_ts = _ref_unix_ts(now)
        async with self._state_lock:
            with self._io_lock:
                self._pending_pushed_news_ids.setdefault(dedup, ref_ts)
                prev = self._pending_news_since.get(sub_key)
                if prev is None or next_since_ts > prev[0]:
                    self._pending_news_since[sub_key] = (next_since_ts, next_since_iso)
            if not attempt_flush:
                return False
            return self._flush_pending_sync(now=now)

    async def _safe_send(self, umo: str, text: str, image_url: str | None = None) -> bool:
        if self.sender is None:
            return False
        try:
            return bool(await self.sender(umo, text, image_url))
        except Exception as exc:
            logger.warning("Reminder push failed for %s: %s", umo, redact_secrets(str(exc)))
            return False

    # ---------- Periodic checks (also directly callable in unit tests) ----------

    async def check_veg_reminder(self, *, now: datetime | None = None) -> int:
        if not self.config.veg_reminder_enabled:
            return 0
        current_bj = (now or datetime.now(BJ_TZ)).astimezone(BJ_TZ)
        if self._has_pending():
            await self._flush_pending(now=current_bj)

        if current_bj.hour not in self.config.veg_reminder_hours or current_bj.minute > 10:
            return 0

        slot_suffix = f"{current_bj.strftime('%Y-%m-%d')}:{current_bj.hour:02d}"
        async with self._state_lock:
            with self._io_lock:
                try:
                    state = self._load_state_strict(now=current_bj)
                except Exception as exc:
                    logger.error(
                        "Failed to read reminder state %s in veg check: %s",
                        REMINDER_STATE_FILE,
                        redact_secrets(str(exc)),
                    )
                    return 0
                sent_set = set(state.get("sent_keys") or {}) | set(self._pending_sent_keys)
                pending_candidates = [
                    (sub_key, f"veg:{pid}:{gid}:{slot_suffix}")
                    for sub_key, pid, gid, _ in self._eligible_groups(state, "veg")
                    if f"veg:{pid}:{gid}:{slot_suffix}" not in sent_set
                    and f"veg:{pid}:{gid}:{slot_suffix}" not in self._inflight_keys
                ]
        if not pending_candidates:
            return 0

        tickets: list[dict[str, Any]] = []
        try:
            tickets = await self.community.site_api.get_veg_tickets()
        except Exception as exc:
            logger.warning("Veg reminder fetch failed: %s", redact_secrets(str(exc)))

        by_crop: dict[str, list[tuple[float, str]]] = {}
        for t in tickets:
            code = str(t.get("starCode") or "")
            for crop, price in extract_ticket_prices(t):
                by_crop.setdefault(crop, []).append((price, code))

        crops = sorted(by_crop.keys(), key=lambda c: max(p for p, _ in by_crop[c]), reverse=True)[:6]
        if crops:
            lines = []
            for c in crops:
                mx = max(p for p, _ in by_crop[c])
                codes: list[str] = []
                for _, code in sorted(by_crop[c], key=lambda x: x[0], reverse=True):
                    if not code or code in codes:
                        continue
                    codes.append(code)
                    if len(codes) >= 10:
                        break
                suffix = f"（星空码 {'、'.join(codes)}）" if codes else ""
                lines.append(f"{c} 最高 {int(mx) if mx.is_integer() else mx}{suffix}")
        else:
            lines = ["（今日暂无菜价数据，刷新后可查看）"]

        msg = "\n".join(
            [
                "【菜价即将刷新】距离今日 12/20 点菜价刷新还有 1 小时，快去以下星球出售吧～",
                *lines,
            ]
        )

        sent_count = 0
        flush_failed = False
        for sub_key, group_key in pending_candidates:
            umo = await self._reserve_sent_key(sub_key, "veg", group_key, now=current_bj)
            if not umo:
                continue
            try:
                if await self._safe_send(umo, msg):
                    sent_count += 1
                    flushed = await self._commit_sent_key(
                        group_key,
                        now=current_bj,
                        attempt_flush=not flush_failed,
                    )
                    if not flushed:
                        flush_failed = True
            finally:
                await self._release_inflight_key(group_key)
        if flush_failed and self._has_pending():
            await self._flush_pending(now=current_bj)
        return sent_count

    async def check_activity_reminder(self, *, now: datetime | None = None) -> int:
        if not self.config.activity_reminder_enabled:
            return 0
        current_bj = (now or datetime.now(BJ_TZ)).astimezone(BJ_TZ)
        if self._has_pending():
            await self._flush_pending(now=current_bj)

        state = await self._read_state(now=current_bj)
        if state is None:
            return 0
        if not self._eligible_groups(state, "activity") and not self._eligible_groups(state, "deadline"):
            return 0

        try:
            acts = await self.community.site_api.get_activities()
        except Exception as exc:
            logger.warning("Activity reminder fetch failed: %s", redact_secrets(str(exc)))
            return 0

        total_sent = 0

        def _detail_text(header: str, a: dict[str, Any]) -> str:
            parts = [
                header,
                f"活动：{a.get('title', '')}",
                f"主办方：{a.get('organizer') or '-'}",
                f"时间：{a.get('startTime') or '-'} ~ {a.get('endTime') or '-'}",
                f"奖励：{str(a.get('reward') or '-').replace(chr(10), ' / ')}",
                f"参与方式：{a.get('link') or '见主办方公告'}",
                ACTIVITY_DISCLAIMER,
            ]
            return "\n".join(parts)

        async def _dispatch(
            flag: str,
            aid: str,
            kind: str,
            header: str,
            activity: dict[str, Any],
        ) -> None:
            nonlocal total_sent
            async with self._state_lock:
                with self._io_lock:
                    try:
                        latest_state = self._load_state_strict(now=current_bj)
                    except Exception as exc:
                        logger.error(
                            "Failed to read reminder state %s in activity check: %s",
                            REMINDER_STATE_FILE,
                            redact_secrets(str(exc)),
                        )
                        return
                    sent_set = set(latest_state.get("sent_keys") or {}) | set(self._pending_sent_keys)
                    candidates = [
                        (sub_key, f"act:{pid}:{gid}:{aid}:{kind}")
                        for sub_key, pid, gid, _ in self._eligible_groups(latest_state, flag)
                        if f"act:{pid}:{gid}:{aid}:{kind}" not in sent_set
                        and f"act:{pid}:{gid}:{aid}:{kind}" not in self._inflight_keys
                    ]
            if not candidates:
                return
            msg = _detail_text(header, activity)
            flush_failed = False
            for sub_key, group_key in candidates:
                umo = await self._reserve_sent_key(sub_key, flag, group_key, now=current_bj)
                if not umo:
                    continue
                try:
                    if await self._safe_send(umo, msg, activity.get("imageUrl")):
                        total_sent += 1
                        flushed = await self._commit_sent_key(
                            group_key,
                            now=current_bj,
                            attempt_flush=not flush_failed,
                        )
                        if not flushed:
                            flush_failed = True
                finally:
                    await self._release_inflight_key(group_key)
            if flush_failed and self._has_pending():
                await self._flush_pending(now=current_bj)

        for a in acts:
            aid = str(a.get("id") or a.get("title") or "")
            if not aid:
                continue
            start_dt = parse_activity_time(a.get("startTime") or "", now=current_bj)
            end_dt = parse_activity_time(a.get("endTime") or "", now=current_bj)

            if start_dt:
                if _near_now(start_dt, current_bj, 3600):
                    await _dispatch("activity", aid, "soon", "【活动提醒 · 1 小时后开始】", a)
                if _near_now(start_dt, current_bj, 0):
                    await _dispatch("activity", aid, "start", "【活动提醒 · 已开始】", a)

            if end_dt:
                if _near_now(end_dt, current_bj, 86400):
                    await _dispatch("deadline", aid, "deadline", "【活动截止提醒 · 明天结束】", a)

        return total_sent

    async def check_news_push(self, *, now: datetime | None = None) -> int:
        if not self.config.news_push_enabled:
            return 0
        current_utc = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
        if self._has_pending():
            await self._flush_pending(now=current_utc)

        initial_state = await self._read_state(now=current_utc)
        if initial_state is None:
            return 0
        candidate_keys = [sub_key for sub_key, _, _, _ in self._eligible_groups(initial_state, "news")]
        if not candidate_keys:
            return 0

        try:
            res = await self.community.query_public_news(kind="official", limit=20)
        except Exception as exc:
            logger.warning("News push fetch failed: %s", redact_secrets(str(exc)))
            res = None

        dated_items: list[tuple[float, Any]] = []
        for n in (res.data if res and res.data else []):
            if not n or n.is_mock:
                continue
            # Strictly exclude future-dated posts beyond small clock skew (5 min) so they
            # neither preempt normal posts nor poison `news_since`.
            ts = _parse_iso_ts(
                n.published_at,
                now=current_utc,
                max_future_skew_sec=MAX_CLOCK_SKEW_SEC,
            )
            if ts is None:
                continue
            dated_items.append((ts, n))
        dated_items.sort(key=lambda pair: pair[0], reverse=True)

        total_sent = 0
        flush_failed = False
        current_ts = current_utc.timestamp()

        for sub_key in candidate_keys:
            plan: tuple[str, float, Any, str] | None = None
            async with self._state_lock:
                with self._io_lock:
                    try:
                        state = self._load_state_strict(now=current_utc)
                    except Exception as exc:
                        logger.error(
                            "Failed to read reminder state %s in news check: %s",
                            REMINDER_STATE_FILE,
                            redact_secrets(str(exc)),
                        )
                        continue
                    grp = (state.get("groups") or {}).get(sub_key)
                    verified = (
                        self._validated_group_entry(sub_key, grp)
                        if isinstance(grp, dict) and grp.get("news")
                        else None
                    )
                    if verified is None or not isinstance(grp, dict):
                        plan = None
                    else:
                        _, _, target_umo = verified
                        raw_since = str(grp.get("news_since") or "")
                        since_ts = _parse_iso_ts(
                            raw_since,
                            now=current_utc,
                            max_future_skew_sec=MAX_CLOCK_SKEW_SEC,
                        )
                        if since_ts is None:
                            # Baseline init or self-healing for missing/corrupt/future (> now + 5m) news_since.
                            if raw_since:
                                logger.warning(
                                    "Repairing invalid/future news_since baseline for %s (was %r)",
                                    sub_key,
                                    raw_since,
                                )
                            sent_snap, news_id_snap, since_snap = self._apply_pending_to_state(state, now=current_utc)
                            grp["news_since"] = current_utc.isoformat()
                            if self._save_state(state, now=current_utc):
                                self._clear_flushed_pending(sent_snap, news_id_snap, since_snap)
                            plan = None
                        elif dated_items:
                            pending_since = self._pending_news_since.get(sub_key)
                            if pending_since is not None and is_valid_timestamp_window(
                                pending_since[0],
                                now=current_utc,
                                max_future_skew_sec=MAX_CLOCK_SKEW_SEC,
                            ):
                                since_ts = max(since_ts, pending_since[0])
                            pushed_set = set(state.get("pushed_news_ids") or {}) | set(self._pending_pushed_news_ids)
                            fresh = [
                                (ts, n)
                                for ts, n in dated_items
                                if ts > since_ts
                                and f"{sub_key}:{n.id}" not in pushed_set
                                and f"news:{sub_key}:{n.id}" not in self._inflight_keys
                            ]
                            if fresh:
                                latest_ts, latest = fresh[0]
                                inflight_key = f"news:{sub_key}:{latest.id}"
                                self._inflight_keys.add(inflight_key)
                                plan = (target_umo, latest_ts, latest, inflight_key)

            if plan is None:
                continue

            target_umo, latest_ts, latest, inflight_key = plan
            msg = "\n".join(
                [
                    f"【星布谷地资讯推送 · {latest.origin}】",
                    latest.title,
                    latest.summary,
                    f"原文链接：{latest.url}",
                ]
            )
            try:
                sent_ok = await self._safe_send(target_umo, msg, latest.cover or None)
                if sent_ok:
                    total_sent += 1
                    next_since_iso = (
                        current_utc.isoformat()
                        if latest_ts > current_ts
                        else latest.published_at
                    )
                    next_since_ts = min(latest_ts, current_ts)
                    flushed = await self._commit_news_push(
                        sub_key,
                        str(latest.id),
                        next_since_ts,
                        next_since_iso,
                        now=current_utc,
                        attempt_flush=not flush_failed,
                    )
                    if not flushed:
                        flush_failed = True
            finally:
                await self._release_inflight_key(inflight_key)

        if flush_failed and self._has_pending():
            await self._flush_pending(now=current_utc)
        return total_sent

    # ---------- Background scheduler lifecycle ----------

    def start(self) -> None:
        if self._running or not self.config.reminder_enabled:
            return
        self._running = True
        self._tasks = [
            asyncio.create_task(self._veg_loop(), name="planet-veg-reminder"),
            asyncio.create_task(self._activity_loop(), name="planet-activity-reminder"),
            asyncio.create_task(self._news_loop(), name="planet-news-push"),
        ]

    async def stop(self) -> None:
        self._running = False
        tasks = list(self._tasks)
        self._tasks.clear()
        for task in tasks:
            task.cancel()
        for task in tasks:
            with contextlib.suppress(asyncio.CancelledError):
                await task

    @property
    def active_task_count(self) -> int:
        return sum(1 for t in self._tasks if not t.done())

    async def _veg_loop(self) -> None:
        while self._running:
            try:
                await self.check_veg_reminder()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Planet veg reminder loop error: %s", redact_secrets(str(exc)))
            await asyncio.sleep(60)

    async def _activity_loop(self) -> None:
        while self._running:
            try:
                await self.check_activity_reminder()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Planet activity reminder loop error: %s", redact_secrets(str(exc)))
            await asyncio.sleep(600)

    async def _news_loop(self) -> None:
        while self._running:
            try:
                await self.check_news_push()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("Planet news push loop error: %s", redact_secrets(str(exc)))
            await asyncio.sleep(1800)
