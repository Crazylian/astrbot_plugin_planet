"""Static codex, recipe taxonomy reverse-lookup, flower crossbreed, neighbor, starsea, guide & code services."""

from __future__ import annotations

import re
from datetime import date, datetime, timezone
from typing import Any

from ..data.flower_chart import build_all_charts, build_family_chart
from ..data.loader import PlanetDataLoader
from ..data.starsea import NEIGHBORS, REGIONS, build_map_svg
from ..fuzzy import fuzzy_filter, fuzzy_search, resolve_alias
from ..models.types import RedeemCode, SourceResult
from ..sources.manager import DataSourceManager

WARN_BETA_TEXT = "数据来源于星布谷地三测，具体请以公测正式内容为准。"

GRADE_COLOR_MAP: dict[str, str] = {
    "S": "#ffd24a",
    "金色": "#ffd24a",
    "金": "#ffd24a",
    "A": "#c8a6ff",
    "紫色": "#c8a6ff",
    "紫": "#c8a6ff",
    "B": "#5ea0ff",
    "蓝色": "#5ea0ff",
    "蓝": "#5ea0ff",
    "C": "#ffffff",
    "白色": "#ffffff",
    "白": "#ffffff",
    "幻彩": "#ff8adf",
}

_INGREDIENT_TAXONOMY_EDGES: dict[str, tuple[str, ...]] = {
    # Subcategories -> Categories
    "红色蔬菜": ("蔬菜类",),
    "绿色蔬菜": ("蔬菜类",),
    "黄色蔬菜": ("蔬菜类",),
    "竹笋": ("蔬菜类", "绿色蔬菜"),
    "蘑菇": ("蔬菜类",),
    "胡萝卜": ("蔬菜类", "红色蔬菜"),
    "番茄": ("蔬菜类", "红色蔬菜"),
    "西红柿": ("蔬菜类", "红色蔬菜"),
    "辣椒": ("蔬菜类", "红色蔬菜"),
    "茄子": ("蔬菜类",),
    "卷心菜": ("蔬菜类", "绿色蔬菜"),
    "白菜": ("蔬菜类", "绿色蔬菜"),
    "青菜": ("蔬菜类", "绿色蔬菜"),
    "生菜": ("蔬菜类", "绿色蔬菜"),
    "黄瓜": ("蔬菜类", "绿色蔬菜"),
    "大蒜": ("蔬菜类",),
    "南瓜": ("蔬菜类", "黄色蔬菜"),
    "玉米": ("蔬菜类", "黄色蔬菜", "谷物类"),
    "土豆": ("蔬菜类", "黄色蔬菜"),
    "小麦": ("谷物类",),
    "水稻": ("谷物类",),
    "稻米": ("谷物类",),
    "大米": ("谷物类",),
    "红色水果": ("水果类",),
    "黄色水果": ("水果类",),
    "绿色水果": ("水果类",),
    "蓝色水果": ("水果类",),
    "苹果": ("水果类", "红色水果"),
    "草莓": ("水果类", "红色水果"),
    "火龙果": ("水果类", "红色水果"),
    "芒果": ("水果类", "黄色水果"),
    "香蕉": ("水果类", "黄色水果"),
    "菠萝": ("水果类", "黄色水果"),
    "牛油果": ("水果类", "绿色水果"),
    "甜瓜": ("水果类",),
    "百香果": ("水果类",),
    "仙人掌果": ("水果类",),
    "李子": ("水果类",),
    "蓝莓": ("水果类", "蓝色水果"),
    "淡水鱼": ("鱼类",),
    "河鱼": ("鱼类", "淡水鱼"),
    "海鱼": ("鱼类",),
    "草鱼": ("鱼类", "淡水鱼"),
    "红鲑": ("鱼类", "淡水鱼"),
    "青鳉": ("鱼类", "淡水鱼"),
    "三色锦鲤": ("鱼类", "淡水鱼"),
    "大黄鱼": ("鱼类", "海鱼"),
    "小丑鱼": ("鱼类", "海鱼"),
    "虾类": ("海鲜",),
    "龙虾": ("海鲜",),
    "螯龙虾": ("海鲜", "龙虾"),
    "眼斑龙虾": ("海鲜", "龙虾"),
    "蟹类": ("海鲜",),
    "贝类": ("海鲜",),
    "海胆": ("海鲜",),
    "鱼类": ("荤菜",),
    "海鲜": ("荤菜",),
    "肉": ("荤菜",),
    "蛋": ("荤菜",),
    "奶": ("荤菜",),
    "水果类": ("素食",),
    "鲜花": ("素食",),
    "谷物类": ("素食",),
    "蔬菜类": ("素食",),
}

