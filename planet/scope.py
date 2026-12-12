"""Strict UMO (Unified Message Origin), multi-platform session isolation & delivery target validation.

Aligned with AstrBot v4.30.4 `EventBus._apply_session_isolation()` and per-adapter
`send_by_session()` implementations:
- `MessageSession` serializes as `<platform_id>:<MessageType.value>:<session_id>`.
- `aiocqhttp`, `slack`, `qq_official`, `qq_official_webhook`:
  - `unique_session`: `<sender_id>_<group_id>`
  - `send_by_session`: splits on `_` and delivers to the trailing segment.
  - We strictly accept direct `<group_id>` or 2-segment `<sender_id>_<group_id>` and reject
    ambiguous 3+-segment underscore sessions (e.g. `20001_888_101`).
- `discord`:
  - `send_by_session` (`discord_platform_adapter.py:81`): if `"_"` in `session_id`, delivers to
    `session_id.split("_")[1]` (the SECOND segment, NOT the tail!).
  - We strictly accept direct `<channel_id>` (no `_`) or 2-segment `<prefix>_<channel_id>`
    whose second segment equals `group_id`, rejecting `20001_888_101` (which delivers to `888`).
- `lark`:
  - `unique_session`: `<sender_id>%<group_id>` (e.g. `ou_20001%oc_101`)
  - `send_by_session` (`lark_adapter.py:567`): if `"%"` in `session_id`, delivers to
    `session_id.split("%")[1]`.
- `dingtalk`:
  - `unique_session`: sets `session_id = sender_id` while `group_id` remains `open_conversation_id`.
  - `send_by_session` (`dingtalk_adapter.py:147`): delivers directly to `session_id` verbatim.
  - Therefore event authorization permits `session_id == group_id` or isolated `session_id == sender_id`,
    while proactive delivery UMO requires canonical `<platform_id>:GroupMessage:<group_id>`.
- `misskey`:
  - Room `session_id` is `room%<room_id>`, isolated to `room%<room_id>_<sender_id>`.
  - Proactive delivery requires `room%<room_id>` (or `<room_id>`), never with trailing `_<sender_id>`.
- `matrix`:
  - `unique_session`: `<sender_id>_<group_id>`. Proactive delivery requires `<group_id>`.
- Direct-only & unknown platforms:
  - Never blindly apply `rsplit("_", 1)[-1]` to arbitrary multi-segment underscore sessions.
"""

from __future__ import annotations

from typing import NamedTuple

GROUP_MESSAGE_TYPE = "GroupMessage"
FRIEND_MESSAGE_TYPE = "FriendMessage"

_UNDERSCORE_TAIL_PLATFORMS = frozenset(
    {
        "aiocqhttp",
        "slack",
        "qq_official",
        "qq_official_webhook",
    }
)

_DIRECT_ONLY_PLATFORMS = frozenset(
    {
        "dingtalk",
        "telegram",
        "kook",
        "mattermost",
        "satori",
        "line",
        "wecom",
        "wecom_ai_bot",
        "weixin_oc",
        "weixin_official_account",
        "webchat",
    }
)


class ParsedUmo(NamedTuple):
    platform_id: str
    message_type: str
    session_id: str


def normalize_platform_name(platform_name: str | None) -> str:
    return str(platform_name or "").strip().lower()


def is_valid_platform_id(platform_id: str | None) -> bool:
    raw = str(platform_id or "")
    stripped = raw.strip()
    if not stripped or stripped != raw:
        return False
    if ":" in stripped or any(ch.isspace() for ch in stripped):
        return False
    return True


def make_subscription_key(platform_id: str, group_id: str) -> str:
    """Build composite reminder subscription key `<platform_id>:<group_id>`."""
    pid = str(platform_id or "").strip()
    gid = str(group_id or "").strip()
    if not is_valid_platform_id(pid) or not gid:
        raise ValueError("Both valid platform_id and non-empty group_id are required")
    return f"{pid}:{gid}"


def parse_subscription_key(sub_key: str | None) -> tuple[str, str] | None:
    """Parse composite subscription key `<platform_id>:<group_id>` strictly."""
    if not isinstance(sub_key, str) or ":" not in sub_key:
        return None
    pid, gid = sub_key.split(":", 1)
    if not is_valid_platform_id(pid):
        return None
    gid_clean = gid.strip()
    if not gid_clean or gid_clean != gid:
        return None
    return pid, gid_clean


def parse_umo(umo: str | None) -> ParsedUmo | None:
    """Parse `<platform_id>:<message_type>:<session_id>`, requiring 3 valid non-empty segments."""
    raw = str(umo or "").strip()
    if not raw:
        return None
    parts = raw.split(":", 2)
    if len(parts) != 3:
        return None
    if any(p != p.strip() for p in parts):
        return None
    platform_id, message_type, session_id = parts
    if not is_valid_platform_id(platform_id) or not message_type or not session_id:
        return None
    if message_type not in (GROUP_MESSAGE_TYPE, FRIEND_MESSAGE_TYPE):
        return None
    return ParsedUmo(platform_id=platform_id, message_type=message_type, session_id=session_id)


