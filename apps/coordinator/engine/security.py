"""Scoped application credentials, rate limiting, and secret redaction."""

from collections import deque
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import secrets
import time


VALID_SCOPES = frozenset({"jobs:read", "jobs:write", "resources:read", "admin"})


def hash_token(raw_token: str) -> str:
    return hashlib.sha256(raw_token.encode("utf-8")).hexdigest()


def parse_iso_utc(value: str) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("Invalid ISO-8601 timestamp")
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    dt = datetime.fromisoformat(text)
    if dt.tzinfo is None:
        raise ValueError("Timestamp must include timezone offset")
    return dt.astimezone(timezone.utc)


@dataclass
class TokenInfo:
    token_id: str
    name: str
    scopes: frozenset[str]
    rate_limit_per_min: int
    created_at: str
    expires_at: str | None = None
    revoked_at: str | None = None
    last_used_at: str | None = None


class TokenManager:
    """Manages scoped developer API tokens backed by JobStore or memory."""

    def __init__(self, store=None):
        self._store = store
        self._memory: dict[str, tuple[str, TokenInfo]] = {}

    def create_token(
        self,
        name: str,
        *,
        scopes: list[str] | tuple[str, ...] = ("jobs:read", "jobs:write", "resources:read"),
        rate_limit_per_min: int = 120,
        expires_at: str | None = None,
    ) -> tuple[str, TokenInfo]:
        clean_name = (name or "").strip()
        if not clean_name or len(clean_name) > 80:
            raise ValueError("Token name must be 1..80 characters")
        scope_set = frozenset(scopes)
        if not scope_set or not scope_set.issubset(VALID_SCOPES):
            raise ValueError("Invalid token scope")
        if type(rate_limit_per_min) is not int or not 1 <= rate_limit_per_min <= 10000:
            raise ValueError("rate_limit_per_min must be 1..10000")
        normalized_expires = parse_iso_utc(expires_at).isoformat() if expires_at is not None else None
        token_id = secrets.token_hex(8)
        raw_secret = "swm_" + secrets.token_urlsafe(24)
        digest = hash_token(raw_secret)
        created_at = datetime.now(timezone.utc).isoformat()
        info = TokenInfo(
            token_id=token_id,
            name=clean_name,
            scopes=scope_set,
            rate_limit_per_min=rate_limit_per_min,
            created_at=created_at,
            expires_at=normalized_expires,
        )
        if self._store is not None:
            self._store.save_api_token(
                token_id=token_id,
                name=clean_name,
                token_hash=digest,
                scopes=sorted(scope_set),
                rate_limit_per_min=rate_limit_per_min,
                created_at=created_at,
                expires_at=normalized_expires,
            )
        else:
            self._memory[token_id] = (digest, info)
        return raw_secret, info

    def _resolve_token(self, raw_token: str, required_scope: str | None = None) -> tuple[TokenInfo, datetime] | None:
        if not raw_token or not isinstance(raw_token, str):
            return None
        digest = hash_token(raw_token)
        now_dt = datetime.now(timezone.utc)
        matched: TokenInfo | None = None
        if self._store is not None:
            row = self._store.find_api_token(digest)
            if row is not None:
                matched = TokenInfo(
                    token_id=row["id"],
                    name=row["name"],
                    scopes=frozenset(row["scopes"]),
                    rate_limit_per_min=row["rate_limit_per_min"],
                    created_at=row["created_at"],
                    expires_at=row["expires_at"],
                    revoked_at=row["revoked_at"],
                    last_used_at=row["last_used_at"],
                )
        else:
            for stored_hash, info in self._memory.values():
                if secrets.compare_digest(stored_hash, digest):
                    matched = info
                    break
        if matched is None or matched.revoked_at is not None:
            return None
        if matched.expires_at is not None:
            try:
                if parse_iso_utc(matched.expires_at) <= now_dt:
                    return None
            except ValueError:
                return None
        if required_scope is not None and "admin" not in matched.scopes and required_scope not in matched.scopes:
            return None
        return matched, now_dt

    def check_token(self, raw_token: str, required_scope: str | None = None) -> TokenInfo | None:
        resolved = self._resolve_token(raw_token, required_scope=required_scope)
        return resolved[0] if resolved is not None else None

    def authenticate(self, raw_token: str, required_scope: str | None = None) -> TokenInfo | None:
        resolved = self._resolve_token(raw_token, required_scope=required_scope)
        if resolved is None:
            return None
        matched, now_dt = resolved
        now_iso = now_dt.isoformat()
        if self._store is not None:
            self._store.touch_api_token(matched.token_id, now_iso)
        else:
            matched.last_used_at = now_iso
        return matched

    def list_tokens(self) -> list[dict]:
        if self._store is not None:
            rows = self._store.list_api_tokens()
            return [
                {
                    "token_id": row["id"],
                    "name": row["name"],
                    "scopes": row["scopes"],
                    "rate_limit_per_min": row["rate_limit_per_min"],
                    "created_at": row["created_at"],
                    "expires_at": row["expires_at"],
                    "revoked_at": row["revoked_at"],
                    "last_used_at": row["last_used_at"],
                }
                for row in rows
            ]
        return [
            {
                "token_id": info.token_id,
                "name": info.name,
                "scopes": sorted(info.scopes),
                "rate_limit_per_min": info.rate_limit_per_min,
                "created_at": info.created_at,
                "expires_at": info.expires_at,
                "revoked_at": info.revoked_at,
                "last_used_at": info.last_used_at,
            }
            for _, info in self._memory.values()
        ]

    def revoke_token(self, token_id: str) -> bool:
        now_iso = datetime.now(timezone.utc).isoformat()
        if self._store is not None:
            return self._store.revoke_api_token(token_id, now_iso)
        entry = self._memory.get(token_id)
        if entry is None or entry[1].revoked_at is not None:
            return False
        entry[1].revoked_at = now_iso
        return True


class SlidingWindowRateLimiter:
    """In-memory per-key sliding-window rate limiter."""

    def __init__(self, *, clock=time.monotonic):
        self._clock = clock
        self._buckets: dict[str, deque[float]] = {}

    def allow(self, key: str, limit: int, window_s: float = 60.0) -> tuple[bool, int]:
        now = self._clock()
        bucket = self._buckets.setdefault(key, deque())
        cutoff = now - window_s
        while bucket and bucket[0] <= cutoff:
            bucket.popleft()
        if len(bucket) >= limit:
            retry_after = max(1, int(bucket[0] + window_s - now) + 1)
            return False, retry_after
        bucket.append(now)
        return True, 0


def redact_secrets(text: str, secrets_provider) -> str:
    """Replace any active secret values with [REDACTED]."""
    out = text
    for secret in secrets_provider():
        if secret and len(secret) >= 6 and secret in out:
            out = out.replace(secret, "[REDACTED]")
    return out
