"""Pillow-based fallback renderer for the help menu image (works without a browser).

The renderer consumes the same template context as ``help.html`` (``title``, ``subtitle``,
``enTitle``, ``helpData``, ``prefix_list``, ``version``, ``sys``) and produces a deterministic
PNG file under ``cache_dir``.  It only depends on Pillow and the Python standard library, and
never raises: any failure is logged and reported as ``None`` so callers can fall back to text.
"""

from __future__ import annotations

import base64
import hashlib
import io
import json
import logging
import math
import os
import random
import tempfile
import uuid
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any

try:
    from PIL import Image, ImageDraw, ImageFont
except Exception:  # pragma: no cover - Pillow is a declared dependency, but keep fallback safe
    Image = None  # type: ignore[assignment]
    ImageDraw = None  # type: ignore[assignment]
    ImageFont = None  # type: ignore[assignment]

logger = logging.getLogger("astrbot_plugin_planet")

DEFAULT_DISCLAIMER = (
    "非官方玩家自制插件，仅供学习使用；数据来自官方公开信息与明确标注来源的测试期内容，以游戏内实际为准。"
)
_LAYOUT_VERSION = "help-menu-pillow-v1"

IMAGE_WIDTH = 1000
HERO_MIN_HEIGHT = 300
CONTENT_TOP_GAP = 22
OUTER_PAD = 26
COL_GAP = 18
MODULE_GAP = 16
CARD_GAP = 10
FOOTER_TOP_GAP = 24
BOTTOM_PAD = 22

CONTENT_WIDTH = IMAGE_WIDTH - 2 * OUTER_PAD
COLUMN_WIDTH = (CONTENT_WIDTH - COL_GAP) // 2

# Hero / header metrics
HERO_TOP_PAD = 26
HERO_BOTTOM_PAD = 26
HERO_BRAND_GAP = 8
HERO_SUBTITLE_GAP = 6
HERO_PREFIX_GAP = 14
HERO_TITLE_LINE_H = 54
HERO_SUBTITLE_LINE_H = 21
LOGO_SIZE = 46
BRAND_GAP = 10
EYEBROW_PILL_H = 26
EYEBROW_PAD_X = 12

PREFIX_TIP_TEXT = "这些文字及符号都可以当作指令开头："
PREFIX_MAX_ROW_W = 720
PREFIX_BOX_PAD_X = 16
PREFIX_BOX_PAD_Y = 10
PREFIX_TIP_LINE_H = 18
PREFIX_TIP_GAP = 7
PREFIX_TAG_H = 26
PREFIX_TAG_PAD_X = 10
PREFIX_TAG_GAP = 7

# Module / item metrics
MODULE_HEADER_H = 46
MODULE_HEADER_PAD_X = 14
MODULE_ICON_SIZE = 28
MODULE_ICON_GAP = 10
MODULE_CARD_TOP_GAP = 10
MODULE_COUNT_H = 24
MODULE_COUNT_PAD_X = 10

CARD_PAD = 13
CARD_RADIUS = 13
ITEM_TITLE_LINE_H = 21
ITEM_TITLE_MAX_LINES = 2
BADGE_H = 20
BADGE_PAD_X = 7
BADGE_GAP = 5
BADGE_TITLE_GAP = 6
CHIP_LINE_H = 17
CHIP_PAD_X = 8
CHIP_PAD_Y = 4
CHIP_GAP = 6
CHIP_ROW_GAP = 6
CHIP_TOP_GAP = 8
CHIP_MAX_LINES = 3
DESC_LINE_H = 19
DESC_TOP_GAP = 7
DESC_MAX_LINES = 3

FOOTER_LINE_H = 18
FOOTER_DIVIDER_GAP = 12
FOOTER_VERSION_GAP = 6

# Palette aligned with base.html (deep starry teal + mint + gold accents)
COLOR_BG_TOP = (11, 25, 41)
COLOR_BG_MID = (14, 36, 54)
COLOR_BG_BOTTOM = (9, 22, 34)
COLOR_HERO_FALLBACK_TOP = (20, 52, 74)
COLOR_HERO_FALLBACK_BOTTOM = (11, 30, 45)
COLOR_HERO_SHADE = (7, 19, 30)
COLOR_TEXT_MAIN = (255, 248, 230)
COLOR_TEXT_TITLE = (255, 230, 168)
COLOR_TEXT_SUB = (207, 224, 216)
COLOR_TEXT_DESC = (201, 222, 215)
COLOR_TEXT_MUTED = (176, 198, 192)
COLOR_MINT = (143, 227, 200)
COLOR_MINT_BRIGHT = (180, 247, 223)
COLOR_GOLD = (255, 230, 168)
COLOR_ORANGE = (242, 166, 90)
COLOR_TEAL = (93, 206, 169)
COLOR_PANEL_BG = (18, 44, 60)
COLOR_PANEL_BORDER = (50, 92, 100)
COLOR_CARD_BG = (21, 40, 53)
COLOR_CARD_BORDER = (44, 82, 88)
COLOR_MODULE_BG = (19, 49, 65)
COLOR_MODULE_BORDER = (54, 98, 104)
COLOR_MODULE_ICON_BG = (10, 31, 44)
COLOR_MODULE_ICON_BORDER = (62, 110, 116)
COLOR_COUNT_BG = (22, 62, 68)
COLOR_COUNT_BORDER = (62, 118, 114)
COLOR_CHIP_BG = (12, 44, 54)
COLOR_CHIP_BORDER = (60, 110, 110)
COLOR_CHIP_TEXT = (189, 246, 226)
COLOR_BADGE_GOLD_BG = (74, 62, 34)
COLOR_BADGE_GOLD_TEXT = (255, 228, 155)
COLOR_BADGE_WARN_BG = (74, 42, 39)
COLOR_BADGE_WARN_TEXT = (255, 197, 189)
COLOR_PREFIX_BOX_BG = (10, 28, 40)
COLOR_PREFIX_BOX_BORDER = (66, 114, 116)
COLOR_PREFIX_TIP = (169, 232, 212)
COLOR_PREFIX_TAG_BG = (52, 46, 30)
COLOR_PREFIX_TAG_BORDER = (128, 108, 62)
COLOR_DIVIDER = (48, 76, 84)
COLOR_STAR = (44, 74, 94)

_MODULE_GLYPHS = {
    "account": "账",
    "mys": "米",
    "codex": "鉴",
    "trade": "市",
    "community": "社",
    "reminder": "铃",
}


