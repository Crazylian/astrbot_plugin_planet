"""Bugubook (杏鲍菇手册) recipe source adapter."""

from __future__ import annotations

from typing import Any

from ...data.loader import PlanetDataLoader
from ..base import SourceAdapter, SourceQueryContext


class BugubookAdapter(SourceAdapter):
    id = "bugubook"
    writable = False

    def __init__(self, loader: PlanetDataLoader) -> None:
        self.loader = loader

    async def get_recipes(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        all_recipes = self.loader.get_static_recipes()
        matched = [
            r
            for r in all_recipes
            if "杏鲍菇手册" in str(r.get("source") or "") or "bugubook" in str(r.get("source") or "").lower()
        ]
        return matched or all_recipes
