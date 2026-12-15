"""LoopBuster — the core engine that ties detection strategies, guards, and circuit breaker together.

This is the main entry point for most users.
"""

from __future__ import annotations

import contextvars
import inspect
import logging
import re
import uuid
from collections import deque
from typing import Any, Callable, Literal

from loopbuster.circuit import BreakerDecision, CircuitBreaker
from loopbuster.guards import BudgetCeiling, Guard, RepeatCallGuard, StateStasis
from loopbuster.progress import ProgressSignal
from loopbuster.risk import RiskReport, RiskScorer
from loopbuster.strategies import (
    CompositeStrategy,
    ExactRepeatStrategy,
    FuzzyRepeatStrategy,
    OutputStagnationStrategy,
)
from loopbuster.types import (
    Action,
    ActionConfig,
    ActionRecord,
    AdaptiveActionConfig,
    Decision,
    TokenUsage,
    ToolCall,
    TripError,
    TripReason,
)

logger = logging.getLogger("loopbuster")

_current: contextvars.ContextVar["LoopBuster | None"] = contextvars.ContextVar(
    "loopbuster_current", default=None
)


def current() -> LoopBuster | None:
    """Return the active LoopBuster session in this context, or None."""
    return _current.get()


class LoopBuster:
    """Unified agent anti-loop engine.

    Combines:
      - Pattern-based loop detection (4 strategies)
      - Guard-based boundaries (budget, repeat limit, state stasis)
      - Circuit breaker (exact-match pre-flight gate)
      - Adaptive thresholds (diversity-aware tightening/relaxing)
      - Stuck report (action history, token waste estimate, recommendations)

    Usage:
        # Option 1: Context manager (recommended)
        with LoopBuster(budget_usd=5.0, warn_threshold=2) as lb:
            for step in agent_loop():
                decision = lb.check(tool=step.tool, args=step.args, output=step.output)
                if decision.should_stop:
                    break

        # Option 2: Direct detection only
        guard = LoopBuster()
        for action in actions:
            d = guard.check(action.tool, action.args, action.output)
            if d.is_loop:
                handle_loop(d)

        # Option 3: With adaptive thresholds
        from loopbuster.types import AdaptiveActionConfig

        with LoopBuster(action_config=AdaptiveActionConfig()) as lb:
            for step in agent_loop():
                decision = lb.check(tool=step.tool, args=step.args)
                if decision.should_stop:
                    break

        # Option 4: Generate stuck report
        with LoopBuster() as lb:
            for step in agent_loop():
                ...
            report = lb.report()  # dict with diagnostics
    """

    def __init__(
        self,
        # Strategy config.
        # window_size is the progress/risk window. Pattern detectors use their
        # own windows (5/5/4) unless strategy_window is set. Passing window_size
        # used to be stored and then ignored by the pattern detectors.
        window_size: int = 10,
        strategy_window: int | None = None,
        similarity_threshold: float = 0.85,
        similarity_backend: Any = None,
        action_config: ActionConfig | AdaptiveActionConfig | None = None,
        # Guard config
        budget_usd: float | None = None,
        max_repeats: int | None = None,
        stasis_steps: int | None = None,
        state_projector: Callable[[Any], Any] | None = None,
        pricing: dict | None = None,
        repeat_window: int = 32,
        # Circuit breaker config
        circuit_breaker: CircuitBreaker | None = None,
        # Custom guards
        guards: list[Guard] | None = None,
        # Optional history store. Sync backends are called directly.
        # Async backends are scheduled and must not be required for correctness.
        backend: Any = None,
        session_id: str | None = None,
        # Callbacks
        on_trip: Callable[[TripReason], None] | None = None,
        on_warn: Callable[[Decision], None] | None = None,
        on_stop: Callable[[Decision], None] | None = None,
        # Auto-halt on ESCALATE
        auto_halt: bool = False,
    ):
        similarity_threshold = _require_unit_interval(
            similarity_threshold, "similarity_threshold"
        )
        if isinstance(window_size, bool) or not isinstance(window_size, int) or window_size < 2:
            raise ValueError("window_size must be an integer >= 2")
        if strategy_window is not None and (
            isinstance(strategy_window, bool)
            or not isinstance(strategy_window, int)
            or strategy_window < 2
        ):
            raise ValueError("strategy_window must be an integer >= 2")
        if session_id is not None and (
            not isinstance(session_id, str) or _SESSION_RE.fullmatch(session_id) is None
        ):
            raise ValueError(
                "session_id must be 1-128 characters of letters, digits, '_', '.', or '-'"
            )

        # --- Detection strategies (pass threshold through to strategies) ---
        pattern_window = strategy_window
        exact = ExactRepeatStrategy(
            window_size=pattern_window if pattern_window is not None else 5
        )
        fuzzy = FuzzyRepeatStrategy(
            window_size=pattern_window if pattern_window is not None else 5,
            similarity_threshold=similarity_threshold,
        )
        stagnation = OutputStagnationStrategy(
            window_size=pattern_window if pattern_window is not None else 4,
            similarity_threshold=similarity_threshold,
        )
        self._strategies = CompositeStrategy(
            exact=exact, fuzzy=fuzzy, stagnation=stagnation
        )
        if similarity_backend is not None:
            score = getattr(similarity_backend, "similarity", None)
            if not callable(score):
                raise TypeError("similarity_backend must provide a similarity() method")
            self._strategies.fuzzy.similarity_fn = score
            self._strategies.stagnation.similarity_fn = score
        # --- Action config (supports AdaptiveActionConfig) ---
        self._action_config = action_config or ActionConfig()
        self._is_adaptive = isinstance(self._action_config, AdaptiveActionConfig)
        self._window_size = window_size
        self._similarity_threshold = similarity_threshold
        self._backend = backend
        self.session_id = session_id or uuid.uuid4().hex
        self._last_pattern_confidence = 0.0
        self._trip_announced = False

        # --- Guards ---
        self._guards: list[Guard] = list(guards or [])
        if budget_usd is not None:
            self._guards.append(BudgetCeiling(limit_usd=budget_usd, pricing=pricing))
        if max_repeats is not None:
            self._guards.append(RepeatCallGuard(max_repeats=max_repeats, window=repeat_window))
        if stasis_steps is not None:
            self._guards.append(StateStasis(max_steps=stasis_steps, state_projector=state_projector))

        # --- Circuit breaker ---
        self._circuit_breaker = circuit_breaker

        # --- Deep detection: ProgressSignal + RiskScorer ---
        self._progress: ProgressSignal = ProgressSignal(window=window_size)
        self._risk_scorer: RiskScorer = RiskScorer(window=window_size)

        # --- State ---
        self._step: int = 0
        self._consecutive_hits: int = 0
        self._tripped: TripReason | None = None
        self._auto_halt = auto_halt
        self._action_history: deque[ActionRecord] = deque(maxlen=100)

        # --- Callbacks ---
        self._on_trip = on_trip
        self._on_warn = on_warn
        self._on_stop = on_stop

        # --- Context var ---
        self._ctx_token: contextvars.Token | None = None

    # ------------------------------------------------------------------
    # Context manager support (like magicrails)
    # ------------------------------------------------------------------

    def __enter__(self) -> "LoopBuster":
        self._ctx_token = _current.set(self)
        return self

    def __exit__(self, exc_type, exc_val, exc_tb) -> Literal[False]:
        if self._ctx_token is not None:
            _current.reset(self._ctx_token)
            self._ctx_token = None
        return False

    @property
    def tripped(self) -> TripReason | None:
        return self._tripped

    @property
    def spent_usd(self) -> float:
        for g in self._guards:
            if isinstance(g, BudgetCeiling):
                return g.spent_usd
        return 0.0

    @property
    def risk_score(self) -> RiskReport | None:
        """Current predictive risk score, or None if insufficient data."""
        if self.step_count < 2:
            return None
        return self._risk_scorer.score()

    @property
    def progress_signal(self) -> ProgressSignal:
        """Access the underlying ProgressSignal for diagnostics."""
        return self._progress

    # ------------------------------------------------------------------
    # Main check method — pattern-based detection
    # ------------------------------------------------------------------

    def check(
        self,
        tool: str,
        args: dict[str, Any] | str | None = None,
        output: str | None = None,
    ) -> Decision:
        """Check an agent action for loop patterns.

        Runs all detection strategies and returns a decision with
        the highest-confidence pattern found.

        If AdaptiveActionConfig is active, diversity ratio is tracked
        automatically and thresholds adjust in real time.
        """
        if not isinstance(tool, str) or not tool:
            raise ValueError("tool must be a non-empty string")
        if args is not None and not isinstance(args, (dict, str)):
            raise TypeError("args must be a dict, str, or None")

        if self._tripped is not None:
            self._step += 1
            record = ActionRecord(tool=tool, args=args, output=output, step=self._step)
            self._action_history.append(record)
            decision = self._decision_for_trip()
            self._announce_trip(decision)
            self._publish(decision)
            self._persist(record, decision)
            return decision

        self._step += 1

        # Record for action history (used by report())
        record = ActionRecord(tool=tool, args=args, output=output, step=self._step)
        self._action_history.append(record)

        # Track diversity for adaptive config (includes args hash)
        if self._is_adaptive:
            self._action_config.record_action(tool, args)  # type: ignore[union-attr]

        # Circuit breaker records
        if self._circuit_breaker:
            self._circuit_breaker.record(tool, args)

        # --- Deep detection: progress tracking + risk scoring ---
        if output:
            self._progress.record(output)
        self._risk_scorer.observe(record)

        confidence, reason, strategy_name = self._strategies.check(record)
        self._last_pattern_confidence = confidence

        if confidence > 0.3:
            self._consecutive_hits += 1
        else:
            self._consecutive_hits = 0

        action = self._action_config.resolve_action(self._consecutive_hits)

        decision = Decision(
            action=action,
            reason=reason,
            strategy=strategy_name,
            confidence=confidence,
            step_number=self._step,
        )

        self._emit(decision)
        self._publish(decision)
        self._persist(record, decision)
        return decision

    def record_output(self, output: str | None) -> Decision:
        """Attach output to the latest action without recording a second step.

        Framework callbacks see the tool call and its result in separate
        hooks. Calling ``check()`` again would double-count the action.
        """
        if self._tripped is not None:
            decision = self._decision_for_trip()
            self._announce_trip(decision)
            return decision
        if not self._action_history or output is None:
            return Decision(action=Action.ALLOW, reason="", step_number=self._step)
        last = self._action_history[-1]
        if last.output is not None:
            return Decision(
                action=self._action_config.resolve_action(self._consecutive_hits),
                step_number=self._step,
            )

        last.output = output
        self._progress.record(output)
        self._risk_scorer.note_output(output)
        conf, reason = self._strategies.stagnation.check(
            ActionRecord(tool=last.tool, args=last.args, output=output, step=last.step)
        )
        if conf > 0.3 and self._last_pattern_confidence <= 0.3:
            self._consecutive_hits += 1
        action = self._action_config.resolve_action(self._consecutive_hits)
        decision = Decision(
            action=action,
            reason=reason if conf > 0.3 else "",
            strategy="output_stagnation" if conf > 0.3 else "",
            confidence=conf,
            step_number=self._step,
        )
        self._emit(decision)
        self._publish(decision, count_action=False)
        return decision

    # ------------------------------------------------------------------
    # Guard-based recording
    # ------------------------------------------------------------------

    def record_call(self, name: str, args: dict[str, Any] | None = None) -> TripReason | None:
        """Record a tool call for guard monitoring."""
        if not isinstance(name, str) or not name:
            raise ValueError("name must be a non-empty string")
        event = ToolCall(name=name, args=args or {})
        for g in self._guards:
            reason = g.observe_call(event)
            if reason is not None:
                self._trip(reason)
                return reason
        return None

    def record_tokens(self, model: str, input: int, output: int) -> TripReason | None:
        """Record token usage for budget tracking."""
        if not isinstance(model, str) or not model:
            raise ValueError("model must be a non-empty string")
        event = TokenUsage(model=model, input_tokens=input, output_tokens=output)
        for g in self._guards:
            reason = g.observe_tokens(event)
            if reason is not None:
                self._trip(reason)
                return reason
        return None

    def record_state(self, state: Any) -> TripReason | None:
        """Record agent state for stasis detection."""
        for g in self._guards:
            reason = g.observe_state(state)
            if reason is not None:
                self._trip(reason)
                return reason
        return None

    # ------------------------------------------------------------------
    # Runtime configuration
    # ------------------------------------------------------------------

    def configure(
        self,
        similarity_threshold: float | None = None,
        warn_threshold: int | None = None,
        stop_threshold: int | None = None,
        escalate_threshold: int | None = None,
    ) -> dict[str, Any]:
        """Update configuration at runtime. Returns the keys that changed.

        Only parameters explicitly provided are updated.
        """
        changed: dict[str, Any] = {}

        if similarity_threshold is not None:
            similarity_threshold = _require_unit_interval(
                similarity_threshold, "similarity_threshold"
            )
            self._similarity_threshold = similarity_threshold
            self._strategies.fuzzy.similarity_threshold = similarity_threshold
            self._strategies.stagnation.similarity_threshold = similarity_threshold
            changed["similarity_threshold"] = similarity_threshold

        if warn_threshold is not None or stop_threshold is not None or escalate_threshold is not None:
            if not isinstance(self._action_config, ActionConfig):
                raise TypeError("Cannot update thresholds on AdaptiveActionConfig via configure()")
            for label, value in (
                ("warn_threshold", warn_threshold),
                ("stop_threshold", stop_threshold),
                ("escalate_threshold", escalate_threshold),
            ):
                if value is None:
                    continue
                if isinstance(value, bool) or not isinstance(value, int) or value < 1:
                    raise ValueError(f"{label} must be an integer >= 1")
            new_warn = warn_threshold if warn_threshold is not None else self._action_config.warn_threshold
            new_stop = stop_threshold if stop_threshold is not None else self._action_config.stop_threshold
            new_esc = escalate_threshold if escalate_threshold is not None else self._action_config.escalate_threshold
            if not new_warn <= new_stop <= new_esc:
                raise ValueError("thresholds must satisfy warn <= stop <= escalate")
            reflection = self._action_config.reflection_message
            self._action_config = ActionConfig(
                warn_threshold=new_warn,
                stop_threshold=new_stop,
                escalate_threshold=new_esc,
                reflection_message=reflection,
            )
            changed["action_config"] = {
                "warn_threshold": new_warn,
                "stop_threshold": new_stop,
                "escalate_threshold": new_esc,
            }

        return changed

    # ------------------------------------------------------------------
    # Circuit breaker pre-flight check
    # ------------------------------------------------------------------

    def breaker_check(
        self, tool: str, args: dict[str, Any] | str | None = None
    ) -> BreakerDecision:
        """Pre-flight check via circuit breaker.

        Call this BEFORE a tool call to see if it would be blocked.
        """
        if self._circuit_breaker is None:
            return BreakerDecision(
                proceed=True, reason="No circuit breaker configured", times_repeated=0
            )
        return self._circuit_breaker.check(tool, args)

    # ------------------------------------------------------------------
    # Stuck Report
    # ------------------------------------------------------------------

    def report(self) -> dict[str, Any]:
        """Generate a diagnostic report of the agent's execution.

        Includes:
          - Action history summary
          - Diversity ratio
          - Top repeated patterns
          - Token waste estimate
          - Recommendations

        Inspired by agent-guard-mcp's getStuckReport(). Pure Python, no DB.
        """
        history = list(self._action_history)
        total = len(history)

        # Signature frequency
        sig_counts: dict[str, int] = {}
        for r in history:
            sig = f"{r.tool}:{_sig_of(r.args)}"
            sig_counts[sig] = sig_counts.get(sig, 0) + 1

        unique = len(sig_counts)
        diversity = unique / max(total, 1)
        redundant = total - unique

        # Token waste estimate (~500 tokens per redundant action)
        estimated_waste_tokens = redundant * 500
        estimated_waste_usd = estimated_waste_tokens * 0.000003  # ~$3/1M tokens

        # Top repeated patterns
        top_patterns = sorted(
            [(sig, cnt) for sig, cnt in sig_counts.items() if cnt >= 2],
            key=lambda x: -x[1],
        )[:10]

        # Recommendations
        recommendations = []
        if total == 0:
            recommendations.append("No actions recorded yet.")
            if self._tripped:
                recommendations.append(f"IMMEDIATE: Guard tripped: {self._tripped}")
            return {
                "total_actions": 0,
                "unique_signatures": 0,
                "diversity_ratio": 1.0,
                "redundant_actions": 0,
                "estimated_token_waste": 0,
                "estimated_cost_waste_usd": 0.0,
                "consecutive_hits": 0,
                "tripped": str(self._tripped) if self._tripped else None,
                "spent_usd": round(self.spent_usd, 4),
                "top_repeated_patterns": [],
                "risk_score": {
                    "overall": 0.0,
                    "summary": "No actions recorded yet.",
                    "entropy": 0.0,
                    "revisitation": 0.0,
                    "progress": 0.0,
                },
                "progress_signal": None,
                "recommendations": recommendations,
                "recent_timeline": [],
            }
        if self._tripped:
            recommendations.append(f"IMMEDIATE: Guard tripped: {self._tripped}")
        if diversity < 0.3:
            recommendations.append(
                f"LOW DIVERSITY (ratio={diversity:.2f}): Agent is cycling "
                f"through a small set of actions. Needs a different approach."
            )
        if redundant > 10:
            recommendations.append(
                f"TOKEN WASTE: ~{estimated_waste_tokens:,} tokens "
                f"(~${estimated_waste_usd:.4f}) on {redundant} redundant actions."
            )
        if isinstance(self._action_config, AdaptiveActionConfig):
            recommendations.append(
                "Adaptive config active. Current thresholds: "
                f"WARN≥{self._action_config.warn_threshold}, "
                f"STOP≥{self._action_config.stop_threshold}, "
                f"ESC≥{self._action_config.escalate_threshold} "
                f"(diversity={self._action_config.diversity_ratio:.2f})"
            )
        if not recommendations:
            recommendations.append("Agent appears healthy. No intervention needed.")

        # Risk score & progress signal
        risk = self._risk_scorer.score()
        if history and history[-1] and history[-1].output:
            progress = self._progress.score()
            progress_info = {
                "gain": progress.gain,
                "trend": progress.trend,
                "detail": progress.detail,
            }
        else:
            progress_info = None

        # Recent timeline (last 10)
        recent = [
            {"step": r.step, "tool": r.tool, "args": r.args}
            for r in history[-10:]
        ]

        return {
            "total_actions": total,
            "unique_signatures": unique,
            "diversity_ratio": round(diversity, 3),
            "redundant_actions": redundant,
            "estimated_token_waste": estimated_waste_tokens,
            "estimated_cost_waste_usd": round(estimated_waste_usd, 6),
            "consecutive_hits": self._consecutive_hits,
            "tripped": str(self._tripped) if self._tripped else None,
            "spent_usd": round(self.spent_usd, 4),
            "top_repeated_patterns": top_patterns,
            "risk_score": {
                "overall": risk.overall,
                "summary": risk.summary,
                "entropy": risk.entropy,
                "revisitation": risk.revisitation,
                "progress": risk.progress,
            },
            "progress_signal": progress_info,
            "recommendations": recommendations,
            "recent_timeline": recent,
        }

    # ------------------------------------------------------------------
    # Internal
    # ------------------------------------------------------------------

    def _trip(self, reason: TripReason) -> None:
        if self._tripped is not None:
            return
        self._tripped = reason
        if self._on_trip:
            self._on_trip(reason)
        try:
            from loopbuster.registry import note_trip

            note_trip(
                self.session_id,
                str(reason),
                cost_overrun=reason.detector == "BudgetCeiling",
            )
        except Exception:
            logger.debug("session registry update failed", exc_info=True)
        if self._auto_halt:
            raise TripError(reason)

    def _decision_for_trip(self) -> Decision:
        reason = self._tripped
        assert reason is not None
        return Decision(
            action=Action.STOP,
            reason=str(reason),
            strategy=reason.detector,
            confidence=1.0,
            step_number=self._step,
        )

    def _announce_trip(self, decision: Decision) -> None:
        if self._trip_announced:
            return
        self._trip_announced = True
        if self._on_stop:
            self._on_stop(decision)

    def _emit(self, decision: Decision) -> None:
        if decision.is_loop and self._on_stop:
            self._on_stop(decision)
        elif decision.should_warn and self._on_warn:
            self._on_warn(decision)

    def _publish(self, decision: Decision, *, count_action: bool = True) -> None:
        try:
            from loopbuster.registry import publish

            last = self._action_history[-1] if self._action_history else None
            status = (
                "blocked" if decision.should_stop else "warn" if decision.should_warn else "pass"
            )
            publish(
                self.session_id,
                {
                    "timestamp": _iso_now(),
                    "status": status,
                    "action": decision.action.name,
                    "agent": self.session_id[:8],
                    "session_id": self.session_id,
                    "reason": decision.reason or decision.action.name,
                    "prompt": _summarize_call(last.tool, last.args) if last else "",
                    "tool": last.tool if last else "",
                    "step": decision.step_number,
                    "strategy": decision.strategy,
                    "confidence": decision.confidence,
                    "context": {
                        "step": decision.step_number,
                        "strategy": decision.strategy,
                        "confidence": round(decision.confidence, 3),
                    },
                },
                spent_usd=self.spent_usd,
                tripped=str(self._tripped) if self._tripped else None,
                cost_overrun=bool(
                    self._tripped and self._tripped.detector == "BudgetCeiling"
                ),
                count_action=count_action,
            )
        except Exception:
            logger.debug("session registry update failed", exc_info=True)

    def _persist(self, record: ActionRecord, decision: Decision) -> None:
        if self._backend is None:
            return
        entry = {
            "step": record.step,
            "tool": record.tool,
            "args": record.args,
            "output": record.output,
            "action": decision.action.name,
            "strategy": decision.strategy,
            "confidence": decision.confidence,
            "reason": decision.reason,
            "status": "blocked" if decision.should_stop else "pass",
        }
        try:
            append = self._backend.append_history
            result = append(self.session_id, entry)
            if inspect.isawaitable(result):
                _schedule(result)
        except Exception:
            logger.warning("history backend append failed", exc_info=True)

    def reset(self) -> None:
        """Reset observed state. Configuration and the session id are kept."""
        self._step = 0
        self._consecutive_hits = 0
        self._tripped = None
        self._trip_announced = False
        self._last_pattern_confidence = 0.0
        self._strategies.reset()
        self._action_history.clear()
        self._progress.reset()
        self._risk_scorer.reset()
        if isinstance(self._action_config, AdaptiveActionConfig):
            self._action_config.reset()
        if self._circuit_breaker is not None:
            self._circuit_breaker.reset()
        for guard in self._guards:
            guard.reset()

    def start_dashboard(self, port: int = 8080, host: str = "127.0.0.1"):
        """Serve the dashboard and JSON API.

        Binds to loopback by default. Pass ``host="0.0.0.0"`` only on a
        network you trust: the API has no authentication.

        Requires ``pip install loopbuster[dashboard]``.
        """
        if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
            raise ValueError("port must be an integer from 1 to 65535")
        try:
            import uvicorn
            from loopbuster.api.server import app
        except ImportError as exc:
            raise ImportError(
                "Dashboard dependencies are missing. "
                "Install them with: pip install 'loopbuster[dashboard]'"
            ) from exc
        logger.info("Starting LoopBuster dashboard on %s:%s", host, port)
        uvicorn.run(app, host=host, port=port)

    # ------------------------------------------------------------------
    # Properties
    # ------------------------------------------------------------------

    @property
    def step_count(self) -> int:
        return self._step

    @property
    def consecutive_hits(self) -> int:
        return self._consecutive_hits

    @property
    def action_history(self) -> list[ActionRecord]:
        return list(self._action_history)