def _font_candidates(bold: bool) -> list[str]:
    windir = os.environ.get("WINDIR") or os.environ.get("SystemRoot") or "C:/Windows"
    win_names = (
        ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "simsun.ttc")
        if bold
        else ("msyh.ttc", "simhei.ttf", "simsun.ttc")
    )
    candidates = [str(Path(windir) / "Fonts" / name) for name in win_names]
    if bold:
        candidates.extend(
            [
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Bold.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Bold.ttc",
                "/usr/share/fonts/noto-cjk/NotoSansCJK-Bold.ttc",
                "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Bold.otf",
                "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
                "/System/Library/Fonts/PingFang.ttc",
                "/System/Library/Fonts/STHeiti Medium.ttc",
                "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
                "/Library/Fonts/Arial Unicode.ttf",
            ]
        )
    else:
        candidates.extend(
            [
                "/usr/share/fonts/opentype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/truetype/noto/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/noto-cjk/NotoSansCJK-Regular.ttc",
                "/usr/share/fonts/opentype/noto/NotoSansCJKsc-Regular.otf",
                "/usr/share/fonts/truetype/wqy/wqy-zenhei.ttc",
                "/usr/share/fonts/truetype/wqy/wqy-microhei.ttc",
                "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
                "/System/Library/Fonts/PingFang.ttc",
                "/System/Library/Fonts/Supplemental/Arial Unicode.ttf",
                "/System/Library/Fonts/STHeiti Light.ttc",
                "/Library/Fonts/Arial Unicode.ttf",
            ]
        )
    # Always keep a regular fallback at the end so a missing bold face still yields usable text.
    if bold:
        candidates.extend(c for c in _font_candidates(False) if c not in candidates)
    return candidates


@lru_cache(maxsize=64)
def _load_font(size: int, bold: bool = False) -> Any:
    if ImageFont is None:
        return None
    size = max(6, int(size))
    for candidate in _font_candidates(bold):
        try:
            path = Path(candidate)
            if not path.is_file():
                continue
            return ImageFont.truetype(str(path), size=size)
        except Exception:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        try:
            return ImageFont.load_default()
        except Exception:
            return None
    except Exception:
        return None


@dataclass
class _Fonts:
    eyebrow: Any
    logo: Any
    hero_title: Any
    subtitle: Any
    prefix_tip: Any
    prefix_tag: Any
    module_icon: Any
    module_title: Any
    module_count: Any
    item_title: Any
    badge: Any
    chip: Any
    desc: Any
    footer: Any
    footer_brand: Any
    empty: Any


def _make_fonts() -> _Fonts:
    return _Fonts(
        eyebrow=_load_font(10, True),
        logo=_load_font(20, True),
        hero_title=_load_font(38, True),
        subtitle=_load_font(13, False),
        prefix_tip=_load_font(11, False),
        prefix_tag=_load_font(12, True),
        module_icon=_load_font(15, True),
        module_title=_load_font(16, True),
        module_count=_load_font(11, True),
        item_title=_load_font(15, True),
        badge=_load_font(10, True),
        chip=_load_font(11, True),
        desc=_load_font(12, False),
        footer=_load_font(11, False),
        footer_brand=_load_font(11, True),
        empty=_load_font(14, False),
    )


def _text_w(font: Any, text: str) -> int:
    if not text or font is None:
        return 0
    try:
        return int(math.ceil(font.getlength(text)))
    except Exception:
        try:
            return int(math.ceil(font.getbbox(text)[2]))
        except Exception:
            return len(text) * 8


def _is_wide_char(ch: str) -> bool:
    return ord(ch) >= 0x2E80 or ch in "，。！？；：、（）【】《》“”‘’…—·"


def _wrap_tokens(text: str) -> list[str]:
    tokens: list[str] = []
    buf = ""
    for ch in text:
        if ch == "\n":
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append("\n")
        elif ch == " " or _is_wide_char(ch):
            if buf:
                tokens.append(buf)
                buf = ""
            tokens.append(ch)
        else:
            buf += ch
    if buf:
        tokens.append(buf)
    return tokens


def _ellipsize(line: str, font: Any, max_width: int) -> str:
    ellipsis = "…"
    line = line.rstrip()
    while line and _text_w(font, line + ellipsis) > max_width:
        line = line[:-1].rstrip()
    return (line + ellipsis) if line else ellipsis


def _wrap_text(
    text: Any,
    font: Any,
    max_width: int,
    *,
    max_lines: int | None = None,
) -> list[str]:
    raw = str(text or "").strip()
    if not raw:
        return []
    max_width = max(24, int(max_width))
    lines: list[str] = []
    current = ""
    for token in _wrap_tokens(raw):
        if token == "\n":
            if current.strip():
                lines.append(current.rstrip())
            current = ""
            continue
        if token.isspace():
            if current and _text_w(font, current + " ") <= max_width:
                current += " "
            continue
        if _text_w(font, token) > max_width:
            if current.strip():
                lines.append(current.rstrip())
                current = ""
            for ch in token:
                if not current:
                    current = ch
                    continue
                if _text_w(font, current + ch) <= max_width:
                    current += ch
                else:
                    lines.append(current.rstrip())
                    current = ch
            continue
        candidate = current + token
        if not current or _text_w(font, candidate) <= max_width:
            current = candidate
        else:
            lines.append(current.rstrip())
            current = token
    if current.strip():
        lines.append(current.rstrip())
    if max_lines is not None and len(lines) > max_lines:
        lines = lines[:max_lines]
        lines[-1] = _ellipsize(lines[-1], font, max_width)
    return lines


@dataclass
class _ChipLayout:
    lines: list[str]
    width: int
    height: int


@dataclass
class _ItemLayout:
    title_lines: list[str]
    badges: list[tuple[str, tuple[int, int, int], tuple[int, int, int]]]
    badge_widths: list[int]
    chip_rows: list[list[_ChipLayout]]
    desc_lines: list[str]
    height: int


@dataclass
class _ModuleLayout:
    title: str
    glyph: str
    count: int
    card_width: int
    columns: int
    rows: list[list[_ItemLayout | None]]
    height: int
    accent: tuple[int, int, int]


@dataclass
class _PrefixLayout:
    rows: list[list[tuple[str, int, int]]]
    width: int
    height: int


@dataclass
class _HeroLayout:
    height: int
    brand_y: int
    title_y: int | None
    subtitle_y: int | None
    prefix_y: int | None
    title_lines: list[str]
    subtitle_lines: list[str]
    prefix: _PrefixLayout | None


