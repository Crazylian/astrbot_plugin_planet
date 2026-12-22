"""Local account binding store (game name + UID + star code) and secure Miyoushe cookie store."""

from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone
from typing import Any

from ..models.types import BindAccount, MysBindData, utc_now_iso
from ..storage import JsonStore

BIND_STORE_FILE = "bind.json"
MYS_CREDENTIAL_FILE = "mys_credentials.json"


def _account_from_raw(raw: dict[str, Any]) -> BindAccount:
    """Read a stored binding without aliasing an empty game name to nickname."""
    return BindAccount(
        game_name=str(raw.get("gameName") or raw.get("game_name") or "").strip(),
        uid=str(raw.get("uid") or "").strip(),
        star_code=str(raw.get("starCode") or raw.get("star_code") or "").strip().upper(),
        nickname=str(raw.get("nickname") or ""),
        region=str(raw.get("region") or ""),
        region_name=str(raw.get("regionName") or raw.get("region_name") or ""),
        level=int(raw.get("level") or 0),
        bound_at=str(raw.get("boundAt") or raw.get("bound_at") or utc_now_iso()),
        updated_at=str(raw.get("updatedAt") or raw.get("updated_at") or utc_now_iso()),
    )


def _account_label(game_name: str, uid: str) -> str:
    name = str(game_name or "").strip()
    return f"{name} · UID {uid}" if name else f"UID {uid}"


