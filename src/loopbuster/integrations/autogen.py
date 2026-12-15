"""AutoGen reply wrapper.

``generate_reply`` is wrapped in place. When the latest message would
continue a detected loop, the wrapper returns the intervention text instead
of calling the original method.
"""

from __future__ import annotations

from typing import Any

from loopbuster.engine import LoopBuster


def apply_loopbuster(agent: Any, buster_instance: LoopBuster) -> Any:
    """Wrap ``agent.generate_reply`` and return the agent."""
    if not hasattr(agent, "generate_reply"):
        raise TypeError("agent must provide generate_reply")
    original = agent.generate_reply

    def wrapped_generate(*args: Any, **kwargs: Any) -> Any:
        messages = kwargs.get("messages")
        if messages is None and args:
            messages = args[0]
        if messages:
            last = messages[-1]
            if isinstance(last, dict):
                content = last.get("content", "")
                name = str(last.get("name") or last.get("role") or "message")
            else:
                content = str(last)
                name = "message"
            decision = buster_instance.check(tool=name, args={"content": content})
            if decision.should_stop:
                return decision.explain(buster_instance.action_history).suggestion
        return original(*args, **kwargs)

    agent.generate_reply = wrapped_generate
    return agent


class AutogenGuardAgent:
    """Holds a LoopBuster and can be applied to an AutoGen agent.

    This is not itself an AutoGen agent. Call :meth:`apply` with one.
    """

    def __init__(
        self,
        name: str = "loop_guard",
        system_message: str = "",
        buster: LoopBuster | None = None,
        **kwargs: Any,
    ) -> None:
        self.name = name
        self.system_message = system_message
        self.buster = buster or LoopBuster(**kwargs)

    def apply(self, agent: Any) -> Any:
        return apply_loopbuster(agent, self.buster)