@dataclass
class _FooterLayout:
    disclaimer_lines: list[str]
    height: int


@dataclass
class _MenuLayout:
    width: int
    height: int
    hero: _HeroLayout
    content_top: int
    content_height: int
    single: _ModuleLayout | None
    left: list[_ModuleLayout]
    right: list[_ModuleLayout]
    empty: bool
    footer_divider_y: int
    footer_top: int
    footer: _FooterLayout


def _layout_chips(commands: list[str], inner_w: int, fonts: _Fonts) -> list[list[_ChipLayout]]:
    chips: list[_ChipLayout] = []
    for cmd in commands:
        label = f"p{cmd}"
        lines = _wrap_text(label, fonts.chip, max(40, inner_w - 2 * CHIP_PAD_X), max_lines=CHIP_MAX_LINES)
        if not lines:
            continue
        width = max(_text_w(fonts.chip, line) for line in lines) + 2 * CHIP_PAD_X
        height = len(lines) * CHIP_LINE_H + 2 * CHIP_PAD_Y
        chips.append(_ChipLayout(lines=lines, width=min(width, inner_w), height=height))
    rows: list[list[_ChipLayout]] = []
    current: list[_ChipLayout] = []
    current_w = 0
    for chip in chips:
        needed = chip.width + (CHIP_GAP if current else 0)
        if current and current_w + needed > inner_w:
            rows.append(current)
            current = []
            current_w = 0
        if current:
            current_w += CHIP_GAP
        current.append(chip)
        current_w += chip.width
    if current:
        rows.append(current)
    return rows


def _layout_item(item: dict[str, Any], card_width: int, fonts: _Fonts) -> _ItemLayout:
    inner_w = max(80, card_width - 2 * CARD_PAD)
    badges: list[tuple[str, tuple[int, int, int], tuple[int, int, int]]] = []
    if item.get("need_bind"):
        badges.append(("需绑定", COLOR_BADGE_GOLD_TEXT, COLOR_BADGE_GOLD_BG))
    if item.get("admin_only"):
        badges.append(("管理", COLOR_BADGE_WARN_TEXT, COLOR_BADGE_WARN_BG))
    badge_widths = [_text_w(fonts.badge, label) + 2 * BADGE_PAD_X for label, _, _ in badges]
    badges_total = (
        sum(badge_widths) + BADGE_GAP * (len(badge_widths) - 1) if badge_widths else 0
    )
    title_max_w = inner_w - badges_total - (BADGE_TITLE_GAP if badge_widths else 0)
    title_max_w = max(72, title_max_w)
    title_lines = _wrap_text(
        item.get("title", ""),
        fonts.item_title,
        title_max_w,
        max_lines=ITEM_TITLE_MAX_LINES,
    )
    header_h = max(len(title_lines) * ITEM_TITLE_LINE_H, BADGE_H if badges else 0)
    chip_rows = _layout_chips(item.get("commands") or [], inner_w, fonts)
    if chip_rows:
        chips_h = sum(max(chip.height for chip in row) for row in chip_rows)
        chips_h += CHIP_ROW_GAP * (len(chip_rows) - 1)
    else:
        chips_h = 0
    desc_lines = _wrap_text(
        item.get("desc", ""),
        fonts.desc,
        inner_w,
        max_lines=DESC_MAX_LINES,
    )
    desc_h = len(desc_lines) * DESC_LINE_H
    height = CARD_PAD + header_h
    if chip_rows:
        height += CHIP_TOP_GAP + chips_h
    if desc_lines:
        height += DESC_TOP_GAP + desc_h
    height += CARD_PAD
    return _ItemLayout(
        title_lines=title_lines,
        badges=badges,
        badge_widths=badge_widths,
        chip_rows=chip_rows,
        desc_lines=desc_lines,
        height=height,
    )


def _module_glyph(module: dict[str, Any]) -> str:
    module_id = str(module.get("id") or "").strip().lower()
    if module_id in _MODULE_GLYPHS:
        return _MODULE_GLYPHS[module_id]
    for ch in str(module.get("title") or ""):
        if ch.strip() and ord(ch) < 0x1F000 and ch not in "️":
            return ch
    return "功"


def _layout_module(
    module: dict[str, Any],
    width: int,
    *,
    two_columns: bool,
    fonts: _Fonts,
    accent: tuple[int, int, int],
) -> _ModuleLayout:
    card_width = (width - CARD_GAP) // 2 if two_columns else width
    items = module.get("items") or []
    item_layouts = [_layout_item(item, card_width, fonts) for item in items]
    rows: list[list[_ItemLayout | None]] = []
    if two_columns:
        for idx in range(0, len(item_layouts), 2):
            pair = item_layouts[idx : idx + 2]
            rows.append([pair[0], pair[1] if len(pair) > 1 else None])
    else:
        rows = [[layout] for layout in item_layouts]
    content_h = sum(max((layout.height for layout in row if layout is not None), default=0) for row in rows)
    if rows:
        content_h += CARD_GAP * (len(rows) - 1)
    height = MODULE_HEADER_H + (MODULE_CARD_TOP_GAP + content_h if rows else 0)
    return _ModuleLayout(
        title=str(module.get("title") or "未命名模块"),
        glyph=_module_glyph(module),
        count=len(items),
        card_width=card_width,
        columns=2 if two_columns else 1,
        rows=rows,
        height=height,
        accent=accent,
    )


def _layout_prefixes(prefixes: list[str], fonts: _Fonts) -> _PrefixLayout | None:
    if not prefixes:
        return None
    tags: list[tuple[str, int, int]] = []
    for prefix in prefixes:
        width = _text_w(fonts.prefix_tag, prefix) + 2 * PREFIX_TAG_PAD_X
        tags.append((prefix, width, PREFIX_TAG_H))
    rows: list[list[tuple[str, int, int]]] = []
    current: list[tuple[str, int, int]] = []
    current_w = 0
    for tag in tags:
        needed = tag[1] + (PREFIX_TAG_GAP if current else 0)
        if current and current_w + needed > PREFIX_MAX_ROW_W:
            rows.append(current)
            current = []
            current_w = 0
        if current:
            current_w += PREFIX_TAG_GAP
        current.append(tag)
        current_w += tag[1]
    if current:
        rows.append(current)
    tip_w = _text_w(fonts.prefix_tip, PREFIX_TIP_TEXT)
    row_widths = [
        sum(tag[1] for tag in row) + PREFIX_TAG_GAP * (len(row) - 1) for row in rows
    ]
    content_w = max([tip_w, *row_widths]) if row_widths else tip_w
    box_width = min(IMAGE_WIDTH - 64, content_w + 2 * PREFIX_BOX_PAD_X)
    tags_h = sum(PREFIX_TAG_H for _ in rows) + PREFIX_TAG_GAP * (len(rows) - 1) if rows else 0
    box_height = 2 * PREFIX_BOX_PAD_Y + PREFIX_TIP_LINE_H
    if rows:
        box_height += PREFIX_TIP_GAP + tags_h
    return _PrefixLayout(rows=rows, width=box_width, height=box_height)


