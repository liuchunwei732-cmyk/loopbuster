"""CrewAI step hook.

Does not import CrewAI. ``on_step`` understands objects with ``tool`` and
``tool_input`` attributes and falls back to the string form of the step.
"""

from __future__ import annotations

from typing import Any

from loopbuster.engine import LoopBuster


class LoopIntervention(RuntimeError):
    """Raised when a framework hook decides the agent must stop."""

    def __init__(self, message: str, decision: Any = None) -> None:
        super().__init__(message)
        self.decision = decision


class CrewAIGuardTool:
    """Call ``on_step`` from a CrewAI task callback."""

    def __init__(self, buster_instance: LoopBuster | None = None, **kwargs: Any) -> None:
        self.buster = buster_instance or LoopBuster(**kwargs)

    def on_task_start(self, task: Any) -> None:
        return None

    def on_step(self, step_info: Any) -> Any:
        tool = getattr(step_info, "tool", None) or getattr(step_info, "tool_name", None)
        args = getattr(step_info, "tool_input", None)
        if args is None:
            args = getattr(step_info, "args", None)
        output = getattr(step_info, "output", None)
        if tool is None:
            tool = "step"
            args = str(step_info)
        decision = self.buster.check(
            tool=str(tool),
            args=args if isinstance(args, (dict, str)) or args is None else str(args),
            output=output if isinstance(output, str) else None,
        )
        if decision.should_stop:
            suggestion = decision.explain(self.buster.action_history).suggestion
            raise LoopIntervention(suggestion or decision.reason, decision)
        return decision


class LoopBusterCallback(CrewAIGuardTool):
    """Backward-compatible name for :class:`CrewAIGuardTool`."""
