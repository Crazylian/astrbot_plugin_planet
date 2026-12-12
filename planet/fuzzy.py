"""Alias resolution and fuzzy search utilities aligned with Planet-Plugin."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Generic, TypeVar

T = TypeVar("T")


def build_alias_map(raw_aliases: Mapping[str, Sequence[str]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for canonical, aliases in (raw_aliases or {}).items():
        c = str(canonical).strip()
        if not c:
            continue
        out[c.lower()] = c
        if isinstance(aliases, (list, tuple)):
            for alias in aliases:
                a = str(alias).strip()
                if a:
                    out[a.lower()] = c
    return out


def resolve_alias(query: str, alias_map: Mapping[str, str] | None = None) -> str:
    q = (query or "").strip()
    if not q or not alias_map:
        return q
    return alias_map.get(q.lower(), q)


def levenshtein(a: str, b: str) -> int:
    m, n = len(a), len(b)
    if m == 0:
        return n
    if n == 0:
        return m
    dp = list(range(n + 1))
    for i in range(1, m + 1):
        prev = dp[0]
        dp[0] = i
        ai = a[i - 1]
        for j in range(1, n + 1):
            tmp = dp[j]
            cost = 0 if ai == b[j - 1] else 1
            dp[j] = min(dp[j] + 1, dp[j - 1] + 1, prev + cost)
            prev = tmp
    return dp[n]


@dataclass
class FuzzySearchResult(Generic[T]):
    exact: list[T]
    fuzzy: list[T]
    top_suggestions: list[T]


def fuzzy_search(
    items: Sequence[T],
    raw_query: str,
    get_name: Callable[[T], str],
    *,
    get_aliases: Callable[[T], Sequence[str]] | None = None,
    alias_map: Mapping[str, str] | None = None,
    limit: int = 10,
) -> FuzzySearchResult[T]:
    q = (raw_query or "").strip().lower()
    canonical = resolve_alias(raw_query, alias_map).lower()
    if not q:
        return FuzzySearchResult(exact=[], fuzzy=list(items[:limit]), top_suggestions=[])

    exact: list[T] = []
    scored: list[tuple[int, int, T]] = []

    for idx, item in enumerate(items):
        name = str(get_name(item) or "")
        name_lower = name.lower()
        item_aliases = [str(a).lower() for a in (get_aliases(item) if get_aliases else ()) if a]

        if name_lower in (q, canonical) or q in item_aliases or canonical in item_aliases:
            exact.append(item)
            continue

        best_score = -1
        if name_lower.startswith(q) or name_lower.startswith(canonical):
            best_score = 90
        elif q in name_lower or canonical in name_lower:
            best_score = 75
        elif any(q in a or canonical in a for a in item_aliases):
            best_score = 70
        elif len(q) >= 2 and name_lower:
            dist = min(levenshtein(q, name_lower), levenshtein(canonical, name_lower))
            max_len = max(len(q), len(name_lower), 1)
            sim = round((1 - dist / max_len) * 100)
            if dist <= 1 and sim >= 60 and name_lower[0] == q[0]:
                best_score = 50

        if best_score > 0:
            scored.append((best_score, -idx, item))

    scored.sort(key=lambda pair: (pair[0], pair[1]), reverse=True)
    fuzzy = [entry[2] for entry in scored[:limit]]

    suggestions: list[T] = []
    for candidate in [*exact, *fuzzy]:
        if candidate not in suggestions:
            suggestions.append(candidate)
        if len(suggestions) >= 3:
            break

    return FuzzySearchResult(exact=exact, fuzzy=fuzzy, top_suggestions=suggestions)


def fuzzy_filter(
    items: Sequence[T],
    raw_query: str,
    get_name: Callable[[T], str],
    *,
    alias_map: Mapping[str, str] | None = None,
    limit: int = 30,
) -> list[T]:
    q = (raw_query or "").strip()
    if not q:
        return []
    res = fuzzy_search(items, q, get_name, alias_map=alias_map, limit=limit)
    src = res.exact if res.exact else res.fuzzy
    out: list[T] = []
    for item in src:
        if item not in out:
            out.append(item)
    return out
