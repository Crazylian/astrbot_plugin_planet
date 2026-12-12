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
