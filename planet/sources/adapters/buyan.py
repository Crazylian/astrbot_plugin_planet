"""Buyan Petit Planet Cookbook recipe complement adapter."""

from __future__ import annotations

from typing import Any

from ...data.loader import PlanetDataLoader
from ..base import SourceAdapter, SourceQueryContext


class BuyanAdapter(SourceAdapter):
    id = "buyan"
    writable = False

    def __init__(self, loader: PlanetDataLoader) -> None:
        self.loader = loader

    async def get_recipes(self, ctx: SourceQueryContext) -> list[dict[str, Any]] | None:
        all_recipes = self.loader.get_static_recipes()
        matched = [
            r
            for r in all_recipes
            if r.get("enName") or "buyan" in str(r.get("source") or "").lower()
        ]
        return matched or None
