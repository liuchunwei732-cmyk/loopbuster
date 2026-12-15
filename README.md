# LoopBuster

Break the infinite loops of your AI agents before they burn the token budget.

[![Python](https://img.shields.io/badge/python-3.9%2B-blue)](https://python.org)
[![License](https://img.shields.io/badge/license-MIT-green)](LICENSE)

LoopBuster is a framework-agnostic toolkit for LLM agents. It watches tool calls for exact repeats, near-duplicate arguments, cycles, and output that stops changing. Hard guards cap spend, identical retries, and frozen state. A separate risk score can warn before a full pattern has formed.

The core library uses only the Python standard library. Redis, the dashboard, and framework packages are optional.

## Install

```bash
pip install loopbuster

# optional
pip install "loopbuster[redis]"       # SyncRedisBackend / RedisBackend
pip install "loopbuster[dashboard]"   # FastAPI dashboard
pip install "loopbuster[all]"         # redis + dashboard
pip install "loopbuster[dev]"         # tests, ruff, mypy
```

There is no `mcp` extra. The MCP server is part of the core install:

```bash
python -m loopbuster.mcp_server
# or, after install: loopbuster-mcp
```

## Quick start

```python
from loopbuster import LoopBuster

with LoopBuster(budget_usd=5.0, similarity_threshold=0.85) as lb:
    for step in agent_loop(task):
        lb.record_tokens(step.model, step.input_tokens, step.output_tokens)
        decision = lb.check(tool=step.tool, args=step.args, output=step.output)
        if decision.should_stop:
            explanation = decision.explain(lb.action_history)
            print(explanation.summary)
            print(explanation.suggestion)
            break
```

`check()` returns a `Decision`. `should_warn` is true for `WARN`. `should_stop` and `is_loop` are true for `STOP` and `ESCALATE`. The library does not kill your process unless you set `auto_halt=True`, in which case a guard trip raises `TripError`.

Guards do not see tool calls unless you tell them:

| Call | Guard |
|---|---|
| `record_tokens(model, input, output)` | `BudgetCeiling` (`budget_usd=`) |
| `record_call(name, args)` | `RepeatCallGuard` (`max_repeats=`) |
| `record_state(state)` | `StateStasis` (`stasis_steps=`) |

After a guard trips, the next `check()` is a stop decision. With `auto_halt=True` the trip raises immediately.

## What it detects

| Strategy | Signal |
|---|---|
| Exact repeat | The same tool and the same arguments, consecutively |
| Fuzzy repeat | The same tool with arguments that are similar after noise removal |
| Cycle | A tool-name sequence such as A→B→C→A→B→C |
| Output stagnation | The same tool keeps returning the same text |

Fuzzy similarity mixes token Jaccard, normalized Levenshtein, and dict key/type overlap. Before scoring, UUIDs, timestamps, long hex hashes, and volatile keys (`request_id`, `timestamp`, `trace_id`, and names ending in `_id` or `_at`) are masked. Lists longer than 20 items are compared independent of order.

Calling one tool with unrelated arguments is not, by itself, a loop. A search agent that issues different queries should keep running. The risk score still rises when the tool set collapses.

`similarity_threshold` (default `0.85`) is applied to the fuzzy and stagnation strategies. `strategy_window` sets their history length (defaults 5, 5, and 4). `window_size` (default 10) is the progress and risk window, not the pattern window.

## Deep detection

```python
from loopbuster import LoopBuster, ProgressSignal

signal = ProgressSignal(window=5)
signal.record("Paris population: 2.1M")
signal.record("Tokyo population: 14M")
print(signal.score().gain)  # higher when the text is new

lb = LoopBuster()
for step in agent_loop:
    decision = lb.check(step.tool, step.args, step.output)
    risk = lb.risk_score  # None until two actions have been recorded
    if risk is not None and risk.is_warning:
        print(risk.summary)
```

`RiskScorer` blends three signals: low tool diversity, revisiting a `(tool, output)` fingerprint, and falling information gain. `Decision.explain(history)` returns a `LoopExplanation` with a `RootCause`, a summary, and a suggestion.

These scores are heuristics over text. They are not an embedding model. `EmbeddingSimilarityBackend` exists for callers who install `sentence-transformers` and pass `similarity_backend=` into `LoopBuster`. The default path does not load one.

## Guards, breaker, adaptive thresholds

```python
from loopbuster import CircuitBreaker, BreakerAction, LoopBuster
from loopbuster.types import AdaptiveActionConfig

breaker = CircuitBreaker(max_repeats=3, action=BreakerAction.BLOCK)
with LoopBuster(
    budget_usd=5.0,
    max_repeats=5,
    stasis_steps=8,
    circuit_breaker=breaker,
    action_config=AdaptiveActionConfig(),
) as lb:
    pre = lb.breaker_check(tool=step.tool, args=step.args)
    if pre.blocked:
        break
    lb.record_call(step.tool, step.args)
    decision = lb.check(tool=step.tool, args=step.args, output=step.output)
```

`breaker_check` does not increment the counter. `check()` records the call on the breaker. Call the pre-flight check first.

`AdaptiveActionConfig` tightens WARN/STOP/ESCALATE when recent action signatures are repetitive and relaxes them when they are diverse. `diversity_window` is the number of signatures kept.

`report()` returns counts, a diversity ratio, repeated signatures, a rough token-waste estimate, the risk score, and recommendations. The waste figure assumes about 500 tokens per redundant signature. It is an estimate, not a bill.

## Async

```python
from loopbuster import AsyncLoopBuster

async with AsyncLoopBuster(action_timeout=30.0, max_slow_actions=3) as lb:
    async for step in agent_async_loop():
        decision = await lb.acheck(tool=step.tool, args=step.args, output=step.output)
        if decision.should_stop:
            break
```

`action_timeout` measures the gap between `acheck` calls. A slow tool that you `await` before the next `acheck` is reported as a hung step. The first call only starts the clock.

## Framework hooks

```python
from loopbuster.integrations import langgraph_guard, CrewAIGuardTool, AutogenGuardAgent
from loopbuster.integrations import LoopBusterCallback

# LangGraph conditional edge. True means stop.
graph.add_conditional_edges(
    "agent",
    langgraph_guard(similarity_threshold=0.85),
    {True: "fallback", False: "continue"},
)

# CrewAI: call on_step with the agent step. Raises LoopIntervention on stop.
guard = CrewAIGuardTool(budget_usd=5.0)

# AutoGen: AutogenGuardAgent is a holder, not an AutoGen class.
# holder.apply(agent) wraps generate_reply.
holder = AutogenGuardAgent(name="loop_guard")

# Any loop:
callback = LoopBusterCallback(similarity_threshold=0.85)
decision = callback.before_tool_call(tool, args)
if not decision.should_stop:
    output = run_tool(tool, args)
    callback.after_tool_call(tool, args, output=output)
```

LangChain and LlamaIndex callbacks live in `loopbuster.integrations.langchain` and `loopbuster.integrations.llamaindex`. Importing those modules requires the corresponding package. `on_tool_start` / function-call start records the call; the end hook attaches output through `record_output` so the step is not counted twice.

## MCP

Tools: `check_cycle`, `get_report`, `reset_session`, `configure`.

`reset_session` clears observed history and keeps thresholds you set with `configure`. Requests are one JSON-RPC object per line on stdin.

## Dashboard and Redis

```python
lb = LoopBuster()
# ... run the agent in this process ...
lb.start_dashboard(port=8080)  # http://127.0.0.1:8080
```

The page and `/api/stats` / `/api/logs` read an in-process registry. No Redis is required for that. The default host is loopback because the API is unauthenticated.

For another process, pass a synchronous backend into the engine. Key layout matches the async client (`loopbuster:hist:<session>`, 24 hour TTL):

```python
from loopbuster.backends import SyncRedisBackend

lb = LoopBuster(backend=SyncRedisBackend("redis://localhost:6379/0"), session_id="worker-1")
```

Set `REDIS_URL` on the API process to merge those histories into `/api/logs`. `MemoryBackend` and `RedisBackend` are async (`await backend.append_history(...)`). `AsyncRedisBackend` is an alias of `RedisBackend`.

## Benchmarks

```bash
python -m benchmark.scenarios          # 20 labeled scenarios, non-zero exit on a miss
python benchmark/evaluate.py --quick   # sample of the synthetic traces
python benchmark/evaluate.py           # full synthetic set under benchmark/scenarios/
```

`benchmark/scenarios.py` is a regression suite. `benchmark/evaluate.py` scores the generated traces. Latest synthetic numbers are in [benchmark/RESULTS.md](benchmark/RESULTS.md). They are not a field measurement of your agent. The interactive walkthrough is [notebooks/loopbuster_demo.ipynb](notebooks/loopbuster_demo.ipynb).

## Layout

```
src/loopbuster/
├── engine.py            # LoopBuster.check, report, guards, dashboard hook
├── strategies.py        # four detectors + composite
├── similarity.py        # lexical similarity and denoising
├── similarity_backend.py
├── progress.py          # ProgressSignal
├── risk.py              # RiskScorer
├── explain.py           # RootCauseAnalyzer
├── guards.py
├── circuit.py
├── async_engine.py
├── decorator.py         # @buster
├── mcp_server.py
├── registry.py          # in-process dashboard snapshots
├── api/server.py
├── backends/            # MemoryBackend, RedisBackend, SyncRedisBackend
├── integrations/
└── pricing/
```

## Limitations

* The default scorer does not know that “Paris” and “the French capital” are the same fact.
* Cycle detection looks at tool names. A healthy A→B→A→B exploration can eventually trip if it repeats long enough. Raise the action thresholds or inspect `risk_score` before you hard-stop.
* `report()` prices redundant actions at a flat 500 tokens. Use `record_tokens` for real spend.
* The dashboard shows sessions that have published in this process, plus Redis only when you write with the Redis backend and set `REDIS_URL`.
* LangChain and LlamaIndex integrations are callbacks, not full framework plugins. They fail at import time if that framework is not installed.

## Development

```bash
pip install -e ".[dev]"
ruff check src tests
mypy
pytest
python -m benchmark.scenarios
```

See [CONTRIBUTING.md](CONTRIBUTING.md), [ARCHITECTURE.md](ARCHITECTURE.md), and [SECURITY.md](SECURITY.md).

## License

MIT