def resolve_group_delivery_target(
    session_id: str | None,
    *,
    platform_name: str | None = None,
    expected_group_id: str | None = None,
) -> str:
    """Resolve the exact group/channel target that the adapter's `send_by_session()` will deliver to.

    Returns an empty string whenever `session_id` is malformed or ambiguous for the adapter.
    """
    sid = str(session_id or "").strip()
    if not sid:
        return ""
    expected = str(expected_group_id or "").strip()
    pname = normalize_platform_name(platform_name)

    if pname in _UNDERSCORE_TAIL_PLATFORMS:
        if expected and sid == expected:
            return expected
        if "_" not in sid:
            return sid
        parts = sid.split("_")
        # Strictly permit 2 non-empty segments `<sender_id>_<group_id>` only; reject 3+ segments.
        if len(parts) == 2 and parts[0] and parts[1]:
            return parts[1]
        return ""

    if pname == "discord":
        # Discord `send_by_session` splits on `_` and takes index [1] (second segment).
        if "_" not in sid:
            return sid
        parts = sid.split("_")
        if len(parts) == 2 and parts[0] and parts[1]:
            return parts[1]
        return ""

    if pname == "lark":
        # Lark `send_by_session` splits on `%` and takes index [1] (`<open_id>%<chat_id>`).
        if "%" not in sid:
            return sid
        parts = sid.split("%")
        if len(parts) == 2 and parts[0] and parts[1]:
            return parts[1]
        return ""

    if pname == "misskey":
        # Misskey room sessions use `room%<room_id>` (or direct `<room_id>`).
        if "%" in sid:
            parts = sid.split("%")
            if len(parts) == 2 and parts[0] == "room" and parts[1]:
                if expected:
                    return expected if parts[1] == expected else ""
                return parts[1]
            return ""
        return sid

    # Direct-only known adapters (`dingtalk`, `telegram`, `kook`, `mattermost`, `satori`,
    # `line`, `wecom`, `wecom_ai_bot`, `weixin_*`, `webchat`), `matrix`, and unknown/empty
    # adapters MUST match `session_id` verbatim for proactive delivery (never guess `_` tails).
    return sid


def resolve_group_target_from_session_id(
    session_id: str | None,
    *,
    expected_group_id: str | None = None,
    platform_name: str | None = None,
) -> str:
    """Compatibility alias for `resolve_group_delivery_target`."""
    return resolve_group_delivery_target(
        session_id,
        platform_name=platform_name,
        expected_group_id=expected_group_id,
    )


def is_group_event_session_matching(
    session_id: str | None,
    group_id: str | None,
    *,
    platform_name: str | None = None,
    sender_id: str | None = None,
    session_isolated: bool | None = None,
) -> bool:
    """Validate whether an inbound group event's `session_id` legitimately belongs to `group_id`.

    Follows AstrBot `EventBus._apply_session_isolation()` rules per adapter and rejects
    ambiguous multi-segment sessions or mismatched targets.
    """
    sid = str(session_id or "").strip()
    gid = str(group_id or "").strip()
    if not sid or not gid:
        return False

    pname = normalize_platform_name(platform_name)
    sender = str(sender_id or "").strip()

    if pname in _UNDERSCORE_TAIL_PLATFORMS or pname in ("discord", "lark"):
        resolved = resolve_group_delivery_target(sid, platform_name=pname, expected_group_id=gid)
        return bool(resolved) and resolved == gid

    if pname == "dingtalk":
        if sid == gid:
            return True
        # EventBus isolates DingTalk group sessions to `event.get_sender_id()`.
        if session_isolated is not False and sender and sid == sender:
            return True
        return False

    if pname == "misskey":
        if sid == gid or sid == f"room%{gid}":
            return True
        if session_isolated is not False and sender and sid in (f"{gid}_{sender}", f"room%{gid}_{sender}"):
            return True
        return False

    if pname == "matrix":
        if sid == gid:
            return True
        if session_isolated is not False and sender and sid == f"{sender}_{gid}":
            return True
        return False

    if pname in _DIRECT_ONLY_PLATFORMS:
        return sid == gid

    # Unknown or unspecified platform: accept exact match or strictly unambiguous 2-segment
    # `<sender_id>_<group_id>` / `<sender_id>%<group_id>` matching the known sender_id.
    if sid == gid:
        return True
    if sender:
        if "_" not in sender and "_" not in gid and sid == f"{sender}_{gid}":
            return True
        if "%" not in sender and "%" not in gid and sid == f"{sender}%{gid}":
            return True
    return False


def is_group_session_matching(
    session_id: str | None,
    group_id: str | None,
    *,
    platform_name: str | None = None,
    sender_id: str | None = None,
    session_isolated: bool | None = None,
) -> bool:
    """Return True iff `session_id` legitimately matches `group_id` for event authorization."""
    return is_group_event_session_matching(
        session_id,
        group_id,
        platform_name=platform_name,
        sender_id=sender_id,
        session_isolated=session_isolated,
    )