def _layout_hero(
    title: str,
    subtitle: str,
    prefix_layout: _PrefixLayout | None,
    fonts: _Fonts,
) -> _HeroLayout:
    title_lines = _wrap_text(title, fonts.hero_title, CONTENT_WIDTH - 80, max_lines=2)
    subtitle_lines = (
        _wrap_text(subtitle, fonts.subtitle, CONTENT_WIDTH - 120, max_lines=2)
        if subtitle
        else []
    )
    inner_h = LOGO_SIZE
    if title_lines:
        inner_h += HERO_BRAND_GAP + len(title_lines) * HERO_TITLE_LINE_H
    if subtitle_lines:
        inner_h += HERO_SUBTITLE_GAP + len(subtitle_lines) * HERO_SUBTITLE_LINE_H
    if prefix_layout is not None:
        inner_h += HERO_PREFIX_GAP + prefix_layout.height
    height = max(HERO_MIN_HEIGHT, HERO_TOP_PAD + inner_h + HERO_BOTTOM_PAD)
    y = HERO_TOP_PAD + max(0, (height - HERO_TOP_PAD - HERO_BOTTOM_PAD - inner_h) // 2)
    brand_y = y
    y += LOGO_SIZE
    title_y: int | None = None
    if title_lines:
        y += HERO_BRAND_GAP
        title_y = y
        y += len(title_lines) * HERO_TITLE_LINE_H
    subtitle_y: int | None = None
    if subtitle_lines:
        y += HERO_SUBTITLE_GAP
        subtitle_y = y
        y += len(subtitle_lines) * HERO_SUBTITLE_LINE_H
    prefix_y: int | None = None
    if prefix_layout is not None:
        y += HERO_PREFIX_GAP
        prefix_y = y
    return _HeroLayout(
        height=height,
        brand_y=brand_y,
        title_y=title_y,
        subtitle_y=subtitle_y,
        prefix_y=prefix_y,
        title_lines=title_lines,
        subtitle_lines=subtitle_lines,
        prefix=prefix_layout,
    )


def _layout_footer(disclaimer: str, fonts: _Fonts) -> _FooterLayout:
    lines = _wrap_text(disclaimer, fonts.footer, CONTENT_WIDTH, max_lines=2)
    height = len(lines) * FOOTER_LINE_H
    if lines:
        height += FOOTER_VERSION_GAP
    height += FOOTER_LINE_H
    return _FooterLayout(disclaimer_lines=lines, height=height)


def _extract_modules(data: dict[str, Any]) -> list[dict[str, Any]]:
    raw_modules = data.get("helpData") or data.get("help_modules") or []
    if not isinstance(raw_modules, (list, tuple)):
        return []
    modules: list[dict[str, Any]] = []
    for raw_mod in raw_modules:
        if isinstance(raw_mod, dict):
            mod_id = raw_mod.get("id") or ""
            mod_title = raw_mod.get("title") or raw_mod.get("name") or ""
            mod_icon = raw_mod.get("icon") or ""
            raw_items = raw_mod.get("items") or raw_mod.get("itemList") or []
        else:
            mod_id = getattr(raw_mod, "id", "") or ""
            mod_title = getattr(raw_mod, "title", "") or ""
            mod_icon = getattr(raw_mod, "icon", "") or ""
            raw_items = getattr(raw_mod, "items", []) or []
        items: list[dict[str, Any]] = []
        if isinstance(raw_items, (list, tuple)):
            for raw_item in raw_items:
                if isinstance(raw_item, dict):
                    item_title = raw_item.get("title") or ""
                    item_desc = raw_item.get("desc") or ""
                    raw_commands = raw_item.get("commands") or []
                    need_bind = raw_item.get("need_bind", raw_item.get("needBind", False))
                    admin_only = raw_item.get(
                        "admin_only", raw_item.get("adminOnly", False)
                    )
                else:
                    item_title = getattr(raw_item, "title", "") or ""
                    item_desc = getattr(raw_item, "desc", "") or ""
                    raw_commands = getattr(raw_item, "commands", []) or []
                    need_bind = getattr(raw_item, "need_bind", False)
                    admin_only = getattr(raw_item, "admin_only", False)
                commands = (
                    [str(c).strip() for c in raw_commands if str(c).strip()]
                    if isinstance(raw_commands, (list, tuple))
                    else []
                )
                items.append(
                    {
                        "title": str(item_title).strip(),
                        "desc": str(item_desc).strip(),
                        "commands": commands,
                        "need_bind": bool(need_bind),
                        "admin_only": bool(admin_only),
                    }
                )
        modules.append(
            {
                "id": mod_id,
                "title": mod_title,
                "icon": mod_icon,
                "items": items,
            }
        )
    return modules


def _extract_prefixes(data: dict[str, Any]) -> list[str]:
    raw = data.get("prefix_list")
    if raw is None:
        raw = data.get("prefixList")
    if isinstance(raw, str):
        parts = [p.strip() for p in raw.replace("，", ",").split(",")]
        return [p for p in parts if p]
    if isinstance(raw, (list, tuple)):
        out: list[str] = []
        for item in raw:
            value = str(item).strip()
            if value and value not in out:
                out.append(value)
        return out
    return []


def _compute_digest(data: dict[str, Any]) -> str:
    sys_info = data.get("sys") if isinstance(data.get("sys"), dict) else {}
    assets = data.get("assets") if isinstance(data.get("assets"), dict) else {}
    payload = {
        "layout": _LAYOUT_VERSION,
        "title": data.get("title"),
        "enTitle": data.get("enTitle"),
        "subtitle": data.get("subtitle"),
        "helpData": _extract_modules(data),
        "prefix_list": _extract_prefixes(data),
        "version": data.get("version"),
        "sys": {
            "disclaimer": sys_info.get("disclaimer"),
            "version": sys_info.get("version"),
            "logo": sys_info.get("logo"),
            "starlight_logo": sys_info.get("starlight_logo"),
        },
        "hero": data.get("hero_img") or data.get("hero_img_name"),
        "assets": assets,
    }
    try:
        raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, default=str)
    except Exception:
        raw = repr(payload)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _load_image(source: Any) -> Any:
    if not source or Image is None:
        return None
    try:
        if isinstance(source, Path):
            if not source.is_file():
                return None
            with Image.open(source) as im:
                im.load()
                return im.convert("RGBA")
        if isinstance(source, str):
            value = source.strip()
            if not value:
                return None
            if value.startswith("data:"):
                _, _, payload = value.partition(",")
                if not payload:
                    return None
                raw = base64.b64decode(payload, validate=False)
                with Image.open(io.BytesIO(raw)) as im:
                    im.load()
                    return im.convert("RGBA")
            path = Path(value)
            if not path.is_file():
                return None
            with Image.open(path) as im:
                im.load()
                return im.convert("RGBA")
        return None
    except Exception:
        return None