_SESSION_RE = re.compile(r"^[A-Za-z0-9_.-]{1,128}$")


def _require_unit_interval(value: float, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise TypeError(f"{name} must be a float between 0 and 1")
    if not 0.0 <= float(value) <= 1.0:
        raise ValueError(f"{name} must be between 0.0 and 1.0")
    return float(value)


def _iso_now() -> str:
    from datetime import datetime, timezone

    return datetime.now(timezone.utc).isoformat()


def _summarize_call(tool: str, args: dict | str | None) -> str:
    text = f"{tool} {args!r}"
    if len(text) > 500:
        return text[:500] + "…"
    return text


def _schedule(awaitable: Any) -> None:
    import asyncio

    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        asyncio.run(awaitable)
        return

    task = loop.create_task(awaitable)

    def _done(finished: asyncio.Task[Any]) -> None:
        exc = finished.exception()
        if exc is not None:
            logger.warning("async history append failed: %s", exc)

    task.add_done_callback(_done)


def _sig_of(args: dict | str | None) -> str:
    """Stable hash of args for signature generation."""
    import hashlib
    import json

    if args is None:
        return ""
    try:
        return hashlib.sha256(
            json.dumps(args, sort_keys=True, default=str).encode()
        ).hexdigest()[:8]
    except (TypeError, ValueError):
        return repr(args)[:8]
