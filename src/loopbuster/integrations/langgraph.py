"""LangGraph helpers.

These adapters do not import LangGraph. They accept a state dict and a
LoopBuster instance so they can be used as a node or a conditional edge.
"""

from __future__ import annotations

from typing import Any, Callable

from loopbuster.engine import LoopBuster
from loopbuster.types import Decision


def _tool_from_state(state: dict[str, Any]) -> tuple[str, Any]:
    action = state.get("recent_action", state.get("tool", ""))
    args = state.get("args", state.get("tool_args"))
    if isinstance(action, dict):
        tool = str(action.get("tool") or action.get("name") or "tool")
        args = action.get("args", args)
        return tool, args
    return str(action or "tool"), args


def loopbuster_middleware(state: dict[str, Any], buster_instance: LoopBuster) -> dict[str, Any]:
    """Copy ``state`` and annotate it when the latest action should stop."""
    if not isinstance(state, dict):
        raise TypeError("state must be a dict")
    updated = dict(state)
    if not updated.get("recent_action") and not updated.get("tool"):
        updated["loop_detected"] = False
        return updated
    tool, args = _tool_from_state(updated)
    decision = buster_instance.check(tool=tool, args=args, output=updated.get("output"))
    _annotate(updated, buster_instance, decision)
    return updated


def langgraph_guard(
    similarity_threshold: float = 0.85,
    buster: LoopBuster | None = None,
    **kwargs: Any,
) -> Callable[[dict[str, Any]], bool]:
    """Return a conditional-edge function: True when the action should stop.

    Example::

        graph.add_conditional_edges(
            "agent",
            langgraph_guard(similarity_threshold=0.85),
            {True: "fallback", False: "continue"},
        )
    """
    engine = buster or LoopBuster(similarity_threshold=similarity_threshold, **kwargs)

    def _route(state: dict[str, Any]) -> bool:
        updated = loopbuster_middleware(state, engine)
        return bool(updated.get("loop_detected"))

    return _route


def _annotate(state: dict[str, Any], buster: LoopBuster, decision: Decision) -> None:
    state["loop_detected"] = bool(decision.should_stop)
    state["loop_action"] = decision.action.name
    state["loop_reason"] = decision.reason
    if decision.should_stop or decision.should_warn:
        state["intervention"] = decision.explain(buster.action_history).suggestion