_DATE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})")
_BIRTHDAY_RE = re.compile(r"^(\d{1,2})[-/月](\d{1,2})")


def grade_color(quality: Any, mode: str = "SABC") -> str:
    s = str(quality or "").strip()
    if not s:
        return "#fff7e6"
    if s in ("B", "蓝色", "蓝") and mode != "SABC":
        return "#ffffff"
    return GRADE_COLOR_MAP.get(s, "#fff7e6")


def grade_name(quality: Any, mode: str = "SABC") -> str:
    s = str(quality or "").strip()
    if s == "S":
        return "金色"
    if s == "A":
        return "紫色"
    if s == "B":
        return "蓝色" if mode == "SABC" else "白色"
    if s == "C":
        return "白色"
    return s or "-"


_INGREDIENT_QUALITY_PREFIX: dict[str, str] = {
    "S": "金",
    "金色": "金",
    "金": "金",
    "A": "紫",
    "紫色": "紫",
    "紫": "紫",
    "幻彩": "幻彩",
}
_INGREDIENT_NORMAL_QUALITIES: frozenset[str] = frozenset({"", "B", "C", "蓝色", "蓝", "白色", "白"})


def format_recipe_ingredients(recipe: dict[str, Any], *, empty: str = "-") -> str:
    """Format recipe ingredient slots into a compact formula string.

    - Options within one slot are joined with `/` (e.g. `水果类/鲜花`).
    - Distinct slots are joined with ` + ` (e.g. `草鱼 + 蔬菜类 + 鲜花`).
    - Above-normal qualities (`S` 金 / `A` 紫) and non-empty `note` are annotated compactly;
      normal `B` quality is omitted for readability.
    """
    parts: list[str] = []
    for ing in recipe.get("ingredients") or []:
        if not isinstance(ing, dict):
            continue
        names = [str(n).strip() for n in (ing.get("names") or []) if str(n).strip()]
        slot = "/".join(names)
        qual = str(ing.get("quality") or "").strip()
        if qual and qual not in _INGREDIENT_NORMAL_QUALITIES:
            q_label = _INGREDIENT_QUALITY_PREFIX.get(qual, qual)
            slot = f"{q_label}·{slot}" if slot else q_label
        note = str(ing.get("note") or "").strip()
        if note:
            slot = f"{slot}({note})" if slot else note
        if slot:
            parts.append(slot)
    return " + ".join(parts) if parts else empty


def calc_birthday_countdown(birthday: str, today: date | None = None) -> tuple[int | None, str]:
    m = _BIRTHDAY_RE.search(str(birthday or "").strip())
    if not m:
        return None, "生日未公开"
    month, day = int(m.group(1)), int(m.group(2))
    now_date = today or date.today()
    try:
        target = date(now_date.year, month, day)
    except ValueError:
        return None, "生日未公开"
    if target < now_date:
        try:
            target = date(now_date.year + 1, month, day)
        except ValueError:
            return None, "生日未公开"
    days_left = (target - now_date).days
    if days_left == 0:
        return 0, "今天生日!"
    return days_left, f"{days_left} 天后生日"


