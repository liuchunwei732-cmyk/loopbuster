# Changelog

## Unreleased

### Fixed

* Removed unresolved merge conflict markers from `README.md`, `CHANGELOG.md`, `pyproject.toml`, the storage backends, and `benchmark/scenarios.py`. The project installs again.
* `pyproject.toml` optional extras are valid. `redis`, `fastapi`, and `uvicorn` stay optional and are lower-bounded. The wheel maps the `src` layout onto the `loopbuster` package.
* CI no longer ignores pytest failures. The workflow installs the dev extra, runs Ruff, mypy, and pytest, and covers Python 3.9–3.13. The 3.9 job runs on `ubuntu-24.04` because `actions/setup-python` publishes no CPython 3.9 build for Ubuntu 26.04 (`ubuntu-latest`). The release workflow tests before it builds.
* A guard trip (`BudgetCeiling`, `RepeatCallGuard`, `StateStasis`) is now visible on the next `check()` as `should_stop`. `reset()` clears guard counters, the circuit breaker, and adaptive history.
* Fuzzy repeat no longer treats “same tool, unrelated arguments” as a loop by itself. Similar arguments, including UUID- and timestamp-normalized repeats, still score high.
* `CompositeStrategy` returns the strongest strategy signal. A second, weaker strategy no longer drags a real hit down to zero.
* `window_size` is documented as the progress and risk window. `strategy_window` controls the pattern detectors, which previously ignored `window_size`.
* `AdaptiveActionConfig.diversity_window` and `RiskScorer.window` are applied to their sliding windows. Entropy risk is 1.0 when every recent action is the same tool.
* Empty `report()` dicts include `risk_score` and `progress_signal`.
* MCP `get_report` reads the real waste fields. `reset_session` clears history and keeps the configured thresholds. Tool errors no longer include traceback text.
* The dashboard reads in-process sessions, so `start_dashboard()` works without Redis. It binds to loopback, serves the HTML page, and renders log text without injecting it as HTML. Redis remains optional for histories written by `SyncRedisBackend`.
* LangGraph, CrewAI, and AutoGen adapters call `LoopBuster.check`. The generic callback honors `similarity_threshold` and does not count one tool call twice.
* Pricing tables returned by `load_default_pricing()` are deep copies. Negative token counts are rejected.
* Redis history entries are size-limited JSON. Malformed values are skipped. Session ids are restricted to a safe character set.

## [0.3.0] - 2026-06-03

### Deep detection

* **ProgressSignal** scores whether a new output adds information, so a repeated tool pattern with new content is not the same as a repeated pattern that is stuck.
* **RiskScorer** blends entropy collapse, state revisitation, and progress decay into a 0–1 risk report.
* **RootCauseAnalyzer** and `Decision.explain()` turn a decision plus action history into a cause and a suggestion.
* The engine runs progress and risk scoring on `check()`, exposes `risk_score` and `progress_signal`, and includes both in `report()`.

### Detection and packaging

* Similarity scoring masks UUIDs, timestamps, hashes, and volatile keys, and compares dict shape as well as text.
* `similarity_threshold` is forwarded to the fuzzy and stagnation strategies.
* Redis, FastAPI, and Uvicorn are optional extras. The core depends only on the standard library.
* Benchmark scenarios cover repeats, cycles, fuzzy args, stagnation, denoising, and non-loops.

## [0.2.1] - 2026-06-02

* Experimental dashboard entry point.
* Documented that the default scorer is lexical, not an embedding model, and that the dashboard was not covered by tests.

## [0.2.0] - 2026-06-01

* `AsyncLoopBuster`, adaptive thresholds, stuck reports, and an MCP server.
* UUID and timestamp normalization in the similarity scorer.
* Fixes for async context isolation and cycle-window edges.

## [0.1.0] - 2026-05-15

* Initial engine with four detection strategies, a circuit breaker, and three guards.
* No required third-party dependencies.
