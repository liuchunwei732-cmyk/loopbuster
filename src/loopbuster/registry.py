"""In-process session registry for the local dashboard.

LoopBuster publishes a bounded snapshot here on every check. The dashboard
API reads it. Nothing in this module opens a network port or a database.
"""

from __future__ import annotations

import threading
import time
from collections import deque
from typing import Any


_MAX_SESSIONS = 64
_MAX_EVENTS = 100

_lock = threading.Lock()
_sessions: dict[str, dict[str, Any]] = {}
_order: deque[str] = deque()


def reset_registry() -> None:
    """Drop every published session. Used by tests."""
    with _lock:
        _sessions.clear()
        _order.clear()


def publish(
    session_id: str,
    event: dict[str, Any],
    *,
    spent_usd: float = 0.0,
    tripped: str | None = None,
    cost_overrun: bool = False,
    count_action: bool = True,
) -> None:
    """Record one action for ``session_id``.

    ``event`` is stored as given. Callers should already have truncated
    large argument strings.
    """
    now = time.time()
    with _lock:
        session = _sessions.get(session_id)
        if session is None:
            session = {
                "session_id": session_id,
                "created_at": now,
                "updated_at": now,
                "events": deque(maxlen=_MAX_EVENTS),
                "total_actions": 0,
                "loop_blocks": 0,
                "warnings": 0,
                "spent_usd": 0.0,
                "tripped": None,
                "cost_overrun": False,
            }
            _sessions[session_id] = session
            _order.append(session_id)
            while len(_order) > _MAX_SESSIONS:
                dropped = _order.popleft()
                _sessions.pop(dropped, None)
        session["updated_at"] = now
        session["events"].append(event)
        if count_action:
            session["total_actions"] += 1
        if event.get("status") == "blocked":
            session["loop_blocks"] += 1
        elif event.get("status") == "warn":
            session["warnings"] += 1
        session["spent_usd"] = spent_usd
        if tripped:
            session["tripped"] = tripped
        if cost_overrun:
            session["cost_overrun"] = True


def note_trip(session_id: str, tripped: str, *, cost_overrun: bool = False) -> None:
    """Record a guard trip that happened outside ``check()``."""
    now = time.time()
    with _lock:
        session = _sessions.get(session_id)
        if session is None:
            session = {
                "session_id": session_id,
                "created_at": now,
                "updated_at": now,
                "events": deque(maxlen=_MAX_EVENTS),
                "total_actions": 0,
                "loop_blocks": 0,
                "warnings": 0,
                "spent_usd": 0.0,
                "tripped": tripped,
                "cost_overrun": cost_overrun,
            }
            _sessions[session_id] = session
            _order.append(session_id)
        else:
            session["updated_at"] = now
            session["tripped"] = tripped
            if cost_overrun:
                session["cost_overrun"] = True


def snapshot() -> dict[str, Any]:
    """Return JSON-safe stats and recent events across live sessions."""
    with _lock:
        sessions = list(_sessions.values())

    total_actions = 0
    loop_blocks = 0
    cost_overruns = 0
    logs: list[dict[str, Any]] = []
    for session in sessions:
        total_actions += int(session["total_actions"])
        loop_blocks += int(session["loop_blocks"])
        if session["cost_overrun"]:
            cost_overruns += 1
        for event in session["events"]:
            logs.append(dict(event))

    logs.sort(key=lambda item: item.get("timestamp") or "", reverse=True)
    return {
        "total_sessions": len(sessions),
        "total_actions": total_actions,
        "total_executions": total_actions,
        "loop_blocks": loop_blocks,
        "total_intercepts": loop_blocks,
        "cost_overruns": cost_overruns,
        "logs": logs,
    }