class CatalogService:
    """Queries bundled Planet-Plugin codex, recipes, flowers, neighbors, starsea islands, guides & codes."""

    def __init__(self, loader: PlanetDataLoader, source_manager: DataSourceManager) -> None:
        self.loader = loader
        self.source_manager = source_manager
        self._alias_map = loader.get_alias_map()
        self._taxonomy_parents, self._taxonomy_children = self._build_taxonomy()

    def resolve_alias(self, query: str) -> str:
        return resolve_alias(query, self._alias_map)

    def _build_taxonomy(self) -> tuple[dict[str, set[str]], dict[str, set[str]]]:
        parents: dict[str, set[str]] = {}
        children: dict[str, set[str]] = {}
        for child, pars in _INGREDIENT_TAXONOMY_EDGES.items():
            for p in pars:
                parents.setdefault(child, set()).add(p)
                children.setdefault(p, set()).add(child)

        # Enrich from crops.json varieties and creatures.json so specific crops/fish map into recipe categories
        for crop_group in self.loader.get_crops_full().get("crops") or []:
            kind = str(crop_group.get("kind") or "").strip()
            for var in crop_group.get("varieties") or []:
                vname = str(var.get("name") or "").strip()
                if vname and kind and vname != kind:
                    parents.setdefault(vname, set()).add(kind)
                    children.setdefault(kind, set()).add(vname)
        for cre in self.loader.get_creatures_full():
            cname = str(cre.get("name") or "").strip()
            sub = str(cre.get("subcategory") or "")
            if not cname:
                continue
            if sub == "水生生物":
                parents.setdefault(cname, set()).add("鱼类")
                children.setdefault("鱼类", set()).add(cname)
            elif sub == "海岸生物":
                parents.setdefault(cname, set()).add("海鲜")
                children.setdefault("海鲜", set()).add(cname)
        return parents, children

    def ingredient_scope(self, raw_query: str) -> set[str]:
        canonical = self.resolve_alias(raw_query)
        seeds = {raw_query.strip(), canonical}
        if f"{canonical}类" in self._taxonomy_children or f"{canonical}类" in self._taxonomy_parents:
            seeds.add(f"{canonical}类")

        scope = {s for s in seeds if s}
        # Traverse upwards (specific ingredient -> generic category like 番茄 -> 红色蔬菜 -> 蔬菜类 -> 素食)
        stack = list(scope)
        seen_up = set(scope)
        while stack:
            cur = stack.pop()
            for p in self._taxonomy_parents.get(cur, ()):
                if p not in seen_up:
                    seen_up.add(p)
                    scope.add(p)
                    stack.append(p)

        # Traverse downwards (generic category -> specific ingredients)
        stack = list(seeds)
        seen_down = set(seeds)
        while stack:
            cur = stack.pop()
            for c in self._taxonomy_children.get(cur, ()):
                if c not in seen_down:
                    seen_down.add(c)
                    scope.add(c)
                    stack.append(c)

        return scope

    # ---------- Codex Detail & Lists ----------

    def find_codex_entry(self, raw_query: str) -> dict[str, Any] | None:
        q = (raw_query or "").strip()
        if not q:
            return None
        canonical = self.resolve_alias(q)
        queries = [canonical] if canonical != q else [q]
        if q not in queries:
            queries.append(q)

        def _hit(arr: list[dict[str, Any]], key: str = "name") -> dict[str, Any] | None:
            for term in queries:
                tl = term.lower()
                exact = next((i for i in arr if str(i.get(key) or "").lower() == tl), None)
                if exact:
                    return exact
            for term in queries:
                sub = next((i for i in arr if term in str(i.get(key) or "")), None)
                if sub:
                    return sub
            for term in queries:
                fz = fuzzy_filter(arr, term, lambda i: str(i.get(key) or ""), alias_map=self._alias_map, limit=3)
                if fz:
                    return fz[0]
            return None

        cat_item = _hit(self.loader.get_catalog_full().get("items") or [])
        if cat_item:
            return {"kind": "catalog", "item": cat_item}
        cre = _hit(self.loader.get_creatures_full())
        if cre:
            return {"kind": "creature", "item": cre}
        fl = _hit(self.loader.get_flowers_full().get("flowers") or [])
        if fl:
            return {"kind": "flower", "item": fl}
        rec = _hit(self.loader.get_recipes_full())
        if rec:
            return {"kind": "recipe", "item": rec}
        for group in self.loader.get_crops_full().get("crops") or []:
            var = _hit(group.get("varieties") or [])
            if var:
                return {"kind": "crop", "item": var, "crop_kind": group.get("kind") or ""}
        # Fallback to static items.json for beta materials/guides items
        st_item = _hit(self.loader.get_static_items())
        if st_item:
            return {"kind": "static_item", "item": st_item}
        return None

    def list_codex_category(self, kind: str) -> tuple[str, int, list[dict[str, Any]]]:
        """Return (title, cols, rows) for list commands (海洋生物/海岸生物/陆地生物/友邻/菜谱/家具/服饰)."""
        if kind in ("海洋生物", "海岸生物", "陆地生物"):
            sub_map = {"海洋生物": "水生生物", "海岸生物": "海岸生物", "陆地生物": "陆地生物"}
            rows = [
                {
                    "name": c["name"],
                    "img_name": c["name"],
                    "meta": c.get("quality") or "",
                    "color": grade_color(c.get("quality"), "SAB"),
                }
                for c in self.loader.get_creatures_full()
                if c.get("subcategory") == sub_map[kind]
            ]
            return f"{kind}图鉴", 6, rows
        if kind == "友邻":
            rows = [
                {
                    "name": n["name"],
                    "img_name": n["name"],
                    "meta": n.get("job") or "",
                    "color": "#fff7e6",
                }
                for n in self.loader.get_neighbors_full()
            ]
            return "友邻列表", 4, rows
        if kind == "菜谱":
            rows = [
                {
                    "name": r["name"],
                    "img_name": r["name"],
                    "meta": r.get("category") or "",
                    "color": grade_color(r.get("quality"), "SAB"),
                }
                for r in self.loader.get_recipes_full()
            ]
            return "菜谱列表", 6, rows
        if kind in ("家具", "服饰"):
            rows = [
                {
                    "name": i["name"],
                    "img_name": i["name"],
                    "meta": i.get("subcategory") or "",
                    "color": grade_color(i.get("quality"), "SABC"),
                }
                for i in (self.loader.get_catalog_full().get("items") or [])
                if i.get("category") == kind
            ]
            return f"{kind}列表", 6, rows
        return f"{kind}列表", 6, []

    # ---------- Recipes ----------

    def find_recipe_or_by_ingredient(self, raw_query: str) -> dict[str, Any]:
        q = (raw_query or "").strip()
        all_recipes = self.loader.get_recipes_full()
        if not q:
            return {"mode": "empty", "total": len(all_recipes), "recipe": None, "matches": []}

        canonical = self.resolve_alias(q)
        # Single exact recipe match enters detail view; duplicate-name exact matches enter search
        # mode (exact matches first) so all same-name recipes and their formulas are shown together.
        exact_hits = [
            r
            for r in all_recipes
            if r.get("name") in (q, canonical)
            or q in (r.get("aliases") or [])
            or canonical in (r.get("aliases") or [])
        ]
        if len(exact_hits) == 1:
            return {"mode": "detail", "recipe": exact_hits[0], "matches": exact_hits, "total": len(all_recipes)}

        scope = self.ingredient_scope(q)
        exact_ids = {id(r) for r in exact_hits}
        extra_hits: list[dict[str, Any]] = []
        for r in all_recipes:
            if id(r) in exact_ids:
                continue
            ings = r.get("ingredients") or []
            matched_ing = any(
                any(n in scope for n in (ing.get("names") or []))
                for ing in ings
                if isinstance(ing, dict)
            )
            if matched_ing or q in str(r.get("name") or "") or canonical in str(r.get("name") or ""):
                extra_hits.append(r)

        hits = [*exact_hits, *extra_hits]
        if not hits:
            fuzzy_hits = fuzzy_filter(all_recipes, q, lambda r: str(r.get("name") or ""), alias_map=self._alias_map, limit=12)
            hits = fuzzy_hits

        return {"mode": "search", "recipe": None, "matches": hits, "total": len(all_recipes)}

    # ---------- Flowers ----------

    def find_flower_and_chart(self, raw_query: str) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        q = (raw_query or "").strip()
        data = self.loader.get_flowers_full()
        flowers = data.get("flowers") or []
        cross = data.get("crossbreed") or []
        canonical = self.resolve_alias(q)
        hit = (
            next((f for f in flowers if f.get("name") in (q, canonical)), None)
            or next((f for f in flowers if q in str(f.get("name") or "") or canonical in str(f.get("name") or "")), None)
        )
        if not hit:
            fz = fuzzy_filter(flowers, q, lambda f: str(f.get("name") or ""), alias_map=self._alias_map, limit=1)
            hit = fz[0] if fz else None
        if not hit:
            return None, None
        chart = build_family_chart(hit.get("family") or "", flowers, cross, highlight_name=hit.get("name"))
        return hit, chart

    def get_all_flower_charts(self) -> list[dict[str, Any]]:
        data = self.loader.get_flowers_full()
        return build_all_charts(data.get("flowers") or [], data.get("crossbreed") or [])

    def get_flower_recipes_text(self, family: str, highlight_name: str | None = None) -> list[str]:
        cross = self.loader.get_flowers_full().get("crossbreed") or []
        lines: list[str] = []
        for c in cross:
            if c.get("family") != family:
                continue
            parents = " + ".join(c.get("parents") or [])
            result = str(c.get("result") or "")
            if highlight_name and result != highlight_name and highlight_name not in (c.get("parents") or []):
                continue
            lines.append(f"  {parents} → {result}（{grade_name(c.get('grade'))}）")
        if not lines:
            for c in cross:
                if c.get("family") == family:
                    parents = " + ".join(c.get("parents") or [])
                    lines.append(f"  {parents} → {c.get('result')}（{grade_name(c.get('grade'))}）")
        return lines[:10]

    # ---------- Neighbors ----------

    def find_neighbor(self, raw_query: str) -> dict[str, Any] | None:
        q = (raw_query or "").strip()
        if not q:
            return None
        canonical = self.resolve_alias(q)
        all_n = self.loader.get_neighbors_full()
        hit = (
            next((n for n in all_n if n.get("name") in (q, canonical)), None)
            or next((n for n in all_n if q in str(n.get("name") or "") or canonical in str(n.get("name") or "")), None)
        )
        if hit:
            return hit
        fz = fuzzy_filter(all_n, q, lambda n: str(n.get("name") or ""), alias_map=self._alias_map, limit=1)
        return fz[0] if fz else None

    # ---------- Starsea Islands ----------

    def list_starsea_regions(self) -> list[dict[str, Any]]:
        views: list[dict[str, Any]] = []
        for region in REGIONS:
            islands_view = []
            for isl in region.get("islands") or []:
                species = isl.get("species") or [isl.get("type") or ""]
                lines = ["、".join(species[i : i + 8]) for i in range(0, len(species), 8)]
                islands_view.append(
                    {
                        "no": isl["no"],
                        "name": isl["name"],
                        "type": isl["type"],
                        "specialty": isl["specialty"],
                        "note": isl.get("note") or "",
                        "species_lines": lines,
                    }
                )
            views.append(
                {
                    "key": region["key"],
                    "title": region["title"],
                    "map_svg": build_map_svg(region),
                    "islands": islands_view,
                    "neighbors": [{"name": n, "img_name": n} for n in NEIGHBORS.get(region["key"], [])],
                }
            )
        return views

    def find_island(self, raw_query: str) -> dict[str, Any] | None:
        q = (raw_query or "").strip()
        if not q:
            return None
        canonical = self.resolve_alias(q)
        for region in REGIONS:
            islands = region.get("islands") or []
            hit = (
                next((it for it in islands if it["name"] in (q, canonical)), None)
                or next((it for it in islands if q in it["name"] or canonical in it["name"]), None)
            )
            if hit:
                return self._build_single_island_view(region, hit)

        flat = [{**it, "_region": r} for r in REGIONS for it in (r.get("islands") or [])]
        fz = fuzzy_filter(flat, q, lambda x: str(x.get("name") or ""), alias_map=self._alias_map, limit=1)
        if fz:
            hit = fz[0]
            return self._build_single_island_view(hit["_region"], hit)
        return None

    def _build_single_island_view(self, region: dict[str, Any], isl: dict[str, Any]) -> dict[str, Any]:
        return {
            "region_key": region["key"],
            "region_title": region["title"],
            "map_svg": build_map_svg(region, highlight_no=int(isl["no"])),
            "island": {
                "no": isl["no"],
                "name": isl["name"],
                "type": isl["type"],
                "specialty": isl["specialty"],
                "note": isl.get("note") or "",
            },
            "species": [{"name": sp, "img_name": sp} for sp in (isl.get("species") or [])],
            "neighbors": [{"name": n, "img_name": n} for n in NEIGHBORS.get(region["key"], [])],
        }

    def search_islands_by_specialty(self, raw_query: str) -> list[str]:
        q = (raw_query or "").strip()
        if not q:
            return []
        canonical = self.resolve_alias(q)
        terms = {q.lower(), canonical.lower()}
        lines: list[str] = []
        for region in REGIONS:
            for isl in region.get("islands") or []:
                hay = f"{isl.get('specialty', '')} {' '.join(isl.get('species') or [])}".lower()
                if any(t in hay for t in terms):
                    lines.append(f"{region['title']} · {isl['no']} {isl['name']}（特产：{isl['specialty']}）")
        return lines

    # ---------- Guides ----------

    def query_guides(self, raw_query: str = "") -> list[dict[str, Any]]:
        guides = self.loader.get_static_guides()
        q = (raw_query or "").strip()
        if not q:
            return guides

        day_match = re.search(r"(\d+)", q)
        if day_match:
            day_num = int(day_match.group(1))
            hit = [g for g in guides if int(g.get("day") or 0) == day_num]
            if hit:
                return hit

        canonical = self.resolve_alias(q).lower()
        q_low = q.lower()
        matched: list[dict[str, Any]] = []
        for g in guides:
            blob = " ".join(
                [
                    str(g.get("name") or ""),
                    " ".join(g.get("aliases") or []),
                    " ".join(t.get("title", "") for t in (g.get("tasks") or []) if isinstance(t, dict)),
                    " ".join(g.get("pitfalls") or []),
                    " ".join(t.get("title", "") for t in (g.get("dailyMustDo") or []) if isinstance(t, dict)),
                ]
            ).lower()
            if q_low in blob or canonical in blob:
                matched.append(g)
        return matched

    # ---------- Redeem Codes (Merged Holyfox + Local) ----------

    @staticmethod
    def _normalize_code(raw: RedeemCode, today_str: str) -> RedeemCode:
        code = raw.code.strip()
        valid_raw = raw.valid_until.strip()
        m = _DATE_RE.match(valid_raw)
        valid_until = m.group(1) if m else valid_raw
        is_expired = raw.status == "expired" or (bool(valid_until) and valid_until < today_str)
        return RedeemCode(
            id=raw.id or f"code-{code.lower()}",
            name=raw.name.strip() or code,
            code=code,
            origin=raw.origin.strip() or "官方",
            valid_until=valid_until,
            reward=raw.reward.strip() or "未知奖励",
            status="expired" if is_expired else ("pending" if raw.status == "pending" else "active"),
            server=raw.server.strip(),
            note=raw.note.strip(),
            source=raw.source or "未知来源",
            verified=raw.verified or "community",
            updated_at=raw.updated_at or today_str,
            aliases=list(raw.aliases),
        )

    @staticmethod
    def _merge_code(existing: RedeemCode, incoming: RedeemCode) -> RedeemCode:
        return RedeemCode(
            id=existing.id,
            name=existing.name,
            code=existing.code,
            origin=existing.origin or incoming.origin,
            valid_until=existing.valid_until or incoming.valid_until,
            reward=existing.reward if existing.reward and existing.reward != "未知奖励" else incoming.reward,
            status="expired" if (existing.status == "expired" or incoming.status == "expired") else existing.status,
            server=existing.server or incoming.server,
            note=existing.note or incoming.note,
            source=existing.source,
            verified=existing.verified,
            updated_at=existing.updated_at or incoming.updated_at,
            aliases=list(existing.aliases),
        )

    async def get_all_codes(self, *, today_str: str | None = None) -> SourceResult[list[RedeemCode]]:
        today = today_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")

        async def _fetch(adapter: Any, ctx: Any) -> list[RedeemCode] | None:
            raw_list = await adapter.get_codes(ctx)
            if not isinstance(raw_list, list):
                return None
            return [self._normalize_code(c, today) for c in raw_list if c.code.strip()]

        return await self.source_manager.query_merged(
            "codes",
            _fetch,
            key_fn=lambda c: c.code.strip().upper(),
            merge_fn=self._merge_code,
        )

    async def get_active_codes(self, *, today_str: str | None = None) -> tuple[list[RedeemCode], SourceResult[list[RedeemCode]]]:
        today = today_str or datetime.now(timezone.utc).strftime("%Y-%m-%d")
        res = await self.get_all_codes(today_str=today)
        active = [
            c
            for c in (res.data or [])
            if c.origin and c.status == "active" and (not c.valid_until or c.valid_until >= today)
        ]
        return active, res

    # ---------- Local Knowledge-Base QA (No hallucination fallback) ----------

    def answer_local_qa(self, question: str) -> tuple[bool, str]:
        q_raw = (question or "").strip()
        if not q_raw:
            return False, "请输入具体问题，例如：p智能问答 树胶能卖吗 / 第3天干什么"

        canonical = self.resolve_alias(q_raw)
        cleaned = re.sub(r"[？?！!。,.，、\s]+", " ", canonical).strip()
        raw_tokens = [t for t in cleaned.split(" ") if t]
        bigrams = [tk[i : i + 2] for tk in raw_tokens if len(tk) >= 2 for i in range(len(tk) - 1)]
        tokens = list(dict.fromkeys([*raw_tokens, *bigrams]))
        q_lower = canonical.lower()

        def score_text(haystack: str, entity_names: list[str] | None = None) -> int:
            low = haystack.lower()
            score = 0
            if q_lower in low:
                score += 12
            for nm in entity_names or []:
                nm_low = str(nm).strip().lower()
                if len(nm_low) >= 2 and nm_low in q_lower:
                    score += 12
            for tk in tokens:
                if len(tk) >= 2 and tk.lower() in low:
                    score += 4 if len(tk) >= 3 else 2
            return score

        candidates: list[tuple[int, str, str, str]] = []
        for it in self.loader.get_static_items():
            obtain = it.get("obtain") or {}
            text = f"{it.get('name')} {' '.join(it.get('aliases') or [])} {it.get('category')} {obtain.get('place', '')} {' '.join(it.get('usage') or [])} {it.get('sellPriority', '')}"
            s = score_text(text, [str(it.get("name") or ""), *(it.get("aliases") or [])])
            if s > 0:
                candidates.append(
                    (
                        s,
                        f"物品：{it.get('name')}（{it.get('category')}）",
                        f"获取：{obtain.get('place', '-')}（{obtain.get('time', '-')}/{obtain.get('weather', '-')}）；用途：{'、'.join(it.get('usage') or [])}；出售建议：{it.get('sellPriority', '-')}",
                        str(it.get("source") or "本地图鉴"),
                    )
                )

        for r in self.loader.get_static_recipes():
            effs = "；".join(f"{e.get('name')}({e.get('tier')}) {e.get('desc')}" for e in (r.get("effects") or []))
            slots = " + ".join("/".join(sl.get("anyOf") or [sl.get("type", "")]) for sl in (r.get("slots") or []))
            text = f"{r.get('name')} {' '.join(r.get('aliases') or [])} {r.get('cooker')} {effs} {slots}"
            s = score_text(text, [str(r.get("name") or ""), *(r.get("aliases") or [])])
            if s > 0:
                candidates.append(
                    (
                        s,
                        f"菜谱：{r.get('name')}",
                        f"类别：{r.get('category')}（Lv.{r.get('level')}，{r.get('cooker')}）；体力 +{r.get('stamina')}；效果：{effs}；食材：{slots}",
                        str(r.get("source") or "本地菜谱库"),
                    )
                )

        for nb in self.loader.get_static_neighbors():
            text = f"{nb.get('name')} {' '.join(nb.get('aliases') or [])} {nb.get('buff', '')} {' '.join(nb.get('giftLikes') or [])} {nb.get('job', '')}"
            s = score_text(text, [str(nb.get("name") or ""), *(nb.get("aliases") or [])])
            if s > 0:
                candidates.append(
                    (
                        s,
                        f"友邻：{nb.get('name')}",
                        f"定位：{nb.get('job')}；增益：{nb.get('buff')}；喜好礼物：{'、'.join(nb.get('giftLikes') or [])}；生日：{nb.get('birthday')}",
                        str(nb.get("source") or "本地友邻库"),
                    )
                )

        for gd in self.loader.get_static_guides():
            tasks = "；".join(t.get("title", "") for t in (gd.get("tasks") or []) if isinstance(t, dict))
            pitfalls = "；".join(gd.get("pitfalls") or [])
            text = f"{gd.get('name')} 第{gd.get('day')}天 {tasks} {pitfalls}"
            s = score_text(text, [f"第{gd.get('day')}天", *(gd.get("aliases") or [])])
            if s > 0:
                candidates.append(
                    (
                        s,
                        str(gd.get("name") or ""),
                        f"任务：{tasks}；避坑：{pitfalls}",
                        str(gd.get("source") or "本地开荒攻略"),
                    )
                )

        for cb in self.loader.get_static_crossbreed():
            text = f"{cb.get('name')} {' '.join(cb.get('inputs') or [])} {' '.join(cb.get('outputs') or [])} {cb.get('layout', '')}"
            s = score_text(text, [str(cb.get("name") or ""), *(cb.get("aliases") or []), *(cb.get("outputs") or [])])
            if s > 0:
                candidates.append(
                    (
                        s,
                        str(cb.get("name") or ""),
                        f"组合：{'+'.join(cb.get('inputs') or [])} → {'/'.join(cb.get('outputs') or [])}；布局：{cb.get('layout')}；说明：{cb.get('probNote')}",
                        str(cb.get("source") or "本地杂交库"),
                    )
                )

        candidates.sort(key=lambda x: x[0], reverse=True)
        top = [c for c in candidates if c[0] >= 4][:3]
        if not top:
            return (
                False,
                "抱歉，当前本地知识库未收录该问题的确切来源条目（为防止编造信息，暂不猜测）。\n"
                "你可以尝试：p菜谱 <菜名/食材>、p图鉴 <物品名>、p友邻 <名字>、p星屿 <岛屿名>、p开荒 第N天",
            )

        lines = ["【星布谷地知识库回答】"]
        for idx, (_, title, content, source) in enumerate(top, 1):
            lines.append(f"{idx}. {title}\n   {content}\n   [来源：{source}]")
        return True, "\n".join(lines)

    def search_unified_summary(self, query: str) -> str:
        """Compact text summary across codex/recipes/flowers/neighbors/islands for LLM tools."""
        found = self.find_codex_entry(query)
        if found:
            kind = found["kind"]
            item = found["item"]
            if kind == "catalog":
                facts = [f"{f['label']}:{f['value']}" for f in ((item.get("details") or {}).get("facts") or [])[:6]]
                return (
                    f"【图鉴 · {item['name']}】分类：{item.get('category', '-')}/{item.get('subcategory', '-')}｜"
                    f"品质：{grade_name(item.get('quality'))}\n"
                    f"{'；'.join(facts)}\n{item.get('description') or ''}"
                ).strip()
            if kind == "creature":
                return (
                    f"【生物 · {item['name']}】分类：{item.get('subcategory', '-')}｜品质：{grade_name(item.get('quality'), 'SAB')}\n"
                    f"地区：{item.get('region', '-')}｜出没地：{item.get('habitat', '-')}｜季节：{item.get('season', '-')}｜"
                    f"时间：{item.get('time', '-')}｜天气：{item.get('weather', '-')}\n{item.get('description') or ''}"
                ).strip()
            if kind == "flower":
                recipes = self.get_flower_recipes_text(item.get("family") or "", item.get("name"))
                return (
                    f"【花卉 · {item['name']}】花种：{item.get('family', '-')}｜颜色：{'、'.join(item.get('colors') or [])}｜"
                    f"品质：{grade_name(item.get('grade'))}｜产地：{item.get('area', '-')}"
                    + ("\n杂交路线：\n" + "\n".join(recipes) if recipes else "")
                )
            if kind == "recipe":
                ings = format_recipe_ingredients(item)
                buff = item.get("buff") or {}
                buff_str = f"{buff.get('name', '')}{buff.get('tier', '')}" if isinstance(buff, dict) and buff.get("name") else "-"
                stamina_str = "-" if item.get("stamina") is None else str(item["stamina"])
                return (
                    f"【菜谱 · {item['name']}】分类：{item.get('category') or '-'}｜厨具：{item.get('cooker') or '-'}｜"
                    f"体力：{stamina_str}｜效果：{buff_str}\n食材：{ings}"
                )
            if kind == "crop":
                return f"【作物 · {item['name']}】所属作物：{found.get('crop_kind', '-')}｜品种：{item.get('variant', '-')}｜品质：{grade_name(item.get('quality'))}"
            if kind == "static_item":
                ob = item.get("obtain") or {}
                return (
                    f"【物品 · {item['name']}】分类：{item.get('category', '-')}｜品质：{item.get('quality', '-')}\n"
                    f"地点：{ob.get('place', '-')}｜时段/天气：{ob.get('time', '-')}/{ob.get('weather', '-')}\n"
                    f"用途：{'、'.join(item.get('usage') or [])}｜建议：{item.get('sellPriority', '-')}"
                )

        # Fallback fuzzy suggestions
        all_names = [
            *(x["name"] for x in (self.loader.get_catalog_full().get("items") or [])),
            *(x["name"] for x in self.loader.get_creatures_full()),
            *(x["name"] for x in self.loader.get_recipes_full()),
            *(x["name"] for x in self.loader.get_neighbors_full()),
        ]
        res = fuzzy_search(all_names, query, lambda s: s, alias_map=self._alias_map, limit=5)
        if res.top_suggestions:
            return f"未找到精确匹配「{query}」，猜你想找：{'、'.join(res.top_suggestions)}"
        return f"图鉴未找到「{query}」。"
