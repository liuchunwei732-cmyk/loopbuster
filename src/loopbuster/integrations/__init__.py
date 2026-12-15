"""Framework adapters.

LangChain and LlamaIndex adapters live in their own modules and import those
packages only when the module is imported. The helpers here have no extra
dependencies.
"""

from __future__ import annotations

from typing import Any

from loopbuster.engine import LoopBuster
from loopbuster.integrations.autogen import AutogenGuardAgent, apply_loopbuster
from loopbuster.integrations.crewai import CrewAIGuardTool, LoopIntervention
from loopbuster.integrations.langgraph import langgraph_guard, loopbuster_middleware
from loopbuster.types import Decision

__all__ = [
    "AutogenGuardAgent",
    "CrewAIGuardTool",
    "LoopBusterCallback",
    "LoopIntervention",
    "apply_loopbuster",
    "langgraph_guard",
    "loopbuster_middleware",
]


class LoopBusterCallback:
    """Generic callback that records each tool call once.

    ``before_tool_call`` records the call. ``after_tool_call`` attaches output
    to that same step instead of counting it a second time. Pass ``output``
    only through ``after_tool_call`` when both hooks run.
    """

    def __init__(
        self,
        window_size: int = 10,
        similarity_threshold: float = 0.85,
        on_warn: Any = None,
        on_stop: Any = None,
        on_escalate: Any = None,
        **kwargs: Any,
    ) -> None:
        self._lb = LoopBuster(
            window_size=window_size,
            similarity_threshold=similarity_threshold,
            **kwargs,
        )
        self._on_warn = on_warn
        self._on_stop = on_stop
        self._on_escalate = on_escalate
        self._pending: tuple[str, str] | None = None

    @property
    def buster(self) -> LoopBuster:
        return self._lb

    def before_tool_call(
        self, tool: str, args: dict[str, Any] | str | None = None
    ) -> Decision:
        decision = self._lb.check(tool=tool, args=args)
        self._pending = (tool, _freeze(args))
        self._dispatch(decision)
        return decision

    def after_tool_call(
        self, tool: str, args: dict | str | None = None, output: str | None = None
    ) -> Decision:
        if self._pending == (tool, _freeze(args)) and output is not None:
            decision = self._lb.record_output(output)
            self._pending = None
            self._dispatch(decision)
            return decision
        decision = self._lb.check(tool=tool, args=args, output=output)
        self._pending = None
        self._dispatch(decision)
        return decision

    def reset(self) -> None:
        self._pending = None
        self._lb.reset()

    def _dispatch(self, decision: Decision) -> None:
        if decision.action.name == "ESCALATE" and self._on_escalate:
            self._on_escalate(decision)
        elif decision.is_loop and self._on_stop:
            self._on_stop(decision)
        elif decision.should_warn and self._on_warn:
            self._on_warn(decision)


def _freeze(args: dict | str | None) -> str:
    if args is None:
        return ""
    if isinstance(args, str):
        return args
    try:
        import json

        return json.dumps(args, sort_keys=True, default=str)
    except (TypeError, ValueError):
        return repr(args)
