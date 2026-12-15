"""Dashboard API.

Reads the in-process session registry, so ``LoopBuster.start_dashboard()``
shows the sessions in this process without Redis. When ``REDIS_URL`` is set,
histories written through ``SyncRedisBackend`` / ``RedisBackend`` are merged in.

The server binds to loopback unless the caller passes another host. There is
no authentication; do not expose it on an open network.
"""

from __future__ import annotations

import logging
import os
from pathlib import Path
from typing import Any, Optional

from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse

from loopbuster.registry import snapshot

logger = logging.getLogger("loopbuster.api")

app = FastAPI(title="LoopBuster Dashboard API", version="0.3.0")

_default_origins = "http://127.0.0.1:8080,http://localhost:8080,http://127.0.0.1:8000,http://localhost:8000"
_origins = [
    item.strip()
    for item in os.environ.get("LOOPBUSTER_CORS_ORIGINS", _default_origins).split(",")
    if item.strip()
]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_origins,
    allow_credentials=False,
    allow_methods=["GET"],
    allow_headers=["*"],
)

def _dashboard_file() -> Path:
    packaged = Path(__file__).resolve().parent.parent / "dashboard" / "index.html"
    if packaged.is_file():
        return packaged
    return Path(__file__).resolve().parents[3] / "dashboard" / "index.html"


_DASHBOARD = _dashboard_file()


def _redis_backend() -> Any:
    url = os.environ.get("REDIS_URL")
    if not url:
        return None
    try:
        from loopbuster.backends import RedisBackend
    except ImportError as exc:
        raise HTTPException(
            status_code=503,
            detail="REDIS_URL is set but redis is not installed",
        ) from exc
    try:
        return RedisBackend(redis_url=url)
    except ImportError as exc:
        raise HTTPException(status_code=503, detail=str(exc)) from exc


async def _optional_redis(backend: Any = Depends(_redis_backend)) -> Any:
    return backend


@app.get("/")
async def dashboard_page() -> FileResponse:
    if not _DASHBOARD.is_file():
        raise HTTPException(status_code=404, detail="dashboard assets are not installed")
    return FileResponse(_DASHBOARD)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/api/stats")
async def get_stats(backend: Any = Depends(_optional_redis)) -> dict[str, Any]:
    data = snapshot()
    data["redis_sessions"] = 0
    if backend is not None:
        try:
            data["redis_sessions"] = len(await backend.list_sessions())
        except Exception:
            logger.warning("redis stats read failed", exc_info=True)
        finally:
            await backend.aclose()
    return data


@app.get("/api/logs")
async def get_logs(
    backend: Any = Depends(_optional_redis),
    limit: int = Query(50, ge=1, le=500),
    session_id: Optional[str] = Query(None),
) -> list[dict[str, Any]]:
    if session_id is not None and not session_id.replace("_", "").replace("-", "").replace(".", "").isalnum():
        raise HTTPException(status_code=400, detail="invalid session_id")

    logs = snapshot()["logs"]
    if session_id is not None:
        logs = [item for item in logs if item.get("session_id") == session_id]

    if backend is not None:
        try:
            logs.extend(await _redis_logs(backend, limit=limit, session_id=session_id))
        except HTTPException:
            raise
        except Exception:
            logger.warning("redis log read failed", exc_info=True)
        finally:
            await backend.aclose()

    logs.sort(key=lambda item: item.get("timestamp") or "", reverse=True)
    return logs[:limit]


async def _redis_logs(backend: Any, *, limit: int, session_id: Optional[str]) -> list[dict[str, Any]]:
    if session_id is not None:
        sessions = [session_id]
    else:
        sessions = await backend.list_sessions()
    logs: list[dict[str, Any]] = []
    for sid in sessions[:50]:
        try:
            history = await backend.get_history(sid)
        except Exception:
            logger.warning("skipping redis session %s", sid, exc_info=True)
            continue
        for entry in history[-limit:]:
            if not isinstance(entry, dict):
                continue
            item = dict(entry)
            item.setdefault("session_id", sid)
            item.setdefault("agent", sid[:8])
            item.setdefault("status", "pass")
            item.setdefault("reason", item.get("reason") or "")
            item.setdefault("prompt", item.get("tool") or "")
            logs.append(item)
    return logs