class AccountService:
    """Manages per-user local Petit Planet bindings and isolated 0600 Miyoushe cookies."""

    def __init__(self, store: JsonStore) -> None:
        self.store = store

    def _load_bind_raw(self) -> dict[str, Any]:
        raw = self.store.read_json(BIND_STORE_FILE, {})
        if not isinstance(raw, dict):
            return {}
        out: dict[str, Any] = {}
        for qq, entry in raw.items():
            if not isinstance(entry, dict):
                continue
            if isinstance(entry.get("bindings"), dict):
                out[str(qq)] = entry
                continue
            uid = str(entry.get("uid") or "").strip()
            star_code = str(entry.get("starCode") or "").strip()
            if not uid and not star_code:
                continue
            key = uid or f"star_{star_code.upper()}"
            now = datetime.now(timezone.utc).isoformat()
            out[str(qq)] = {
                "active": key,
                "bindings": {
                    key: {
                        "gameName": entry.get("gameName") or "",
                        "uid": uid,
                        "starCode": star_code.upper(),
                        "nickname": entry.get("nickname") or "",
                        "boundAt": entry.get("boundAt") or now,
                        "updatedAt": entry.get("updatedAt") or now,
                    }
                },
            }
        return out

    def _save_bind_raw(self, data: dict[str, Any]) -> bool:
        return self.store.write_json(BIND_STORE_FILE, data)

    def _load_mys_raw(self) -> dict[str, Any]:
        raw = self.store.read_json(MYS_CREDENTIAL_FILE, {})
        return raw if isinstance(raw, dict) else {}

    def _save_mys_raw(self, data: dict[str, Any]) -> bool:
        return self.store.write_json(MYS_CREDENTIAL_FILE, data, mode=0o600)

    def get_entry(self, user_id: str) -> dict[str, Any] | None:
        return self._load_bind_raw().get(str(user_id))

    def get_active(self, user_id: str) -> BindAccount | None:
        entry = self.get_entry(user_id)
        if not entry:
            return None
        active_uid = str(entry.get("active") or "")
        bindings = entry.get("bindings") or {}
        raw = bindings.get(active_uid)
        if not isinstance(raw, dict):
            return None
        return _account_from_raw(raw)

    def list_bindings(self, user_id: str) -> tuple[str, list[BindAccount]]:
        entry = self.get_entry(user_id)
        if not entry:
            return "", []
        active_uid = str(entry.get("active") or "")
        bindings = entry.get("bindings") or {}
        accounts = [
            _account_from_raw(v)
            for v in bindings.values()
            if isinstance(v, dict)
        ]
        return active_uid, accounts

    def upsert_binding(
        self,
        user_id: str,
        *,
        game_name: str,
        uid: str,
        star_code: str = "",
        nickname: str = "",
        region: str = "",
        region_name: str = "",
        level: int = 0,
        set_active: bool = True,
    ) -> tuple[BindAccount, int, bool]:
        """Bind or update a local account. Returns (account, total_count, existed)."""
        key = str(user_id)
        uid_str = str(uid).strip()
        data = self._load_bind_raw()
        entry = data.get(key) or {"active": uid_str, "bindings": {}}
        bindings = entry.setdefault("bindings", {})
        prev = bindings.get(uid_str)
        existed = isinstance(prev, dict)
        prev_game_name = (
            str(prev.get("gameName") or prev.get("game_name") or "").strip()
            if existed
            else ""
        )
        now = datetime.now(timezone.utc).isoformat()
        account = BindAccount(
            game_name=str(game_name or "").strip() or prev_game_name,
            uid=uid_str,
            star_code=str(star_code or (prev.get("starCode") if existed else "")).strip().upper(),
            nickname=str(nickname or "").strip() or (str(prev.get("nickname") or "") if existed else ""),
            region=region or (str(prev.get("region") or "") if existed else ""),
            region_name=region_name or (str(prev.get("regionName") or "") if existed else ""),
            level=level if level else (int(prev.get("level") or 0) if existed else 0),
            bound_at=str(prev.get("boundAt") or now) if existed else now,
            updated_at=now,
        )
        bindings[uid_str] = account.to_dict()
        if set_active or not entry.get("active"):
            entry["active"] = uid_str
        data[key] = entry
        self._save_bind_raw(data)
        return account, len(bindings), existed

    @staticmethod
    def with_publish_identity(account: BindAccount, *, current_name: str = "") -> BindAccount:
        """Resolve publisher name: gameName -> saved nickname -> current card/QQ nick -> UID."""
        saved_nickname = str(account.nickname or "").strip()
        current = str(current_name or "").strip()
        nickname = saved_nickname or current
        game_name = str(account.game_name or "").strip() or nickname or f"UID {account.uid}"
        return replace(account, game_name=game_name, nickname=nickname)

    def switch_active(self, user_id: str, uid: str) -> tuple[bool, str, BindAccount | None]:
        key = str(user_id)
        uid_str = str(uid).strip()
        data = self._load_bind_raw()
        entry = data.get(key)
        bindings = (entry or {}).get("bindings") or {}
        if uid_str not in bindings:
            if not bindings:
                return False, "你还没有绑定任何账号，请先发送：p绑定 [游戏名] <UID> <星空码>", None
            return False, f"你未绑定 UID {uid_str}。已绑定：{'、'.join(bindings.keys())}", None
        entry["active"] = uid_str
        data[key] = entry
        self._save_bind_raw(data)
        acc = _account_from_raw(bindings[uid_str])
        return True, f"已切换到「{_account_label(acc.game_name, acc.uid)}」，星空码 {acc.star_code or '未填'}。", acc

    def unbind(self, user_id: str, uid: str | None = None) -> tuple[bool, str]:
        key = str(user_id)
        data = self._load_bind_raw()
        entry = data.get(key)
        bindings = (entry or {}).get("bindings") or {}
        if not bindings:
            return False, "你当前没有绑定任何账号，无需解绑。"
        target = str(uid).strip() if uid else str(entry.get("active") or "")
        if target not in bindings:
            return False, f"未找到 UID {target} 的绑定，已绑定：{'、'.join(bindings.keys())}"
        removed = _account_from_raw(bindings.pop(target))
        remain = list(bindings.keys())
        if remain:
            if entry.get("active") == target:
                entry["active"] = remain[0]
            data[key] = entry
        else:
            data.pop(key, None)
        self._save_bind_raw(data)
        tail = f"当前账号：{remain[0]}" if remain else "已无绑定账号。"
        return True, f"已解绑「{_account_label(removed.game_name, removed.uid)}」。{tail}"

    # ---------- Secure Miyoushe cookie storage (isolated 0600 file) ----------

    def get_mys_bind(self, user_id: str) -> MysBindData | None:
        raw = self._load_mys_raw().get(str(user_id))
        if not isinstance(raw, dict):
            return None
        return MysBindData.from_dict(raw)

    def set_mys_bind(
        self,
        user_id: str,
        *,
        cookie: str,
        mys_uid: str,
        region: str = "",
        level: int | None = None,
        device_id: str = "",
    ) -> MysBindData:
        key = str(user_id)
        data = self._load_mys_raw()
        prev = data.get(key) if isinstance(data.get(key), dict) else {}
        item = MysBindData(
            cookie=cookie,
            mys_uid=mys_uid,
            region=region or str(prev.get("region") or ""),
            level=level if level is not None else prev.get("level"),
            device_id=device_id or str(prev.get("deviceId") or ""),
            updated_at=datetime.now(timezone.utc).isoformat(),
        )
        data[key] = item.to_dict()
        self._save_mys_raw(data)
        return item

    def clear_mys_bind(self, user_id: str) -> bool:
        key = str(user_id)
        data = self._load_mys_raw()
        if key not in data:
            return False
        data.pop(key, None)
        self._save_mys_raw(data)
        return True

    def get_used_cdkeys(self, game_uid: str) -> set[str]:
        if not game_uid:
            return set()
        raw = self.store.read_json("mys_used_cdkeys.json", {})
        if not isinstance(raw, dict):
            return set()
        items = raw.get(str(game_uid))
        if not isinstance(items, list):
            return set()
        return {str(c).strip().upper() for c in items if str(c).strip()}

    def save_used_cdkeys(self, game_uid: str, codes: set[str]) -> None:
        if not game_uid:
            return
        raw = self.store.read_json("mys_used_cdkeys.json", {})
        if not isinstance(raw, dict):
            raw = {}
        raw[str(game_uid)] = sorted({c.strip().upper() for c in codes if c.strip()})
        self.store.write_json("mys_used_cdkeys.json", raw)
