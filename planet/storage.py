"""Atomic JSON persistence, TTL caching, rate limiting, audit logging, and secret redaction."""

from __future__ import annotations

import json
import logging
import os
import re
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

logger = logging.getLogger("astrbot_plugin_planet")

_SECRET_KV_RE = re.compile(
    r"(?i)\b(cookie_token_v2|cookie_token|ltoken_v2|ltoken|stoken_v2|stoken|"
    r"account_mid_v2|ltmid_v2|mid|cookie|authorization)\s*([=:])\s*([^;\s,'\"\n]+)"
)
_BEARER_RE = re.compile(r"(?i)(Bearer\s+)([A-Za-z0-9._~+/=-]+)")


def redact_secrets(text: str) -> str:
    """Redact cookies, tokens, and authorization secrets from logs/error strings."""
    if not text:
        return ""
    masked = _BEARER_RE.sub(r"\1[REDACTED]", str(text))
    masked = _SECRET_KV_RE.sub(r"\1\2[REDACTED]", masked)
    return masked


def safe_cache_key(key: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]", "_", str(key))


@dataclass
class CacheEnvelope:
    cached_at_ms: int
    fetched_at: str
    data: Any


class JsonStoreReadError(OSError):
    """Raised when an existing JSON file cannot be read or parsed."""


class JsonStore:
    """File-backed atomic JSON store scoped under the plugin data directory."""

    def __init__(self, base_dir: Path) -> None:
        self.base_dir = Path(base_dir)
        self.base_dir.mkdir(parents=True, exist_ok=True)

    def resolve(self, relative_path: str | Path) -> Path:
        p = Path(relative_path)
        if p.is_absolute():
            return p
        return self.base_dir / p

    def read_json_strict(self, relative_path: str | Path, fallback: Any = None) -> Any:
        """Read JSON strictly: return `fallback` only if missing; raise JsonStoreReadError on read/parse failure."""
        full_path = self.resolve(relative_path)
        try:
            raw = full_path.read_text(encoding="utf-8")
        except FileNotFoundError:
            return fallback
        except (OSError, UnicodeDecodeError) as exc:
            raise JsonStoreReadError(f"Failed to read JSON {relative_path}: {exc}") from exc

        if not raw.strip():
            raise JsonStoreReadError(f"Empty or truncated JSON file {relative_path}")

        try:
            return json.loads(raw)
        except (json.JSONDecodeError, ValueError) as exc:
            raise JsonStoreReadError(f"Corrupt JSON file {relative_path}: {exc}") from exc

    def read_json(self, relative_path: str | Path, fallback: Any = None) -> Any:
        try:
            return self.read_json_strict(relative_path, fallback)
        except Exception:
            return fallback

    def write_json(
        self,
        relative_path: str | Path,
        data: Any,
        *,
        mode: int | None = None,
    ) -> bool:
        full_path = self.resolve(relative_path)
        tmp_path: Path | None = None
        try:
            full_path.parent.mkdir(parents=True, exist_ok=True)
            tmp_path = full_path.with_name(f"{full_path.name}.{os.getpid()}.{uuid.uuid4().hex[:8]}.tmp")
            payload = json.dumps(data, ensure_ascii=False, indent=2)
            if mode is not None:
                fd = os.open(tmp_path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
                try:
                    os.write(fd, payload.encode("utf-8"))
                finally:
                    os.close(fd)
            else:
                tmp_path.write_text(payload, encoding="utf-8")
            os.replace(tmp_path, full_path)
            if mode is not None:
                try:
                    os.chmod(full_path, mode)
                except OSError:
                    pass
            return True
        except Exception as exc:
            logger.error("Failed to write JSON %s: %s", relative_path, redact_secrets(str(exc)))
            if tmp_path and tmp_path.exists():
                try:
                    tmp_path.unlink()
                except OSError:
                    pass
            return False

    def read_cache(
        self,
        source_id: str,
        key: str,
        max_age_sec: int = 0,
        *,
        now_ms: int | None = None,
    ) -> CacheEnvelope | None:
        raw = self.read_json(f"cache/{safe_cache_key(source_id)}/{safe_cache_key(key)}.json", None)
        if not isinstance(raw, dict):
            return None
        cached_at = raw.get("cachedAt")
        if not isinstance(cached_at, (int, float)):
            return None
        current_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        if max_age_sec > 0 and (current_ms - cached_at) > max_age_sec * 1000:
            return None
        return CacheEnvelope(
            cached_at_ms=int(cached_at),
            fetched_at=str(raw.get("fetchedAt") or ""),
            data=raw.get("data"),
        )

    def write_cache(
        self,
        source_id: str,
        key: str,
        data: Any,
        *,
        now_ms: int | None = None,
    ) -> bool:
        current_ms = now_ms if now_ms is not None else int(time.time() * 1000)
        env = {
            "cachedAt": current_ms,
            "fetchedAt": datetime.now(timezone.utc).isoformat(),
            "data": data,
        }
        return self.write_json(f"cache/{safe_cache_key(source_id)}/{safe_cache_key(key)}.json", env)

    def append_audit_log(
        self,
        *,
        action: str,
        domain: str,
        actor_qq: str,
        detail: str,
        group_id: str = "",
    ) -> None:
        logs = self.read_json("audit.log.json", [])
        if not isinstance(logs, list):
            logs = []
        logs.insert(
            0,
            {
                "action": action,
                "domain": domain,
                "actorQq": str(actor_qq),
                "groupId": str(group_id) if group_id else "",
                "detail": redact_secrets(detail),
                "createdAt": datetime.now(timezone.utc).isoformat(),
            },
        )
        del logs[500:]
        self.write_json("audit.log.json", logs)


class CooldownTracker:
    """In-memory two-tier rate limiter (per-user + per-group)."""

    def __init__(self) -> None:
        self._buckets: dict[str, float] = {}

    def check(
        self,
        scope: str,
        user_id: str,
        group_id: str = "",
        cooldown_sec: int = 15,
        *,
        now: float | None = None,
    ) -> tuple[bool, int]:
        if cooldown_sec <= 0:
            return True, 0
        current = time.monotonic() if now is None else now
        user_key = f"{scope}:u:{user_id}"
        last_user = self._buckets.get(user_key)
        if last_user is not None:
            diff = current - last_user
            if diff < cooldown_sec:
                return False, max(1, int(cooldown_sec - diff + 0.999))
        if group_id:
            group_key = f"{scope}:g:{group_id}"
            last_group = self._buckets.get(group_key)
            group_cd = max(2, cooldown_sec // 3)
            if last_group is not None:
                diff = current - last_group
                if diff < group_cd:
                    return False, max(1, int(group_cd - diff + 0.999))
        return True, 0

    def touch(
        self,
        scope: str,
        user_id: str,
        group_id: str = "",
        *,
        now: float | None = None,
    ) -> None:
        current = time.monotonic() if now is None else now
        self._buckets[f"{scope}:u:{user_id}"] = current
        if group_id:
            self._buckets[f"{scope}:g:{group_id}"] = current

    def clear(self) -> None:
        self._buckets.clear()
