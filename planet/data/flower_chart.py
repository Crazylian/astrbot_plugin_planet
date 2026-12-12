"""Flower crossbreed tree layout engine faithfully ported from Planet-Plugin."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

R = 44
ROW = 128
COL = 232
PAD_X = 30
PAD_TOP = 34
LABEL_H = 42
GROUP_GAP = 0

_GRADE_COL = {"C": 0, "B": 1, "A": 2, "S": 3}
_GRADE_RANK = {"S": 0, "A": 1, "B": 2, "C": 3}


def _grade_col(grade: Any) -> int:
    return _GRADE_COL.get(str(grade or "C"), 0)


def _grade_rank(grade: Any) -> int:
    return _GRADE_RANK.get(str(grade or ""), 4)


def build_family_chart(
    family: str,
    flowers: list[dict[str, Any]],
    cross: list[dict[str, Any]],
    highlight_name: str | None = None,
    img_resolver: Callable[[str], str | None] | None = None,
) -> dict[str, Any] | None:
    """Compute flower crossbreeding flowchart node coordinates and orthogonal SVG paths."""
    flower_of: dict[str, dict[str, Any]] = {
        str(f["name"]): f for f in flowers if f.get("family") == family and f.get("name")
    }
    if not flower_of:
        return None

    ordered = sorted(
        flower_of.values(),
        key=lambda f: (f.get("sort", 0) or 0, str(f.get("name", ""))),
    )

    recipes: list[dict[str, Any]] = []
    for idx, c in enumerate(cross or []):
        if c.get("family") != family:
            continue
        parents = c.get("parents") or []
        p1 = parents[0] if len(parents) > 0 else None
        p2 = parents[1] if len(parents) > 1 else None
        result = c.get("result")
        if result and (p1 or p2):
            recipes.append(
                {
                    "id": idx + 1,
                    "parent1": p1,
                    "parent2": p2,
                    "result": result,
                    "sort": idx,
                    "grade": c.get("grade"),
                }
            )
    if not recipes:
        return None

    by_result = {r["result"]: r for r in recipes}
    parent_names = {p for r in recipes for p in (r["parent1"], r["parent2"]) if p}

    nodes: list[dict[str, Any]] = []
    edges: list[dict[str, Any]] = []
    seq = 0
    expanded: dict[str, dict[str, Any]] = {}
    cyclic = False

    def add_node(name: str, col: int, kind: str) -> dict[str, Any]:
        nonlocal seq
        seq += 1
        fl = flower_of.get(name) or {"name": name, "grade": None}
        node = {
            "key": f"{col}::{name}::{seq}",
            "name": name,
            "col": col,
            "row": 0.0,
            "kind": kind,
            "grade": fl.get("grade"),
            "img": img_resolver(name) if img_resolver else None,
            "parents": None,
            "recipe": None,
        }
        nodes.append(node)
        return node

    def build_parent(name: str | None, child_col: int) -> dict[str, Any] | None:
        if not name:
            return None
        fl = flower_of.get(name)
        if name not in by_result:
            return add_node(name, max(0, child_col - 1), "base")
        if name in expanded:
            return add_node(name, _grade_col(fl.get("grade") if fl else "C"), "stub")
        return build_sourced(name)

    def build_sourced(name: str) -> dict[str, Any]:
        nonlocal cyclic
        fl = flower_of.get(name)
        recipe = by_result.get(name)
        if not recipe:
            return add_node(name, _grade_col(fl.get("grade") if fl else "C"), "base")
        if name in expanded:
            cyclic = True
            return add_node(name, _grade_col(fl.get("grade") if fl else "C"), "stub")
        node = add_node(name, _grade_col(fl.get("grade") if fl else "C"), "expanded")
        expanded[name] = node
        a = build_parent(recipe["parent1"], node["col"])
        b = build_parent(recipe["parent2"], node["col"])
        node["parents"] = [a, b]
        node["recipe"] = recipe
        return node

    if highlight_name and highlight_name in flower_of:
        root_nodes = [build_sourced(highlight_name)]
    else:
        roots = [f for f in ordered if f["name"] not in parent_names]
        roots.sort(
            key=lambda f: (
                _grade_rank(f.get("grade")),
                by_result.get(f["name"], {}).get("sort", 0),
            )
        )
        root_nodes = [build_sourced(r["name"]) for r in roots]

    cursor = 0.0

    def next_leaf() -> float:
        nonlocal cursor
        row = cursor
        cursor += 1.0
        return row

    def layout_below(node: dict[str, Any]) -> None:
        nonlocal cursor
        parents = node.get("parents")
        if not parents:
            node["row"] = next_leaf()
            return
        a, b = parents[0], parents[1]
        if not a:
            node["row"] = next_leaf()
            return
        layout_below(a)
        if b and b["kind"] == "stub" and b["name"] == a["name"]:
            b["row"] = a["row"] + 1.0
            cursor = max(cursor, b["row"] + 1.0)
        elif b:
            layout_below(b)
        node["row"] = (a["row"] + (b["row"] if b else a["row"])) / 2.0

    for root in root_nodes:
        layout_below(root)
        cursor += GROUP_GAP

    for n in nodes:
        if not n.get("parents"):
            continue
        for p in n["parents"]:
            if p:
                edges.append({"from": p, "to": n, "recipe": n["recipe"]})

    if not nodes:
        return None

    min_row = min(n["row"] for n in nodes)
    for n in nodes:
        n["row"] -= min_row
        n["x"] = PAD_X + R + n["col"] * COL
        n["y"] = PAD_TOP + R + n["row"] * ROW

    rail_idx: dict[str, int] = {}
    out_edges: list[dict[str, str]] = []
    for e in edges:
        key = f"r{e['recipe']['id']}"
        if key not in rail_idx:
            rail_idx[key] = len(rail_idx) % 4
        idx = rail_idx[key]
        rail = e["to"]["x"] - R - 34 - 12 * idx
        d = f"M {e['from']['x'] + R} {e['from']['y']} H {rail} V {e['to']['y']} H {e['to']['x'] - R}"
        out_edges.append({"d": d})

    max_x = max(n["x"] for n in nodes)
    max_y = max(n["y"] for n in nodes)
    width = int(max_x + R + PAD_X)
    height = int(max_y + R + LABEL_H + PAD_TOP)

    out_nodes = [
        {
            "name": n["name"],
            "img": n["img"],
            "x": n["x"],
            "y": n["y"],
            "grade": n["grade"] or "C",
            "hl": 1 if highlight_name and n["name"] == highlight_name else 0,
        }
        for n in nodes
    ]
    return {
        "family": family,
        "width": width,
        "height": height,
        "nodes": out_nodes,
        "edges": out_edges,
        "cyclic": cyclic,
    }


def build_all_charts(
    flowers: list[dict[str, Any]],
    cross: list[dict[str, Any]],
    img_resolver: Callable[[str], str | None] | None = None,
) -> list[dict[str, Any]]:
    families: list[str] = []
    for fl in flowers or []:
        fam = fl.get("family")
        if fam and fam not in families:
            families.append(fam)
    charts: list[dict[str, Any]] = []
    for fam in families:
        ch = build_family_chart(fam, flowers, cross, img_resolver=img_resolver)
        if ch:
            charts.append(ch)
    return charts
