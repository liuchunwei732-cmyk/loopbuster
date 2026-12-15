"""LangChain integration for LoopBuster.

Provides a drop-in callback handler that wires LoopBuster into
LangChain's tool-execution flow without boilerplate.
"""

from __future__ import annotations

from typing import Any

from loopbuster import LoopBuster

# LangChain is optional; fail gracefully if not installed
try:
    from langchain.callbacks.base import BaseCallbackHandler
except ImportError as _exc:  # pragma: no cover
    raise ImportError(
        "langchain is required for this integration. "
        "Install it with: pip install langchain"
    ) from _exc


class LoopBusterCallback(BaseCallbackHandler):
    """LangChain callback that runs LoopBuster on every tool call.

    Usage:
        from loopbuster.integrations.langchain import LoopBusterCallback

        lb = LoopBuster(budget_usd=5.0, max_repeats=3)
        callback = LoopBusterCallback(lb)

        agent_executor = AgentExecutor.from_agent_and_tools(
            agent=agent, tools=tools, callbacks=[callback]
        )
        result = agent_executor.run("Find the capital of France")
    """

    def __init__(self, loopbuster: LoopBuster) -> None:
        super().__init__()
        self.lb = loopbuster
        self._pending = False

    def on_tool_start(
        self,
        serialized: dict[str, Any] | None,
        input_str: str,
        **kwargs: Any,
    ) -> None:
        """Called before a tool is invoked."""
        tool_name = ""
        if serialized and "name" in serialized:
            tool_name = serialized["name"]
        elif kwargs.get("name"):
            tool_name = kwargs["name"]

        args = kwargs.get("tool_input") or input_str or {}
        self._pending = True
        decision = self.lb.check(tool=tool_name or "tool", args=args)
        if decision.should_stop:
            self._pending = False
            raise ToolLoopError(
                f"LoopBuster stopped tool '{tool_name}': {decision.reason}"
            )

    def on_tool_end(
        self,
        output: str,
        **kwargs: Any,
    ) -> None:
        """Attach the tool result to the action recorded in ``on_tool_start``."""
        if not getattr(self, "_pending", False):
            return
        self._pending = False
        if isinstance(output, str):
            decision = self.lb.record_output(output)
            if decision.should_stop:
                raise ToolLoopError(
                    f"LoopBuster stopped after tool output: {decision.reason}"
                )


class ToolLoopError(RuntimeError):
    """Raised when LoopBuster decides a tool call should not proceed."""


# Convenience helper

def wrap_agent_executor(agent_executor: Any, loopbuster: LoopBuster) -> Any:
    """Attach LoopBuster to an existing LangChain AgentExecutor.

    Returns the same executor with the callback registered.
    """
    if not hasattr(agent_executor, "callbacks"):
        agent_executor.callbacks = []
    agent_executor.callbacks.append(LoopBusterCallback(loopbuster))
    return agent_executor
