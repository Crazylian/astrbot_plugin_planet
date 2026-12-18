"""Content safety moderation and format validators aligned with Planet-Plugin."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass
from urllib.parse import urlparse

from .config import DEFAULT_RISK_WORDS, DEFAULT_WHITELIST_WORDS

_CONTACT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("手机号", re.compile(r"(?<!\d)1[3-9]\d{9}(?!\d)")),
    ("微信号/QQ联系方式", re.compile(r"(?:wx|vx|微信|v信|加q|qq号?|企鹅)\s*[:：]?\s*[a-zA-Z0-9_-]{5,}", re.I)),
    ("外部链接", re.compile(r"https?://[^\s]+", re.I)),
]

ALLOWED_OFFICIAL_HOSTS = frozenset(
    {
        "planet.mihoyo.com",
        "act.mihoyo.com",
        "mhyurl.cn",
        "www.miyoushe.com",
        "miyoushe.com",
    }
)

_SHARE_CODE_RE = re.compile(r"^[A-Z0-9-]{6,16}$")
_STAR_CODE_RE = re.compile(r"^[A-Z0-9]{4,24}$")

MYS_COOKIE_SIGNATURE_RE = re.compile(
    r"""(?i)(?:cookie_token(?:_v2)?|ltoken(?:_v2)?|stoken(?:_v2)?|"""
    r"""account_id(?:_v2)?|account_mid(?:_v2)?|ltuid(?:_v2)?|ltmid(?:_v2)?|"""
    r"""stuid|stmid|mi18nLang)(?:\\?["'`])*\s*[=＝:：]""",
)
_GENERIC_CREDENTIAL_SIGNATURE_RE = re.compile(
    r"""(?i)(?:"""
    r"""(?<![A-Za-z0-9_])authorization(?:\\?["'`])*\s*[=＝:：]\s*(?:\\?["'`])*"""
    r"""(?:"""
    r"""[A-Za-z][A-Za-z0-9._-]{0,31}[ \t]+(?:\\?["'`])*[A-Za-z0-9._~+/=:%-]{2,}"""
    r"""|(?-i:(?=[A-Za-z0-9._~+/=%-]*(?:[0-9._~+/=%-]|[A-Za-z][A-Z])))[A-Za-z0-9._~+/=%-]{6,}"""
    r"""|[A-Za-z0-9._~+/=%-]{16,}"""
    r""")"""
    r"""|(?<![A-Za-z0-9_])bearer(?:[ \t]+|\s*[=＝:：]\s*)(?:\\?["'`])*"""
    r"""(?:"""
    r"""[A-Za-z0-9._~+/=-]{16,}"""
    r"""|(?-i:(?=[A-Za-z0-9._~+/=-]*(?:[0-9._~+/=-]|[A-Za-z][A-Z])))[A-Za-z0-9._~+/=-]{8,}"""
    r""")"""
    r"""|(?<![A-Za-z0-9_])cookie(?:\\?["'`])*\s*"""
    r"""(?:"""
    r"""[=＝:：]\s*(?:\\?["'`])*[A-Za-z0-9_.-]+(?:\\?["'`])*\s*[=＝]\s*(?:\\?["'`])*[^\s"'`;,\r\n]+"""
    r"""|[=＝]\s*(?:\\?["'`])*[A-Za-z0-9._~+/%-]{6,}"""
    r"""|[:：]\s*(?:\\?["'`])*(?:(?-i:(?=[A-Za-z0-9._~+/%-]*(?:[0-9_~+/%.-]|[A-Za-z][A-Z])))[A-Za-z0-9._~+/%-]{6,}|[A-Za-z0-9._~+/%-]{16,})"""
    r""")"""
    r""")""",
)


def contains_mys_cookie_signature(text: str) -> bool:
    """Return True if text contains Miyoushe Cookie key-value signatures."""
    s = str(text or "")
    return bool(s and MYS_COOKIE_SIGNATURE_RE.search(s))


def contains_sensitive_credential(text: str) -> bool:
    """Return True if text appears to contain Miyoushe Cookie or auth credential pairs."""
    s = str(text or "")
    if not s:
        return False
    return bool(MYS_COOKIE_SIGNATURE_RE.search(s) or _GENERIC_CREDENTIAL_SIGNATURE_RE.search(s))


def build_credential_check_views(
    *texts: str,
    segment_groups: Sequence[Sequence[str]] = (),
) -> list[str]:
    """Build deduplicated multi-view text candidates for credential detection.

    For every structured text-segment sequence, emits three complementary views:
    1. Each individual text segment standalone (preserves segment isolation);
    2. Whitespace- and newline-joined segments (preserves inter-segment word boundaries);
    3. Empty-string concatenation (preserves detection of credentials split across segments).
    """
    views: list[str] = []
    seen: set[str] = set()

    def _add(value: str) -> None:
        if not value:
            return
        if value not in seen:
            seen.add(value)
            views.append(value)
        stripped = value.strip()
        if stripped and stripped not in seen:
            seen.add(stripped)
            views.append(stripped)

    for text in texts:
        _add(str(text or ""))

    for raw_group in segment_groups:
        segs = [str(seg or "") for seg in raw_group if str(seg or "")]
        if not segs:
            continue
        for seg in segs:
            _add(seg)
        if len(segs) > 1:
            _add(" ".join(s.strip() for s in segs if s.strip()))
            _add("\n".join(segs))
            _add("".join(segs))

    return views


def contains_sensitive_credential_in_views(
    *texts: str,
    segment_groups: Sequence[Sequence[str]] = (),
) -> bool:
    """Return True if any standalone, boundary-joined, or concatenated text view contains a credential."""
    return any(
        contains_sensitive_credential(view)
        for view in build_credential_check_views(*texts, segment_groups=segment_groups)
    )


@dataclass
class ModerationResult:
    allowed: bool
    review_required: bool
    reason: str = ""
    hit_word: str = ""
    whitelisted: bool = False


def moderate_text(
    text: str,
    *,
    block_contacts: bool = False,
    force_review: bool = False,
    risk_words: Sequence[str] = DEFAULT_RISK_WORDS,
    whitelist_words: Sequence[str] = DEFAULT_WHITELIST_WORDS,
) -> ModerationResult:
    content = (text or "").strip()
    if not content:
        return ModerationResult(allowed=False, review_required=False, reason="内容不能为空")

    if block_contacts:
        for label, pattern in _CONTACT_PATTERNS:
            if pattern.search(content):
                return ModerationResult(
                    allowed=False,
                    review_required=False,
                    reason=f"内容疑似包含{label}，为保护隐私已拦截",
                )

    lower = content.lower()
    for word in risk_words:
        if word and word.lower() in lower:
            return ModerationResult(
                allowed=True,
                review_required=True,
                hit_word=word,
                reason=f"命中风险词「{word}」，已转入人工审核队列",
            )

    if force_review:
        return ModerationResult(
            allowed=True,
            review_required=True,
            reason="该栏目启用全量内容审核，已进入待审队列",
        )

    whitelisted = any(w and w.lower() in lower for w in whitelist_words)
    return ModerationResult(allowed=True, review_required=False, whitelisted=whitelisted)


def is_official_planet_url(raw_url: str) -> bool:
    try:
        parsed = urlparse(raw_url)
        return parsed.scheme == "https" and (parsed.hostname or "").lower() in ALLOWED_OFFICIAL_HOSTS
    except Exception:
        return False


def validate_share_code(code: str) -> tuple[bool, str, str]:
    normalized = (code or "").strip().upper()
    if not _SHARE_CODE_RE.match(normalized):
        return (
            False,
            normalized,
            "邀请码格式无效：需为 6~16 位字母/数字/连字符（例：D96CUB8N）",
        )
    return True, normalized, ""


def validate_star_code(code: str) -> tuple[bool, str, str]:
    normalized = (code or "").strip().upper()
    if not _STAR_CODE_RE.match(normalized):
        return (
            False,
            normalized,
            "星空码格式无效：仅支持大写字母和数字（例：AB12CD34）",
        )
    return True, normalized, ""
