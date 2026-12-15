"""State backends for LoopBuster.

MemoryBackend — default in-process storage (no dependencies).
RedisBackend — async Redis storage (``pip install loopbuster[redis]``).
SyncRedisBackend — synchronous Redis storage safe to call from ``LoopBuster.check``.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

logger = logging.getLogger("loopbuster")

_MAX_ENTRY_BYTES = 256 * 1024
_SESSION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


class StateBackend:
    """Async storage for per-session action history and metadata."""

    async def get_history(self, session_id: str) -> list[dict[str, Any]]:
        raise NotImplementedError

    async def append_history(self, session_id: str, entry: dict[str, Any]) -> None:
        raise NotImplementedError

    async def get_metadata(self, session_id: str) -> dict[str, Any]:
        raise NotImplementedError

    async def set_metadata(self, session_id: str, metadata: dict[str, Any]) -> None:
        raise NotImplementedError

    async def list_sessions(self) -> list[str]:
        raise NotImplementedError

    async def aclose(self) -> None:
        return None


class MemoryBackend(StateBackend):
    """In-memory state backend (default, no dependencies)."""

    def __init__(self) -> None:
        self._histories: dict[str, list[dict[str, Any]]] = {}
        self._metadata: dict[str, dict[str, Any]] = {}

    async def get_history(self, session_id: str) -> list[dict[str, Any]]:
        _require_session_id(session_id)
        return list(self._histories.get(session_id, []))

    async def append_history(self, session_id: str, entry: dict[str, Any]) -> None:
        _require_session_id(session_id)
        stored = _json_entry(entry)
        self._histories.setdefault(session_id, []).append(stored)

    async def get_metadata(self, session_id: str) -> dict[str, Any]:
        _require_session_id(session_id)
        return dict(self._metadata.get(session_id, {}))

    async def set_metadata(self, session_id: str, metadata: dict[str, Any]) -> None:
        _require_session_id(session_id)
        if not isinstance(metadata, dict):
            raise TypeError("metadata must be a dict")
        self._metadata[session_id] = _json_entry(metadata)

    async def list_sessions(self) -> list[str]:
        return sorted(set(self._histories) | set(self._metadata))


class RedisBackend(StateBackend):
    """Async Redis-backed history.

    Requires ``pip install loopbuster[redis]``. Pass ``client`` to inject a
    test double; otherwise a ``redis.asyncio`` client is created from ``redis_url``.
    """

    def __init__(
        self,
        redis_url: str = "redis://localhost",
        prefix: str = "loopbuster:",
        client: Any = None,
    ) -> None:
        if client is not None:
            self.redis = client
        else:
            try:
                from redis.asyncio import Redis as AsyncRedis
            except ImportError as exc:
                raise ImportError(
                    "redis is required for RedisBackend. "
                    "Install it with: pip install 'loopbuster[redis]'"
                ) from exc
            self.redis = AsyncRedis.from_url(redis_url, decode_responses=True)
        self.prefix = prefix

    def _hist_key(self, session_id: str) -> str:
        _require_session_id(session_id)
        return f"{self.prefix}hist:{session_id}"

    def _meta_key(self, session_id: str) -> str:
        _require_session_id(session_id)
        return f"{self.prefix}meta:{session_id}"

    async def get_history(self, session_id: str) -> list[dict[str, Any]]:
        data = await self.redis.lrange(self._hist_key(session_id), 0, -1)
        return _decode_entries(data)

    async def append_history(self, session_id: str, entry: dict[str, Any]) -> None:
        payload = json.dumps(_json_entry(entry), separators=(",", ":"))
        key = self._hist_key(session_id)
        await self.redis.rpush(key, payload)
        await self.redis.expire(key, 86400)

    async def get_metadata(self, session_id: str) -> dict[str, Any]:
        data = await self.redis.get(self._meta_key(session_id))
        if not data:
            return {}
        decoded = _loads_object(data)
        return decoded or {}

    async def set_metadata(self, session_id: str, metadata: dict[str, Any]) -> None:
        if not isinstance(metadata, dict):
            raise TypeError("metadata must be a dict")
        payload = json.dumps(_json_entry(metadata), separators=(",", ":"))
        await self.redis.set(self._meta_key(session_id), payload, ex=86400)

    async def list_sessions(self) -> list[str]:
        prefix = f"{self.prefix}hist:"
        found: list[str] = []
        async for key in self.redis.scan_iter(match=f"{prefix}*", count=200):
            text = key.decode() if isinstance(key, bytes) else str(key)
            if text.startswith(prefix):
                found.append(text[len(prefix) :])
        return sorted(set(found))

    async def aclose(self) -> None:
        close = getattr(self.redis, "aclose", None) or getattr(self.redis, "close", None)
        if close is None:
            return
        result = close()
        if hasattr(result, "__await__"):
            await result


# Name used by earlier revisions. Same async client.
AsyncRedisBackend = RedisBackend


class SyncRedisBackend:
    """Synchronous Redis backend for ``LoopBuster(backend=...)``.

    ``check()`` does not run inside an event loop, so the async client is the
    wrong tool for the engine. Key layout matches ``RedisBackend``.
    """

    def __init__(
        self,
        redis_url: str = "redis://localhost",
        prefix: str = "loopbuster:",
        client: Any = None,
    ) -> None:
        if client is not None:
            self.redis = client
        else:
            try:
                import redis
            except ImportError as exc:
                raise ImportError(
                    "redis is required for SyncRedisBackend. "
                    "Install it with: pip install 'loopbuster[redis]'"
                ) from exc
            self.redis = redis.Redis.from_url(redis_url, decode_responses=True)
        self.prefix = prefix

    def _hist_key(self, session_id: str) -> str:
        _require_session_id(session_id)
        return f"{self.prefix}hist:{session_id}"

    def _meta_key(self, session_id: str) -> str:
        _require_session_id(session_id)
        return f"{self.prefix}meta:{session_id}"

    def get_history(self, session_id: str) -> list[dict[str, Any]]:
        data = self.redis.lrange(self._hist_key(session_id), 0, -1)
        return _decode_entries(data)

    def append_history(self, session_id: str, entry: dict[str, Any]) -> None:
        payload = json.dumps(_json_entry(entry), separators=(",", ":"))
        key = self._hist_key(session_id)
        self.redis.rpush(key, payload)
        self.redis.expire(key, 86400)

    def get_metadata(self, session_id: str) -> dict[str, Any]:
        data = self.redis.get(self._meta_key(session_id))
        if not data:
            return {}
        return _loads_object(data) or {}

    def set_metadata(self, session_id: str, metadata: dict[str, Any]) -> None:
        if not isinstance(metadata, dict):
            raise TypeError("metadata must be a dict")
        payload = json.dumps(_json_entry(metadata), separators=(",", ":"))
        self.redis.set(self._meta_key(session_id), payload, ex=86400)

    def list_sessions(self) -> list[str]:
        prefix = f"{self.prefix}hist:"
        found: list[str] = []
        for key in self.redis.scan_iter(match=f"{prefix}*", count=200):
            text = key.decode() if isinstance(key, bytes) else str(key)
            if text.startswith(prefix):
                found.append(text[len(prefix) :])
        return sorted(set(found))

    def close(self) -> None:
        close = getattr(self.redis, "close", None)
        if close is not None:
            close()


def _require_session_id(session_id: str) -> None:
    if not isinstance(session_id, str) or _SESSION_RE.fullmatch(session_id) is None:
        raise ValueError(
            "session_id must be 1-128 characters of letters, digits, '_', '.', or '-'"
        )


def _json_entry(entry: dict[str, Any]) -> dict[str, Any]:
    if not isinstance(entry, dict):
        raise TypeError("history entry must be a dict")
    try:
        payload = json.dumps(entry, default=str, separators=(",", ":"))
    except (TypeError, ValueError) as exc:
        raise ValueError("history entry is not JSON serializable") from exc
    if len(payload.encode("utf-8")) > _MAX_ENTRY_BYTES:
        raise ValueError(f"history entry exceeds {_MAX_ENTRY_BYTES} bytes")
    loaded = json.loads(payload)
    if not isinstance(loaded, dict):
        raise ValueError("history entry must serialize to a JSON object")
    return loaded


def _loads_object(raw: Any) -> dict[str, Any] | None:
    if isinstance(raw, bytes):
        if len(raw) > _MAX_ENTRY_BYTES:
            logger.warning("dropping oversized redis payload (%s bytes)", len(raw))
            return None
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            logger.warning("dropping non-utf8 redis payload")
            return None
    else:
        text = str(raw)
        if len(text.encode("utf-8")) > _MAX_ENTRY_BYTES:
            logger.warning("dropping oversized redis payload")
            return None
    try:
        value = json.loads(text)
    except json.JSONDecodeError:
        logger.warning("dropping malformed redis JSON payload")
        return None
    if not isinstance(value, dict):
        return None
    return value


def _decode_entries(data: Any) -> list[dict[str, Any]]:
    if not data:
        return []
    entries: list[dict[str, Any]] = []
    for item in data:
        decoded = _loads_object(item)
        if decoded is not None:
            entries.append(decoded)
    return entries