def _fallback_common_image(name: str) -> Path | None:
    if not name:
        return None
    try:
        path = Path(__file__).resolve().parents[2] / "resources" / "common" / "images" / name
        return path if path.is_file() else None
    except Exception:
        return None


def _resolve_hero_image(data: dict[str, Any]) -> Any:
    candidates: list[Any] = [data.get("hero_img"), data.get("hero_img_path")]
    assets = data.get("assets")
    if isinstance(assets, dict):
        candidates.extend([assets.get("background"), assets.get("hero"), assets.get("bg")])
    for candidate in candidates:
        image = _load_image(candidate)
        if image is not None:
            return image
    hero_name = data.get("hero_img_name")
    names: list[str] = []
    if isinstance(hero_name, str) and hero_name.strip():
        names.append(hero_name.strip())
    names.extend(["bg.jpg", "banner.png"])
    for name in names:
        image = _load_image(_fallback_common_image(name))
        if image is not None:
            return image
    return None


def _resolve_logo_image(data: dict[str, Any]) -> Any:
    sys_info = data.get("sys") if isinstance(data.get("sys"), dict) else {}
    assets = data.get("assets") if isinstance(data.get("assets"), dict) else {}
    candidates = [sys_info.get("logo"), data.get("logo"), assets.get("logo")]
    for candidate in candidates:
        image = _load_image(candidate)
        if image is not None:
            return image
    return _load_image(_fallback_common_image("logo.png"))


def _build_layout(
    data: dict[str, Any],
    modules: list[dict[str, Any]],
    fonts: _Fonts,
) -> _MenuLayout:
    title = str(data.get("title") or "星布谷地 · 功能菜单").strip()
    subtitle = str(data.get("subtitle") or "").strip()
    prefix_layout = _layout_prefixes(_extract_prefixes(data), fonts)
    hero = _layout_hero(title, subtitle, prefix_layout, fonts)

    content_top = hero.height + CONTENT_TOP_GAP
    left: list[_ModuleLayout] = []
    right: list[_ModuleLayout] = []
    single: _ModuleLayout | None = None
    empty = False
    if not modules:
        empty = True
        content_height = 72
    elif len(modules) == 1:
        single = _layout_module(
            modules[0], CONTENT_WIDTH, two_columns=True, fonts=fonts, accent=COLOR_ORANGE
        )
        content_height = single.height
    else:
        layouts = [
            _layout_module(
                mod,
                COLUMN_WIDTH,
                two_columns=False,
                fonts=fonts,
                accent=COLOR_ORANGE if idx % 2 == 0 else COLOR_TEAL,
            )
            for idx, mod in enumerate(modules)
        ]

        def _column_height(column: list[_ModuleLayout]) -> int:
            if not column:
                return 0
            return sum(item.height for item in column) + MODULE_GAP * (len(column) - 1)

        best_split = 1
        best_score: tuple[int, int] | None = None
        for split_at in range(1, len(layouts)):
            left_h = _column_height(layouts[:split_at])
            right_h = _column_height(layouts[split_at:])
            score = (max(left_h, right_h), abs(left_h - right_h))
            if best_score is None or score < best_score:
                best_score = score
                best_split = split_at
        left = layouts[:best_split]
        right = layouts[best_split:]
        content_height = max(_column_height(left), _column_height(right))

    disclaimer_raw = data.get("disclaimer")
    if not disclaimer_raw:
        sys_info = data.get("sys") if isinstance(data.get("sys"), dict) else {}
        disclaimer_raw = sys_info.get("disclaimer")
    disclaimer = str(disclaimer_raw or DEFAULT_DISCLAIMER).strip()
    footer = _layout_footer(disclaimer, fonts)
    footer_divider_y = content_top + content_height + FOOTER_TOP_GAP
    footer_top = footer_divider_y + FOOTER_DIVIDER_GAP
    total_height = footer_top + footer.height + BOTTOM_PAD
    return _MenuLayout(
        width=IMAGE_WIDTH,
        height=total_height,
        hero=hero,
        content_top=content_top,
        content_height=content_height,
        single=single,
        left=left,
        right=right,
        empty=empty,
        footer_divider_y=footer_divider_y,
        footer_top=footer_top,
        footer=footer,
    )


def _lerp_color(start: tuple[int, int, int], end: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(start[0] + (end[0] - start[0]) * t)),
        int(round(start[1] + (end[1] - start[1]) * t)),
        int(round(start[2] + (end[2] - start[2]) * t)),
    )