def _resolve_expected_group_id(
    group_id: str | None,
    expected_group_id: str | None,
) -> str:
    gid_pos = str(group_id or "").strip() if group_id is not None else ""
    gid_kw = str(expected_group_id or "").strip() if expected_group_id is not None else ""
    if group_id is not None and expected_group_id is not None:
        if not gid_pos or not gid_kw or gid_pos != gid_kw:
            return ""
        return gid_kw
    return gid_kw or gid_pos


def validate_group_event_umo(
    umo: str | None,
    group_id: str | None = None,
    *,
    expected_platform_id: str | None = None,
    expected_group_id: str | None = None,
    platform_name: str | None = None,
    sender_id: str | None = None,
    session_isolated: bool | None = None,
) -> bool:
    """Validate an inbound event's GroupMessage UMO against platform ID, adapter protocol & group ID."""
    gid = _resolve_expected_group_id(group_id, expected_group_id)
    if not gid:
        return False
    parsed = parse_umo(umo)
    if parsed is None or parsed.message_type != GROUP_MESSAGE_TYPE:
        return False
    if expected_platform_id is not None:
        exp_pid = str(expected_platform_id).strip()
        if not is_valid_platform_id(exp_pid) or parsed.platform_id != exp_pid:
            return False
    return is_group_event_session_matching(
        parsed.session_id,
        gid,
        platform_name=platform_name,
        sender_id=sender_id,
        session_isolated=session_isolated,
    )


def validate_group_umo(
    umo: str | None,
    group_id: str | None = None,
    *,
    expected_platform_id: str | None = None,
    expected_group_id: str | None = None,
    platform_name: str | None = None,
) -> bool:
    """Validate a proactive-delivery GroupMessage UMO against adapter `send_by_session()` semantics."""
    gid = _resolve_expected_group_id(group_id, expected_group_id)
    if not gid:
        return False
    parsed = parse_umo(umo)
    if parsed is None or parsed.message_type != GROUP_MESSAGE_TYPE:
        return False
    if expected_platform_id is not None:
        exp_pid = str(expected_platform_id).strip()
        if not is_valid_platform_id(exp_pid) or parsed.platform_id != exp_pid:
            return False
    target = resolve_group_delivery_target(
        parsed.session_id,
        platform_name=platform_name,
        expected_group_id=gid,
    )
    return bool(target) and target == gid


def normalize_group_push_umo(
    umo: str | None,
    group_id: str | None,
    *,
    platform_name: str | None = None,
    expected_platform_id: str | None = None,
    sender_id: str | None = None,
    session_isolated: bool | None = None,
) -> str:
    """Convert an authorized inbound group event UMO into a verified proactive-delivery UMO.

    Returns empty string if the UMO cannot be unambiguously verified to deliver to `group_id`.
    """
    gid = str(group_id or "").strip()
    if not gid:
        return ""
    if not validate_group_event_umo(
        umo,
        gid,
        expected_platform_id=expected_platform_id,
        platform_name=platform_name,
        sender_id=sender_id,
        session_isolated=session_isolated,
    ):
        return ""

    umo_clean = str(umo or "").strip()
    if validate_group_umo(
        umo_clean,
        gid,
        expected_platform_id=expected_platform_id,
        platform_name=platform_name,
    ):
        return umo_clean

    parsed = parse_umo(umo_clean)
    if parsed is None:
        return ""
    pname = normalize_platform_name(platform_name)

    if pname in ("dingtalk", "matrix"):
        canonical = f"{parsed.platform_id}:{GROUP_MESSAGE_TYPE}:{gid}"
        return (
            canonical
            if validate_group_umo(
                canonical,
                gid,
                expected_platform_id=expected_platform_id,
                platform_name=pname,
            )
            else ""
        )

    if pname == "misskey":
        room_sid = f"room%{gid}" if parsed.session_id.startswith(f"room%{gid}") else gid
        canonical = f"{parsed.platform_id}:{GROUP_MESSAGE_TYPE}:{room_sid}"
        return (
            canonical
            if validate_group_umo(
                canonical,
                gid,
                expected_platform_id=expected_platform_id,
                platform_name=pname,
            )
            else ""
        )

    # For unknown adapters with isolated session_id != group_id, proactive delivery routing
    # cannot be confirmed safely; refuse to persist.
    return ""


def validate_private_umo(
    umo: str | None,
    *,
    expected_platform_id: str | None = None,
) -> bool:
    """Return True iff `umo` is a valid FriendMessage UMO with non-empty platform and session."""
    parsed = parse_umo(umo)
    if parsed is None or parsed.message_type != FRIEND_MESSAGE_TYPE:
        return False
    if expected_platform_id is not None:
        exp_pid = str(expected_platform_id).strip()
        if not is_valid_platform_id(exp_pid) or parsed.platform_id != exp_pid:
            return False
    return True
