"""Direct API client for Xingguang Station (星光小站 https://xbgd.sanha2333.cn/api)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import quote

from ..http_client import AsyncHttpClient
from ..models.types import BindAccount
from ..safety import contains_sensitive_credential

DEFAULT_XBGD_BASE = "https://xbgd.sanha2333.cn/api"


def _to_number(val: Any) -> float | None:
    if val is None or str(val).strip() == "":
        return None
    try:
        return float(val)
    except (TypeError, ValueError):
        return None


class SiteApiClient:
    """Async client covering all read/write endpoints of xbgd.sanha2333.cn/api."""

    def __init__(
        self,
        http_client: AsyncHttpClient,
        *,
        base_url: str = DEFAULT_XBGD_BASE,
        token: str = "",
        timeout_ms: int = 9000,
    ) -> None:
        self.http = http_client
        self.base_url = (base_url or DEFAULT_XBGD_BASE).rstrip("/")
        self.token = token.strip()
        self.timeout_ms = timeout_ms

    def _headers(self) -> dict[str, str]:
        if not self.token:
            return {}
        return {
            "Authorization": f"Bearer {self.token}",
            "X-Service-Token": self.token,
        }

    def img_url(self, raw: str | None) -> str | None:
        if not raw:
            return None
        s = str(raw).strip()
        if re.match(r"^https?://", s, re.I):
            return s
        origin = re.sub(r"/api/?$", "", self.base_url)
        return f"{origin}{s}" if s.startswith("/") else f"{origin}/{s}"

    async def _get(self, path: str, timeout_ms: int | None = None) -> Any:
        res = await self.http.fetch_json(
            f"{self.base_url}{path}",
            headers=self._headers(),
            timeout_ms=timeout_ms or self.timeout_ms,
        )
        if not res.ok or (isinstance(res.data, dict) and res.data.get("success") is False):
            msg = res.data.get("message") if isinstance(res.data, dict) else None
            raise RuntimeError(res.error or msg or "接口异常")
        if isinstance(res.data, dict) and "data" in res.data:
            return res.data["data"]
        return res.data

    async def _post(self, path: str, body: dict[str, Any], timeout_ms: int = 12000) -> Any:
        res = await self.http.fetch_json(
            f"{self.base_url}{path}",
            method="POST",
            headers=self._headers(),
            body=body,
            timeout_ms=timeout_ms,
        )
        if not res.ok or (isinstance(res.data, dict) and res.data.get("success") is False):
            msg = res.data.get("message") if isinstance(res.data, dict) else None
            raise RuntimeError(res.error or msg or "写入失败")
        if isinstance(res.data, dict) and "data" in res.data:
            return res.data["data"]
        return res.data

    # ---------- Reads ----------

    async def get_shop_items(self, search: str = "") -> list[dict[str, Any]]:
        items: list[dict[str, Any]] = []
        seen_cursors: set[str] = set()
        cursor = ""
        kw = (search or "").strip()
        sq = f"&search={quote(kw, safe='')}" if kw else ""
        max_pages = 200 if kw else 50
        for _ in range(max_pages):
            cursor_qs = f"&cursor={quote(cursor, safe='')}" if cursor else ""
            qs = f"/shop/shop/items?limit=100{sq}{cursor_qs}"
            data = await self._get(qs)
            page_items = data.get("items") or [] if isinstance(data, dict) else []
            items.extend(page_items)
            next_cursor = str(data.get("nextCursor") or "") if isinstance(data, dict) else ""
            has_more = bool(data.get("hasMore")) if isinstance(data, dict) else False
            if not has_more or not next_cursor or next_cursor in seen_cursors:
                break
            cursor = next_cursor
            seen_cursors.add(cursor)
        return [
            {
                "id": r.get("id"),
                "itemName": r.get("item_name") or r.get("itemName") or "",
                "authorName": r.get("author_name") or r.get("authorName") or "",
                "authorUid": r.get("author_uid") or r.get("authorUid") or "",
                "starCode": r.get("star_code") or r.get("starCode") or "",
                "likes": r.get("likes", 0),
                "createdAt": r.get("created_at") or r.get("createdAt") or "",
                "status": r.get("status") or "",
            }
            for r in items
            if isinstance(r, dict)
        ]

    async def get_shop_habitat_items(self) -> list[dict[str, Any]]:
        all_items: list[dict[str, Any]] = []
        for page in range(1, 21):
            data = await self._get(f"/shop/shop/items?limit=100&page={page}&search=&habitat=1")
            if not isinstance(data, dict):
                break
            page_items = data.get("items") or []
            all_items.extend(page_items)
            pg = data.get("pagination") or {}
            total_pages = int(pg.get("totalPages") or 0)
            if not total_pages or page >= total_pages:
                break
        return all_items

    async def get_habitats(self) -> Any:
        return await self._get("/habitats")

    async def _get_all_trade_items(self, path: str, search: str = "") -> list[Any]:
        rows: list[Any] = []
        seen_cursors: set[str] = set()
        cursor = ""
        kw = (search or "").strip()
        sq = f"&search={quote(kw, safe='')}" if kw else ""
        for _ in range(400):
            cursor_qs = f"&cursor={quote(cursor, safe='')}" if cursor else ""
            data = await self._get(f"{path}?limit=100{sq}{cursor_qs}")
            page_rows = data.get("items") or [] if isinstance(data, dict) else []
            rows.extend(page_rows)
            next_cursor = str(data.get("nextCursor") or "") if isinstance(data, dict) else ""
            has_more = bool(data.get("hasMore")) if isinstance(data, dict) else False
            if not has_more or not next_cursor or next_cursor in seen_cursors:
                break
            cursor = next_cursor
            seen_cursors.add(cursor)
        return rows

    async def get_consignment(self, search: str = "") -> list[dict[str, Any]]:
        rows = await self._get_all_trade_items("/shop/consignment/items", search)
        return [
            {
                "id": r.get("id"),
                "itemName": r.get("item_name") or r.get("itemName") or "",
                "price": r.get("price"),
                "count": r.get("item_count") if r.get("item_count") is not None else r.get("count"),
                "authorName": r.get("author_name") or r.get("authorName") or "",
                "starCode": r.get("star_code") or r.get("starCode") or "",
                "createdAt": r.get("created_at") or r.get("createdAt") or "",
            }
            for r in rows
            if isinstance(r, dict)
        ]

    async def get_wanted(self, search: str = "") -> list[dict[str, Any]]:
        rows = await self._get_all_trade_items("/shop/wanted/items", search)
        return [
            {
                "id": r.get("id"),
                "itemName": r.get("item_name") or r.get("itemName") or "",
                "count": r.get("item_count") if r.get("item_count") is not None else r.get("count"),
                "authorName": r.get("author_name") or r.get("authorName") or "",
                "starCode": r.get("star_code") or r.get("starCode") or "",
                "note": r.get("description") or r.get("note") or "",
                "createdAt": r.get("created_at") or r.get("createdAt") or "",
            }
            for r in rows
            if isinstance(r, dict)
        ]

    async def get_featured_flowers(self) -> list[dict[str, Any]]:
        data = await self._get("/featured-flowers?limit=100")
        rows = data.get("items") or [] if isinstance(data, dict) else []
        return [
            {
                "id": r.get("id"),
                "flower": r.get("flower") or "",
                "starCode": r.get("star_code") or r.get("starCode") or "",
                "authorUid": r.get("author_uid") or r.get("authorUid") or "",
                "createdAt": r.get("created_at") or r.get("createdAt") or "",
            }
            for r in rows
            if isinstance(r, dict)
        ]

    async def get_veg_tickets(self) -> list[dict[str, Any]]:
        all_rows: list[dict[str, Any]] = []
        seen_cursors: set[str] = set()
        cursor = ""
        for _ in range(30):
            cursor_qs = f"&cursor={quote(cursor, safe='')}" if cursor else ""
            qs = f"/tickets?type=vegetable_price&limit=100{cursor_qs}"
            data = await self._get(qs)
            rows = (data.get("tickets") or data.get("items") or []) if isinstance(data, dict) else []
            all_rows.extend(rows)
            next_cursor = str(data.get("nextCursor") or "") if isinstance(data, dict) else ""
            has_more = bool(data.get("hasMore")) if isinstance(data, dict) else False
            if not has_more or not next_cursor or next_cursor in seen_cursors:
                break
            cursor = next_cursor
            seen_cursors.add(cursor)
        return [
            {
                "id": r.get("id"),
                "title": r.get("title") or "",
                "content": r.get("content") or "",
                "authorName": r.get("author_name") or r.get("authorName") or "",
                "cropName": r.get("related_name") or r.get("crop_name") or r.get("cropName") or "",
                "price": r.get("related_value") if r.get("related_value") is not None else r.get("price"),
                "starCode": r.get("star_code") or r.get("starCode") or "",
                "cropsData": r.get("crops_data") or r.get("cropsData"),
                "createdAt": r.get("created_at") or r.get("createdAt") or "",
            }
            for r in all_rows
            if isinstance(r, dict)
        ]

    async def get_veg_preset(self) -> list[str]:
        data = await self._get("/admin/vegetable-preset/public")
        if isinstance(data, list):
            return [str(x) for x in data if x]
        if isinstance(data, dict):
            return [str(x) for x in (data.get("items") or []) if x]
        return []

    async def get_activities(self) -> list[dict[str, Any]]:
        data = await self._get("/activities?limit=50")
        rows = data.get("items") or [] if isinstance(data, dict) else []
        out: list[dict[str, Any]] = []
        for r in rows:
            if not isinstance(r, dict):
                continue
            raw_img = r.get("image_url") or r.get("imageUrl")
            out.append(
                {
                    "id": r.get("id"),
                    "title": r.get("title") or "",
                    "link": r.get("link") or "",
                    "linkType": r.get("link_type") or r.get("linkType") or "",
                    "signupTime": r.get("signup_time") or r.get("signupTime") or "",
                    "startTime": r.get("start_time") or r.get("startTime") or "",
                    "endTime": r.get("end_time") or r.get("endTime") or "",
                    "startAt": r.get("start_at") or r.get("startAt") or "",
                    "endAt": r.get("end_at") or r.get("endAt") or "",
                    "phase": r.get("phase") or "",
                    "detail": r.get("detail") or "",
                    "reward": r.get("reward") or "",
                    "organizer": r.get("organizer") or "",
                    "imageUrl": self.img_url(raw_img),
                }
            )
        return out

    async def get_planet_shares(self) -> list[dict[str, Any]]:
        data = await self._get("/planet-share?limit=60")
        rows = data.get("items") or [] if isinstance(data, dict) else []
        return [
            {
                "id": r.get("id"),
                "title": r.get("title") or "",
                "author": r.get("uploaderName") or r.get("author_name") or r.get("author") or "",
                "image": r.get("originalUrl") or r.get("render3d") or "",
                "desc": r.get("description") or "",
            }
            for r in rows
            if isinstance(r, dict)
        ]

    async def get_team_posts(self) -> list[dict[str, Any]]:
        data = await self._get("/team-up?limit=60")
        rows = data.get("items") or [] if isinstance(data, dict) else []
        return [
            {
                "id": r.get("id"),
                "title": r.get("title") or "",
                "game": r.get("game") or "",
                "authorName": r.get("authorName") or r.get("author_name") or "",
                "authorUid": r.get("authorUid") or r.get("author_uid") or "",
                "starCode": r.get("starCode") or r.get("star_code") or "",
                "maxPlayers": r.get("maxPlayers") or r.get("max_players") or 4,
                "memberCount": r.get("memberCount") if r.get("memberCount") is not None else len(r.get("members") or []),
                "members": r.get("members") or [],
                "startAt": r.get("startAt") or r.get("start_at") or "",
            }
            for r in rows
            if isinstance(r, dict)
        ]

    async def get_invites(self) -> dict[str, Any]:
        data = await self._get("/invites")
        if not isinstance(data, dict):
            return {"items": [], "activities": []}
        rows = data.get("items") or []
        return {
            "items": [
                {
                    "id": r.get("id"),
                    "code": str(r.get("code") or "").upper(),
                    "url": r.get("url") or "",
                    "activity": r.get("activity") or "star_gift",
                    "title": r.get("title") or "",
                    "pinned": bool(r.get("pinned") if r.get("pinned") is not None else r.get("isPinned")),
                    "authorName": r.get("authorName") or r.get("author_name") or "",
                }
                for r in rows
                if isinstance(r, dict)
            ],
            "activities": data.get("activities") or [],
        }

    async def ai_qa(self, question: str) -> str:
        if contains_sensitive_credential(question):
            raise ValueError("Blocked sensitive credential from external QA request")
        data = await self._post("/ai-qa/chat", {"question": question, "message": question}, timeout_ms=60000)
        if isinstance(data, dict):
            return str(data.get("answer") or data.get("reply") or data.get("content") or data.get("text") or "")
        return str(data or "")

    # ---------- Writes (using bound gameName / uid / starCode) ----------

    async def publish_shop(self, bind: BindAccount, item_name: str) -> Any:
        return await self._post(
            "/shop/shop/items",
            {
                "starCode": bind.star_code,
                "authorUid": bind.uid,
                "authorName": bind.game_name or bind.nickname or "",
                "itemName": item_name,
            },
        )

    async def publish_consignment(
        self, bind: BindAccount, item_name: str, count: Any = 1, price: Any = None
    ) -> Any:
        payload: dict[str, Any] = {
            "starCode": bind.star_code,
            "authorUid": bind.uid,
            "authorName": bind.game_name or bind.nickname or "",
            "itemName": item_name,
        }
        c_num = _to_number(count)
        p_num = _to_number(price)
        if c_num is not None:
            payload["count"] = int(c_num)
        if p_num is not None:
            payload["price"] = p_num
        return await self._post("/shop/consignment/items", payload)

    async def publish_wanted(self, bind: BindAccount, item_name: str, count: Any = 1) -> Any:
        payload: dict[str, Any] = {
            "starCode": bind.star_code,
            "authorUid": bind.uid,
            "authorName": bind.game_name or bind.nickname or "",
            "itemName": item_name,
        }
        c_num = _to_number(count)
        if c_num is not None:
            payload["count"] = int(c_num)
        return await self._post("/shop/wanted/items", payload)

    async def publish_team(
        self, bind: BindAccount, *, title: str, game: str, max_players: int, start_at: str
    ) -> Any:
        return await self._post(
            "/team-up",
            {
                "title": title,
                "game": game,
                "uid": bind.uid,
                "starCode": bind.star_code,
                "nickname": bind.game_name or bind.nickname or "",
                "maxPlayers": max_players,
                "startAt": start_at,
            },
        )

    async def join_team(self, post_id: str | int, bind: BindAccount) -> Any:
        return await self._post(
            f"/team-up/{quote(str(post_id), safe='')}/join",
            {
                "uid": bind.uid,
                "nickname": bind.game_name or bind.nickname or "",
            },
        )

    async def publish_invite(
        self,
        code: str,
        *,
        activity: str = "star_gift",
        url: str = "",
        bind: BindAccount | None = None,
    ) -> Any:
        return await self._post(
            "/invites",
            {
                "code": code,
                "activity": activity or "star_gift",
                "url": url,
                "author_name": (bind.game_name or bind.nickname) if bind else "",
            },
        )

    async def publish_veg_price(
        self, bind: BindAccount, crops: list[str], prices: list[Any]
    ) -> list[Any]:
        results: list[Any] = []
        for crop, raw_price in zip(crops, prices, strict=False):
            try:
                price_num = int(raw_price)
            except (TypeError, ValueError):
                continue
            if price_num < 0:
                continue
            results.append(
                await self._post(
                    "/tickets",
                    {
                        "type": "vegetable_price",
                        "title": f"{crop} 今日菜价 {price_num}",
                        "content": f"{crop}：{price_num}",
                        "authorName": bind.game_name or bind.nickname or "",
                        "authorUid": bind.uid,
                        "starCode": bind.star_code,
                        "additionalData": {"cropName": crop, "price": price_num},
                    },
                )
            )
        return results

    async def upload_ranking_image(self, image_url: str) -> str | None:
        buf, content_type = await self.http.fetch_bytes(image_url, timeout_ms=20000)
        if not content_type.startswith("image/"):
            if re.search(r"\.png(\?|$)", image_url, re.I):
                content_type = "image/png"
            elif re.search(r"\.webp(\?|$)", image_url, re.I):
                content_type = "image/webp"
            else:
                content_type = "image/jpeg"
        ext = "png" if content_type == "image/png" else ("webp" if content_type == "image/webp" else "jpg")
        res = await self.http.post_multipart_image(
            f"{self.base_url}/rankings/upload-image",
            field_name="image",
            filename=f"ranking.{ext}",
            content=buf,
            content_type=content_type,
        )
        if not res.ok:
            raise RuntimeError(res.error or "图片上传失败")
        data = res.data if isinstance(res.data, dict) else {}
        inner = data.get("data") if isinstance(data.get("data"), dict) else {}
        return inner.get("url") or inner.get("imageUrl") or data.get("url")

    async def submit_ranking(
        self,
        bind: BindAccount,
        *,
        species: str,
        size_cm: float,
        catch_count: int,
        image_url: str | None = None,
        category: str = "鱼类",
    ) -> Any:
        uploaded_url = await self.upload_ranking_image(image_url) if image_url else None
        return await self._post(
            "/tickets",
            {
                "type": "ranking",
                "title": f"{species} - {size_cm}cm",
                "content": f"尺寸 {size_cm}cm ×{catch_count}（UID {bind.uid}）",
                "authorName": bind.game_name or bind.nickname or "",
                "authorUid": bind.uid,
                "starCode": bind.star_code,
                "additionalData": {
                    "itemName": species,
                    "itemCategory": category,
                    "category": category,
                    "sizeValue": float(size_cm),
                    "captureCount": int(catch_count),
                    "imageUrl": uploaded_url,
                },
            },
        )
