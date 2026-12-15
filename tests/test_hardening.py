"""Regression tests for production fixes."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from loopbuster import (
    Action,
    LoopBuster,
    ProgressSignal,
    RiskScorer,
    RootCause,
    __version__,
)
from loopbuster.backends.base import MemoryBackend, _loads_object
from loopbuster.integrations import (
    CrewAIGuardTool,
    LoopBusterCallback,
    apply_loopbuster,
    langgraph_guard,
    loopbuster_middleware,
)
from loopbuster.integrations.autogen import AutogenGuardAgent
from loopbuster.pricing import estimate_cost, load_default_pricing
from loopbuster.registry import reset_registry, snapshot
from loopbuster.strategies import CompositeStrategy, FuzzyRepeatStrategy
from loopbuster.types import ActionConfig, ActionRecord


ROOT = Path(__file__).resolve().parents[1]


def test_version_matches_metadata():
    import re

    text = (ROOT / "pyproject.toml").read_text(encoding="utf-8")
    match = re.search(r'(?m)^version = "([^"]+)"$', text)
    assert match is not None
    assert match.group(1) == __version__


def test_repository_has_no_conflict_markers():
    needles = ("<" * 7, ">" * 7)
    suffixes = {".py", ".md", ".toml", ".yml", ".yaml", ".html"}
    offenders = []
    for path in ROOT.rglob("*"):
        if not path.is_file() or path.suffix not in suffixes:
            continue
        if "archive" in path.parts or ".git" in path.parts:
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        if any(needle in text for needle in needles):
            offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_diverse_same_tool_is_not_a_loop():
    lb = LoopBuster(
        similarity_threshold=0.85,
        action_config=ActionConfig(warn_threshold=1, stop_threshold=2, escalate_threshold=3),
    )
    decisions = [lb.check("search", {"q": str(i)}) for i in range(6)]
    assert all(not decision.is_loop for decision in decisions)


def test_similar_args_still_detected():
    strategy = FuzzyRepeatStrategy(window_size=3, similarity_threshold=0.85)
    for step, rid in enumerate(
        (
            "550e8400-e29b-41d4-a716-446655440000",
            "6ba7b810-9dad-11d1-80b4-00c04fd430c8",
            "6ba7b811-9dad-11d1-80b4-00c04fd430c8",
        )
    ):
        confidence, reason = strategy.check(
            ActionRecord(tool="search", args={"q": "cat", "req_id": rid}, step=step)
        )
    assert confidence >= 0.85
    assert "Fuzzy" in reason


def test_composite_keeps_stronger_signal():
    strategy = CompositeStrategy()
    record = ActionRecord(tool="search", args={"q": "same"}, output="same", step=1)
    for step in range(4):
        record = ActionRecord(tool="search", args={"q": "same"}, output="same", step=step)
        confidence, _reason, name = strategy.check(record)
    assert confidence >= 0.5
    assert name


def test_guard_trip_is_visible_on_next_check():
    lb = LoopBuster(budget_usd=0.001, auto_halt=False)
    reason = lb.record_tokens("gpt-4o", input=100000, output=50000)
    assert reason is not None
    decision = lb.check("search", {"q": "next"})
    assert decision.should_stop
    assert decision.strategy == "BudgetCeiling"
    explanation = decision.explain(lb.action_history)
    assert explanation.root_cause == RootCause.BUDGET_HIT


def test_reset_clears_budget_and_breaker_and_adaptive_state():
    from loopbuster import BreakerAction, CircuitBreaker
    from loopbuster.types import AdaptiveActionConfig

    breaker = CircuitBreaker(max_repeats=2, action=BreakerAction.BLOCK)
    config = AdaptiveActionConfig(diversity_window=5)
    lb = LoopBuster(
        budget_usd=1.0,
        max_repeats=2,
        action_config=config,
        circuit_breaker=breaker,
        auto_halt=False,
    )
    lb.record_tokens("gpt-4o-mini", input=1000, output=1000)
    assert lb.spent_usd > 0
    lb.check("search", {"q": "same"})
    lb.check("search", {"q": "same"})
    lb.reset()
    assert lb.spent_usd == 0
    assert lb.tripped is None
    assert lb.step_count == 0
    assert config.diversity_ratio == 1.0
    assert breaker.check("search", {"q": "same"}).proceed is True


def test_negative_tokens_rejected():
    with pytest.raises(ValueError):
        estimate_cost("gpt-4o", -1, 10)
    pricing = load_default_pricing()
    pricing["gpt-4o"]["input"] = 0.01
    assert load_default_pricing()["gpt-4o"]["input"] != 0.01
    with pytest.raises(ValueError):
        estimate_cost("custom", 10, 10, pricing={"custom": {"input": 1}})


def test_invalid_threshold_and_window():
    with pytest.raises(ValueError):
        LoopBuster(similarity_threshold=1.5)
    with pytest.raises(TypeError):
        LoopBuster(similarity_threshold=True)  # type: ignore[arg-type]
    with pytest.raises(ValueError):
        LoopBuster(window_size=1)
    with pytest.raises(ValueError):
        LoopBuster(session_id="bad id")


def test_empty_report_has_stable_keys():
    report = LoopBuster().report()
    assert report["risk_score"]["overall"] == 0.0
    assert report["progress_signal"] is None


def test_strategy_window_is_honored():
    lb = LoopBuster(strategy_window=2, similarity_threshold=0.99)
    first = lb.check("search", {"q": "same"})
    second = lb.check("search", {"q": "same"})
    assert first.action == Action.ALLOW
    assert second.confidence == 1.0


def test_record_output_does_not_double_count():
    lb = LoopBuster()
    lb.check("search", {"q": "q"})
    lb.record_output("result")
    assert lb.step_count == 1
    assert lb.action_history[-1].output == "result"


def test_diversity_window_is_applied():
    from loopbuster.types import AdaptiveActionConfig

    config = AdaptiveActionConfig(diversity_window=2)
    config.record_action("a")
    config.record_action("b")
    config.record_action("c")
    assert len(config._action_history) == 2
    assert config.diversity_ratio == 1.0


def test_entropy_risk_is_high_when_one_tool_repeats():
    scorer = RiskScorer(window=6)
    for step in range(6):
        scorer.observe(ActionRecord(tool="search", args={"q": "x"}, step=step))
    assert scorer._entropy_risk() == 1.0


def test_memory_backend_rejects_bad_session_and_skips_bad_json():
    import asyncio

    backend = MemoryBackend()

    async def _roundtrip():
        await backend.append_history("sess-1", {"tool": "search"})
        history = await backend.get_history("sess-1")
        assert history == [{"tool": "search"}]
        with pytest.raises(ValueError):
            await backend.append_history("bad id", {"tool": "search"})

    asyncio.run(_roundtrip())
    assert _loads_object("{not json") is None
    assert _loads_object(json.dumps(["nope"])) is None


def test_malformed_redis_history_is_skipped():
    import asyncio

    from loopbuster.backends import RedisBackend

    class FakeRedis:
        async def lrange(self, key, start, end):
            return ["not-json", json.dumps({"tool": "search"})]

        async def rpush(self, key, value):
            self.value = value
            return 1

        async def expire(self, key, ttl):
            return True

        async def aclose(self):
            return None

    backend = RedisBackend(client=FakeRedis())

    async def _read():
        return await backend.get_history("sess")

    assert asyncio.run(_read()) == [{"tool": "search"}]


def test_sync_redis_backend_appends():
    from loopbuster.backends import SyncRedisBackend

    class FakeSync:
        def __init__(self):
            self.items = []

        def lrange(self, key, start, end):
            return list(self.items)

        def rpush(self, key, value):
            self.items.append(value)

        def expire(self, key, ttl):
            return True

        def close(self):
            return None

    client = FakeSync()
    backend = SyncRedisBackend(client=client)
    lb = LoopBuster(backend=backend, session_id="agent-1")
    lb.check("search", {"q": "paris"})
    assert len(client.items) == 1
    stored = json.loads(client.items[0])
    assert stored["tool"] == "search"
    assert stored["args"]["q"] == "paris"


def test_dashboard_registry_and_api():
    fastapi = pytest.importorskip("fastapi")
    from fastapi.testclient import TestClient

    from loopbuster.api.server import app

    reset_registry()
    lb = LoopBuster(session_id="dash-1")
    for _ in range(4):
        lb.check("search", {"q": "same"})
    data = snapshot()
    assert data["total_actions"] == 4
    client = TestClient(app)
    stats = client.get("/api/stats")
    assert stats.status_code == 200
    body = stats.json()
    assert body["total_executions"] >= 4
    logs = client.get("/api/logs")
    assert logs.status_code == 200
    assert logs.json()
    page = client.get("/")
    assert page.status_code == 200
    assert "Loopbuster" in page.text
    assert fastapi.__name__


def test_langgraph_and_crewai_and_autogen_use_real_api():
    guard = langgraph_guard(similarity_threshold=0.99)
    state = {"recent_action": "search", "args": {"q": "only-once"}}
    assert guard(state) is False

    buster = LoopBuster(
        similarity_threshold=0.99,
        action_config=ActionConfig(warn_threshold=1, stop_threshold=1, escalate_threshold=2),
    )
    updated = loopbuster_middleware(
        {"tool": "search", "args": {"q": "same"}}, buster
    )
    updated = loopbuster_middleware(
        {"tool": "search", "args": {"q": "same"}}, buster
    )
    assert updated["loop_detected"] is True
    assert updated["intervention"]

    crew = CrewAIGuardTool(buster_instance=LoopBuster(similarity_threshold=0.99))
    crew.on_step(type("Step", (), {"tool": "read", "tool_input": {"path": "a"}})())

    class Agent:
        def generate_reply(self, messages=None):
            return "ok"

    agent = Agent()
    apply_loopbuster(agent, LoopBuster())
    assert agent.generate_reply(messages=[{"name": "user", "content": "hi"}]) == "ok"
    holder = AutogenGuardAgent(name="guard")
    assert holder.name == "guard"


def test_generic_callback_respects_threshold_and_does_not_double_count():
    callback = LoopBusterCallback(similarity_threshold=0.4, window_size=4)
    callback.before_tool_call("search", {"q": "hello"})
    callback.after_tool_call("search", {"q": "hello"}, output="one")
    assert callback.buster.step_count == 1
    assert callback.buster.action_history[-1].output == "one"


def test_progress_window_distinguishes_repetition():
    signal = ProgressSignal(window=4)
    signal.record("alpha beta gamma")
    signal.record("alpha beta gamma")
    assert signal.score().gain < 0.2