def _draw_background(image: Any, layout: _MenuLayout, hero_img: Any) -> None:
    draw = ImageDraw.Draw(image)
    width = layout.width
    height = layout.height
    for y in range(height):
        t = y / max(1, height - 1)
        if t <= 0.45:
            color = _lerp_color(COLOR_BG_TOP, COLOR_BG_MID, t / 0.45)
        else:
            color = _lerp_color(COLOR_BG_MID, COLOR_BG_BOTTOM, (t - 0.45) / 0.55)
        draw.line([(0, y), (width, y)], fill=color)

    rng = random.Random(20240501 + layout.height)
    star_count = max(60, width * layout.hero.height // 9000)
    for _ in range(star_count):
        sx = rng.randint(0, width - 1)
        sy = rng.randint(layout.hero.height, max(layout.hero.height, height - 1))
        radius = rng.choice((0, 0, 0, 1))
        brightness = rng.randint(0, 34)
        color = (
            COLOR_STAR[0] + brightness,
            COLOR_STAR[1] + brightness,
            COLOR_STAR[2] + brightness,
        )
        if radius <= 0:
            draw.point((sx, sy), fill=color)
        else:
            draw.ellipse((sx - 1, sy - 1, sx + 1, sy + 1), fill=color)

    hero_h = layout.hero.height
    if hero_img is not None:
        try:
            src_w, src_h = hero_img.size
            if src_w > 0 and src_h > 0:
                scale = max(width / src_w, hero_h / src_h)
                new_w = max(width, int(round(src_w * scale)))
                new_h = max(hero_h, int(round(src_h * scale)))
                resized = hero_img.resize((new_w, new_h), Image.LANCZOS)
                left_crop = (new_w - width) // 2
                top_crop = (new_h - hero_h) // 2
                cropped = resized.crop((left_crop, top_crop, left_crop + width, top_crop + hero_h))
                shaded = Image.blend(
                    cropped.convert("RGB"),
                    Image.new("RGB", (width, hero_h), COLOR_HERO_SHADE),
                    0.58,
                )
                fade = Image.new("RGBA", (width, hero_h), (0, 0, 0, 0))
                fade_draw = ImageDraw.Draw(fade)
                for row in range(hero_h):
                    t = row / max(1, hero_h - 1)
                    alpha_t = max(0.0, (t - 0.32) / 0.68)
                    alpha = int(236 * (alpha_t**1.35))
                    if alpha > 0:
                        fade_draw.line(
                            [(0, row), (width, row)],
                            fill=(9, 22, 34, min(255, alpha)),
                        )
                hero_layer = Image.alpha_composite(shaded.convert("RGBA"), fade).convert("RGB")
                image.paste(hero_layer, (0, 0))
        except Exception:
            pass
    if hero_img is None:
        for y in range(hero_h):
            color = _lerp_color(
                COLOR_HERO_FALLBACK_TOP,
                COLOR_HERO_FALLBACK_BOTTOM,
                y / max(1, hero_h - 1),
            )
            draw.line([(0, y), (width, y)], fill=color)
    draw.line([(0, hero_h), (width, hero_h)], fill=COLOR_MODULE_BORDER, width=1)


def _draw_rounded_box(
    draw: Any,
    box: tuple[int, int, int, int],
    *,
    radius: int,
    fill: tuple[int, int, int],
    outline: tuple[int, int, int] | None = None,
    width: int = 1,
) -> None:
    try:
        draw.rounded_rectangle(box, radius=radius, fill=fill, outline=outline, width=width)
    except Exception:
        draw.rectangle(box, fill=fill, outline=outline, width=width)


def _paste_contained(image: Any, source: Any, box: tuple[int, int, int, int]) -> bool:
    if source is None:
        return False
    try:
        box_w = max(1, box[2] - box[0])
        box_h = max(1, box[3] - box[1])
        src_w, src_h = source.size
        if src_w <= 0 or src_h <= 0:
            return False
        scale = min(box_w / src_w, box_h / src_h)
        new_w = max(1, int(round(src_w * scale)))
        new_h = max(1, int(round(src_h * scale)))
        resized = source.resize((new_w, new_h), Image.LANCZOS)
        px = box[0] + (box_w - new_w) // 2
        py = box[1] + (box_h - new_h) // 2
        image.paste(resized, (px, py), resized)
        return True
    except Exception:
        return False


def _draw_hero_content(
    image: Any,
    draw: Any,
    layout: _MenuLayout,
    data: dict[str, Any],
    fonts: _Fonts,
    logo_img: Any,
) -> None:
    hero = layout.hero
    width = layout.width
    eyebrow = str(data.get("enTitle") or "PETIT PLANET").strip().upper() or "PETIT PLANET"
    eyebrow_w = _text_w(fonts.eyebrow, eyebrow) + 2 * EYEBROW_PAD_X
    brand_w = LOGO_SIZE + BRAND_GAP + eyebrow_w
    brand_x = (width - brand_w) // 2
    brand_y = hero.brand_y

    logo_box = (brand_x, brand_y, brand_x + LOGO_SIZE, brand_y + LOGO_SIZE)
    if not _paste_contained(image, logo_img, logo_box):
        _draw_rounded_box(
            draw,
            logo_box,
            radius=13,
            fill=COLOR_HERO_FALLBACK_BOTTOM,
            outline=COLOR_MINT,
            width=1,
        )
        draw.text(
            (brand_x + LOGO_SIZE // 2, brand_y + LOGO_SIZE // 2),
            "星",
            font=fonts.logo,
            fill=COLOR_GOLD,
            anchor="mm",
        )
    pill_x = brand_x + LOGO_SIZE + BRAND_GAP
    pill_y = brand_y + (LOGO_SIZE - EYEBROW_PILL_H) // 2
    _draw_rounded_box(
        draw,
        (pill_x, pill_y, pill_x + eyebrow_w, pill_y + EYEBROW_PILL_H),
        radius=13,
        fill=COLOR_PREFIX_BOX_BG,
        outline=COLOR_PREFIX_BOX_BORDER,
        width=1,
    )
    draw.text(
        (pill_x + eyebrow_w // 2, pill_y + EYEBROW_PILL_H // 2),
        eyebrow,
        font=fonts.eyebrow,
        fill=COLOR_MINT,
        anchor="mm",
    )

    if hero.title_y is not None:
        for idx, line in enumerate(hero.title_lines):
            cy = hero.title_y + idx * HERO_TITLE_LINE_H + HERO_TITLE_LINE_H // 2
            draw.text(
                (width // 2, cy),
                line,
                font=fonts.hero_title,
                fill=COLOR_TEXT_MAIN,
                anchor="mm",
            )
    if hero.subtitle_y is not None:
        for idx, line in enumerate(hero.subtitle_lines):
            cy = hero.subtitle_y + idx * HERO_SUBTITLE_LINE_H + HERO_SUBTITLE_LINE_H // 2
            draw.text(
                (width // 2, cy),
                line,
                font=fonts.subtitle,
                fill=COLOR_TEXT_SUB,
                anchor="mm",
            )
    prefix = hero.prefix
    if prefix is not None and hero.prefix_y is not None:
        box_x = (width - prefix.width) // 2
        box_y = hero.prefix_y
        _draw_rounded_box(
            draw,
            (box_x, box_y, box_x + prefix.width, box_y + prefix.height),
            radius=14,
            fill=COLOR_PREFIX_BOX_BG,
            outline=COLOR_PREFIX_BOX_BORDER,
            width=1,
        )
        tip_cy = box_y + PREFIX_BOX_PAD_Y + PREFIX_TIP_LINE_H // 2
        draw.text(
            (width // 2, tip_cy),
            PREFIX_TIP_TEXT,
            font=fonts.prefix_tip,
            fill=COLOR_PREFIX_TIP,
            anchor="mm",
        )
        if prefix.rows:
            row_y = box_y + PREFIX_BOX_PAD_Y + PREFIX_TIP_LINE_H + PREFIX_TIP_GAP
            for row in prefix.rows:
                row_w = sum(tag[1] for tag in row) + PREFIX_TAG_GAP * (len(row) - 1)
                row_x = (width - row_w) // 2
                for text, tag_w, tag_h in row:
                    _draw_rounded_box(
                        draw,
                        (row_x, row_y, row_x + tag_w, row_y + tag_h),
                        radius=8,
                        fill=COLOR_PREFIX_TAG_BG,
                        outline=COLOR_PREFIX_TAG_BORDER,
                        width=1,
                    )
                    draw.text(
                        (row_x + tag_w // 2, row_y + tag_h // 2),
                        text,
                        font=fonts.prefix_tag,
                        fill=COLOR_GOLD,
                        anchor="mm",
                    )
                    row_x += tag_w + PREFIX_TAG_GAP
                row_y += PREFIX_TAG_H + PREFIX_TAG_GAP


def _draw_item(
    draw: Any,
    item: _ItemLayout,
    x: int,
    y: int,
    width: int,
    fonts: _Fonts,
) -> None:
    _draw_rounded_box(
        draw,
        (x, y, x + width, y + item.height),
        radius=CARD_RADIUS,
        fill=COLOR_CARD_BG,
        outline=COLOR_CARD_BORDER,
        width=1,
    )
    inner_x = x + CARD_PAD
    inner_w = width - 2 * CARD_PAD
    inner_right = inner_x + inner_w
    cursor_y = y + CARD_PAD

    title_h = len(item.title_lines) * ITEM_TITLE_LINE_H
    header_h = max(title_h, BADGE_H if item.badges else 0)
    for idx, line in enumerate(item.title_lines):
        cy = cursor_y + idx * ITEM_TITLE_LINE_H + ITEM_TITLE_LINE_H // 2
        draw.text(
            (inner_x, cy),
            line,
            font=fonts.item_title,
            fill=COLOR_TEXT_MAIN,
            anchor="lm",
        )
    if item.badges:
        badges_total = sum(item.badge_widths) + BADGE_GAP * (len(item.badge_widths) - 1)
        bx = inner_right - badges_total
        badge_cy = cursor_y + ITEM_TITLE_LINE_H // 2
        for (label, fg, bg), badge_w in zip(item.badges, item.badge_widths, strict=True):
            _draw_rounded_box(
                draw,
                (bx, badge_cy - BADGE_H // 2, bx + badge_w, badge_cy + BADGE_H // 2),
                radius=8,
                fill=bg,
            )
            draw.text(
                (bx + badge_w // 2, badge_cy),
                label,
                font=fonts.badge,
                fill=fg,
                anchor="mm",
            )
            bx += badge_w + BADGE_GAP
    cursor_y += header_h

    if item.chip_rows:
        cursor_y += CHIP_TOP_GAP
        for row_idx, row in enumerate(item.chip_rows):
            row_h = max(chip.height for chip in row)
            cx = inner_x
            for chip in row:
                _draw_rounded_box(
                    draw,
                    (cx, cursor_y, cx + chip.width, cursor_y + chip.height),
                    radius=7,
                    fill=COLOR_CHIP_BG,
                    outline=COLOR_CHIP_BORDER,
                    width=1,
                )
                for line_idx, line in enumerate(chip.lines):
                    cy = cursor_y + CHIP_PAD_Y + line_idx * CHIP_LINE_H + CHIP_LINE_H // 2
                    draw.text(
                        (cx + CHIP_PAD_X, cy),
                        line,
                        font=fonts.chip,
                        fill=COLOR_CHIP_TEXT,
                        anchor="lm",
                    )
                cx += chip.width + CHIP_GAP
            cursor_y += row_h
            if row_idx < len(item.chip_rows) - 1:
                cursor_y += CHIP_ROW_GAP

    if item.desc_lines:
        cursor_y += DESC_TOP_GAP
        for idx, line in enumerate(item.desc_lines):
            cy = cursor_y + idx * DESC_LINE_H + DESC_LINE_H // 2
            draw.text(
                (inner_x, cy),
                line,
                font=fonts.desc,
                fill=COLOR_TEXT_DESC,
                anchor="lm",
            )


def _draw_module(
    draw: Any,
    module: _ModuleLayout,
    x: int,
    y: int,
    width: int,
    fonts: _Fonts,
) -> None:
    _draw_rounded_box(
        draw,
        (x, y, x + width, y + MODULE_HEADER_H),
        radius=13,
        fill=COLOR_MODULE_BG,
        outline=COLOR_MODULE_BORDER,
        width=1,
    )
    _draw_rounded_box(
        draw,
        (x + 2, y + 9, x + 7, y + MODULE_HEADER_H - 9),
        radius=3,
        fill=module.accent,
    )
    icon_x = x + MODULE_HEADER_PAD_X + 4
    icon_y = y + (MODULE_HEADER_H - MODULE_ICON_SIZE) // 2
    _draw_rounded_box(
        draw,
        (icon_x, icon_y, icon_x + MODULE_ICON_SIZE, icon_y + MODULE_ICON_SIZE),
        radius=8,
        fill=COLOR_MODULE_ICON_BG,
        outline=COLOR_MODULE_ICON_BORDER,
        width=1,
    )
    draw.text(
        (icon_x + MODULE_ICON_SIZE // 2, icon_y + MODULE_ICON_SIZE // 2),
        module.glyph,
        font=fonts.module_icon,
        fill=COLOR_GOLD,
        anchor="mm",
    )
    title_x = icon_x + MODULE_ICON_SIZE + MODULE_ICON_GAP
    draw.text(
        (title_x, y + MODULE_HEADER_H // 2),
        module.title,
        font=fonts.module_title,
        fill=COLOR_TEXT_TITLE,
        anchor="lm",
    )
    count_text = f"{module.count} 项"
    count_w = _text_w(fonts.module_count, count_text) + 2 * MODULE_COUNT_PAD_X
    pill_x = x + width - MODULE_HEADER_PAD_X - count_w
    pill_y = y + (MODULE_HEADER_H - MODULE_COUNT_H) // 2
    _draw_rounded_box(
        draw,
        (pill_x, pill_y, pill_x + count_w, pill_y + MODULE_COUNT_H),
        radius=12,
        fill=COLOR_COUNT_BG,
        outline=COLOR_COUNT_BORDER,
        width=1,
    )
    draw.text(
        (pill_x + count_w // 2, pill_y + MODULE_COUNT_H // 2),
        count_text,
        font=fonts.module_count,
        fill=COLOR_MINT_BRIGHT,
        anchor="mm",
    )

    cursor_y = y + MODULE_HEADER_H + MODULE_CARD_TOP_GAP
    for row in module.rows:
        row_h = max((layout.height for layout in row if layout is not None), default=0)
        for col_idx, item in enumerate(row):
            if item is None:
                continue
            card_x = x + col_idx * (module.card_width + CARD_GAP)
            _draw_item(draw, item, card_x, cursor_y, module.card_width, fonts)
        cursor_y += row_h + CARD_GAP


def _draw_footer(
    draw: Any,
    layout: _MenuLayout,
    data: dict[str, Any],
    fonts: _Fonts,
) -> None:
    width = layout.width
    divider_y = layout.footer_divider_y
    x = OUTER_PAD
    end_x = width - OUTER_PAD
    while x < end_x:
        seg_end = min(x + 8, end_x)
        draw.line([(x, divider_y), (seg_end, divider_y)], fill=COLOR_DIVIDER, width=1)
        x += 14

    footer = layout.footer
    y = layout.footer_top
    for idx, line in enumerate(footer.disclaimer_lines):
        cy = y + idx * FOOTER_LINE_H + FOOTER_LINE_H // 2
        draw.text(
            (width // 2, cy),
            line,
            font=fonts.footer,
            fill=COLOR_TEXT_MUTED,
            anchor="mm",
        )
    if footer.disclaimer_lines:
        y += len(footer.disclaimer_lines) * FOOTER_LINE_H + FOOTER_VERSION_GAP
    sys_info = data.get("sys") if isinstance(data.get("sys"), dict) else {}
    version = str(sys_info.get("version") or data.get("version") or "0.1.4")
    version_text = f"astrbot_plugin_planet v{version} · Petitopia"
    draw.text(
        (width // 2, y + FOOTER_LINE_H // 2),
        version_text,
        font=fonts.footer_brand,
        fill=COLOR_MINT,
        anchor="mm",
    )


def _render_image(data: dict[str, Any]) -> Any:
    fonts = _make_fonts()
    modules = _extract_modules(data)
    layout = _build_layout(data, modules, fonts)
    image = Image.new("RGB", (layout.width, layout.height), COLOR_BG_TOP)
    hero_img = _resolve_hero_image(data)
    logo_img = _resolve_logo_image(data)
    _draw_background(image, layout, hero_img)
    draw = ImageDraw.Draw(image)
    _draw_hero_content(image, draw, layout, data, fonts, logo_img)

    if layout.empty:
        box = (OUTER_PAD, layout.content_top, OUTER_PAD + CONTENT_WIDTH, layout.content_top + 72)
        _draw_rounded_box(
            draw,
            box,
            radius=14,
            fill=COLOR_PANEL_BG,
            outline=COLOR_PANEL_BORDER,
            width=1,
        )
        draw.text(
            (layout.width // 2, layout.content_top + 36),
            "暂无可展示的功能模块",
            font=fonts.empty,
            fill=COLOR_TEXT_SUB,
            anchor="mm",
        )
    elif layout.single is not None:
        _draw_module(
            draw,
            layout.single,
            OUTER_PAD,
            layout.content_top,
            CONTENT_WIDTH,
            fonts,
        )
    else:
        for column_x, column in ((OUTER_PAD, layout.left), (OUTER_PAD + COLUMN_WIDTH + COL_GAP, layout.right)):
            cursor_y = layout.content_top
            for module in column:
                _draw_module(draw, module, column_x, cursor_y, COLUMN_WIDTH, fonts)
                cursor_y += module.height + MODULE_GAP

    _draw_footer(draw, layout, data, fonts)
    return image


def _cache_candidates(cache_dir: Path | str | None) -> list[Path]:
    candidates: list[Path] = []
    if cache_dir is not None:
        try:
            candidates.append(Path(cache_dir))
        except Exception:
            pass
    fallback = Path(tempfile.gettempdir()) / "astrbot_plugin_planet_render_cache"
    if all(candidate != fallback for candidate in candidates):
        candidates.append(fallback)
    return candidates


def _is_valid_png(path: Path) -> bool:
    try:
        if not path.is_file() or path.stat().st_size <= 0:
            return False
        with path.open("rb") as handle:
            return handle.read(8) == b"\x89PNG\r\n\x1a\n"
    except OSError:
        return False


def render_help_image(
    data: dict[str, Any],
    cache_dir: Path | str | None = None,
) -> str | None:
    """Render the help menu template data to a cached PNG using Pillow only.

    Returns the PNG path on success, or ``None`` on any failure (never raises).
    """
    if Image is None or ImageDraw is None:
        logger.warning("Planet Pillow help menu render skipped: Pillow is not available")
        return None
    try:
        if not isinstance(data, dict):
            logger.warning("Planet Pillow help menu render skipped: template data is not a mapping")
            return None
        digest = _compute_digest(data)
        filename = f"help-menu-{digest[:24]}.png"
        candidates = _cache_candidates(cache_dir)
        for directory in candidates:
            target = directory / filename
            if _is_valid_png(target):
                return str(target)

        image = _render_image(data)
        if image is None:
            logger.warning("Planet Pillow help menu render produced no image")
            return None

        errors: list[str] = []
        for directory in candidates:
            tmp_path: Path | None = None
            try:
                directory.mkdir(parents=True, exist_ok=True)
                target = directory / filename
                tmp_path = directory / f".tmp-help-{digest[:12]}-{uuid.uuid4().hex[:8]}.png"
                image.save(tmp_path, format="PNG")
                os.replace(tmp_path, target)
                return str(target)
            except Exception as exc:
                errors.append(f"{directory}: {exc}")
                if tmp_path is not None:
                    try:
                        tmp_path.unlink(missing_ok=True)
                    except OSError:
                        pass
        logger.warning(
            "Planet Pillow help menu render failed to save PNG: %s",
            "; ".join(errors) or "no writable cache directory",
        )
        return None
    except Exception as exc:
        logger.warning("Planet Pillow help menu render failed: %s", exc)
        return None
