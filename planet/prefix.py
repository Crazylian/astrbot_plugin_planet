"""Strict command prefix parser that prevents false positives in normal chat."""

from __future__ import annotations

import re
from collections.abc import Sequence

from .config import DEFAULT_PREFIXES

# Whitelisted English subcommands allowed to attach directly to ASCII prefixes like `pcode` / `phelp`.
PUBLIC_ATTACHED_ASCII_COMMANDS = frozenset({"help", "code"})
MYS_ATTACHED_ASCII_COMMANDS = frozenset({"cdk", "cdk-u"})

_ASCII_WORD_RE = re.compile(r"^[A-Za-z]+$")
_ATTACHED_TOKEN_RE = re.compile(r"^([A-Za-z][A-Za-z0-9_-]*)(?:\s+(.*))?$")
_ATTACHED_MYS_CRED_BIND_RE = re.compile(
    r"^(?:ck|cookie)\s*(?:绑定|更新)[\s:：;；=＝]*[^\s:：;；=＝]",
    re.I,
)


def strip_leading_hash_prefixes(prefixes: Sequence[str] = DEFAULT_PREFIXES) -> list[str]:
    """Derive `#`-stripped non-ASCII prefixes (e.g. `#星布谷地` -> `星布谷地`) for wake-stripped matching."""
    out: list[str] = []
    for prefix in prefixes:
        raw = (prefix or "").strip()
        if raw.startswith("#") and len(raw) > 1:
            bare = raw.lstrip("#").strip()
            if bare and not _ASCII_WORD_RE.match(bare) and bare not in out:
                out.append(bare)
    return out


def strip_command_prefix(
    text: str,
    prefixes: Sequence[str] = DEFAULT_PREFIXES,
    *,
    allow_mys_attached: bool = False,
) -> str | None:
    """Strip a matching command prefix with strict word-boundary enforcement.

    Examples that MUST NOT match (returns None):
    - "python", "please", "play", "print", "planetarium", "ppap", "p123"
    - "p", "planet" (prefix alone with no subcommand)

    Examples that MUST match:
    - "p帮助" -> "帮助"
    - "P 帮助 星谷图鉴" -> "帮助 星谷图鉴"
    - "phelp" / "p help" -> "help"
    - "pcode" / "p code" -> "code"
    - "pp商店 番茄" -> "商店 番茄"
    - "planet图鉴 草鱼" -> "图鉴 草鱼"
    - "#星布谷地 菜价" -> "菜价"
    - "#星布友邻 云果" -> "友邻 云果"
    - "#杏鲍菇菜谱 竹笋" -> "菜谱 竹笋"
    """
    raw = (text or "").strip()
    if not raw:
        return None

    sorted_prefixes = sorted(
        (p.strip() for p in prefixes if p and p.strip()),
        key=len,
        reverse=True,
    )
    raw_lower = raw.lower()
    allowed_attached = (
        PUBLIC_ATTACHED_ASCII_COMMANDS | MYS_ATTACHED_ASCII_COMMANDS
        if allow_mys_attached
        else PUBLIC_ATTACHED_ASCII_COMMANDS
    )

    for prefix in sorted_prefixes:
        p_lower = prefix.lower()
        if not raw_lower.startswith(p_lower):
            continue

        rest = raw[len(prefix) :]
        if not rest:
            return None

        if _ASCII_WORD_RE.match(prefix):
            first_ch = rest[0]
            if first_ch.isspace():
                stripped = rest.strip()
                return stripped or None
            if first_ch.isascii() and (first_ch.isalnum() or first_ch == "_"):
                if _ATTACHED_MYS_CRED_BIND_RE.match(rest):
                    return rest.strip()
                # Strictly forbid normal English words like `python`, `please`, `planetarium`, `p123`.
                # Only permit explicit attached command tokens like `pcode`, `phelp` (+ `pcdk` when mys enabled).
                m = _ATTACHED_TOKEN_RE.match(rest)
                if not m:
                    return None
                token = m.group(1).lower()
                if token in allowed_attached:
                    return rest.strip()
                return None
            # Next char is non-ASCII (e.g. Chinese `p帮助`, `pp菜价`, `planet图鉴 草鱼`) or punctuation
            stripped = rest.strip()
            return stripped or None

        # Symbol / Chinese prefix (e.g. `#星布谷地`, `#星布`, `#杏鲍菇`)
        stripped = rest.strip()
        return stripped or None

    return None
