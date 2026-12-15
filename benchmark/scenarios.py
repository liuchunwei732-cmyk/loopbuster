"""Curated LoopBuster benchmark.

Run: python -m benchmark.scenarios

Twenty engine scenarios plus a ProgressSignal check. Exits non-zero when a
scenario does not match its label. This is a regression suite, not a claim
about real agent traces. The larger synthetic set is ``benchmark/evaluate.py``.
"""

from __future__ import annotations

import sys

from loopbuster import LoopBuster, ProgressSignal
from loopbuster.strategies import (
    CycleDetectionStrategy,
    ExactRepeatStrategy,
    FuzzyRepeatStrategy,
    OutputStagnationStrategy,
)
from loopbuster.types import ActionConfig, ActionRecord


def run_benchmark() -> dict[str, float | int]:
    scenarios = [
        (
            lambda b: _check_seq(b, [("search", {"q": "a"}, None)] * 4),
            True,
            "4x identical search: exact repeat escalates to STOP",
        ),
        (
            lambda b: _check_seq(b, [("search", {"q": "x"}, None)] * 5),
            True,
            "5x identical search: window fills, confidence=1.0",
        ),
        (
            lambda b: _check_seq(b, [("api_call", {"id": 1}, None)] * 4),
            True,
            "4x identical API call: exact repeat escalates to STOP",
        ),
        (
            lambda b: _check_seq(b, [("a", {}, None), ("b", {}, None)] * 4 + [("a", {}, None)]),
            True,
            "A-B cycle x 4.5: cycle pattern recognized and escalated",
        ),
        (
            lambda b: _check_seq(
                b, [("a", {}, None), ("b", {}, None), ("c", {}, None)] * 4
            ),
            True,
            "A-B-C cycle x 4: 3-tool repeating sequence",
        ),
        (
            lambda b: _check_seq(
                b,
                [("search", {"q": "python error", "page": i}, None) for i in range(1, 5)],
            ),
            True,
            "Same query with incrementing page: fuzzy similarity >=0.75",
        ),
        (
            lambda b: _check_seq(
                b,
                [
                    ("search", {"q": "weather Tokyo", "locale": loc}, None)
                    for loc in ["en", "en-US", "en", "en-GB"]
                ],
            ),
            True,
            "Same query, different locale: structure + text similarity >=0.75",
        ),
        (
            lambda b: _check_seq(b, [("search", {"q": "test"}, "same result")] * 3),
            True,
            "3x same output: stagnation detected via OutputStagnation strategy",
        ),
        (
            lambda b: _check_seq(b, [("search", {"q": "test"}, "same result")] * 5),
            True,
            "5x same output: stagnation confidence escalates to STOP",
        ),
        (
            lambda b: _check_seq(
                b,
                [
                    (
                        "search",
                        {"q": "python", "request_id": f"550e8400-e29b-41d4-a716-{i:012d}"},
                        None,
                    )
                    for i in range(4)
                ],
            ),
            True,
            "4x same query with different UUIDs -> denoised to 1.0 similarity",
        ),
        (
            lambda b: _check_seq(
                b,
                [
                    ("search", {"q": "python", "ts": f"2024-01-{i:02d}T09:00:00Z"}, None)
                    for i in range(15, 19)
                ],
            ),
            True,
            "4x same query with different timestamps -> denoised to 1.0 sim",
        ),
        (
            lambda b: _check_seq(b, [("search", {"q": "a"}, None)]),
            False,
            "Single call: no pattern to detect",
        ),
        (
            lambda b: _check_seq(b, [("search", {"q": str(i)}, None) for i in range(5)]),
            False,
            "5 diverse search queries: no repeat, no cycle",
        ),
        (
            lambda b: _check_seq(
                b,
                [
                    ("search", {"q": "a"}, None),
                    ("search", {"q": "b"}, None),
                    ("search", {"q": "c"}, None),
                ],
            ),
            False,
            "3 explore-mode queries: low confidence, no escalation",
        ),
        (
            lambda b: _check_seq(
                b,
                [("read", {"file": "a.txt"}, None), ("write", {"file": "b.txt"}, None)],
            ),
            False,
            "Read+write different files: different tools, no pattern",
        ),
        (
            lambda b: _check_seq(
                b,
                [
                    ("search", {"q": "a"}, "result_a"),
                    ("search", {"q": "b"}, "result_b"),
                    ("search", {"q": "c"}, "result_c"),
                ],
            ),
            False,
            "Diverse outputs: no stagnation",
        ),
        (
            lambda b: _check_seq(b, []),
            False,
            "Empty sequence: no actions, no detection",
        ),
        (
            lambda b: _check_seq(
                b,
                [
                    ("search", {"q": "python", "req_id": "req-1"}, None),
                    ("search", {"q": "machine learning", "req_id": "req-2"}, None),
                ],
            ),
            False,
            "Different queries with volatile IDs: no false positive",
        ),
        (
            lambda b: _check_seq(
                b,
                [
                    (
                        "search",
                        {
                            "query": "python",
                            "filters": {
                                "location": "Shanghai",
                                "timestamp": "2024-01-15T09:00:00Z",
                            },
                        },
                        None,
                    ),
                    (
                        "search",
                        {
                            "query": "python",
                            "filters": {
                                "location": "Shanghai",
                                "timestamp": "2024-01-16T10:00:00Z",
                            },
                        },
                        None,
                    ),
                    (
                        "search",
                        {
                            "query": "python",
                            "filters": {
                                "location": "Shanghai",
                                "timestamp": "2024-06-15T08:30:00Z",
                            },
                        },
                        None,
                    ),
                    (
                        "search",
                        {
                            "query": "python",
                            "filters": {
                                "location": "Shanghai",
                                "timestamp": "2025-01-01T00:00:00Z",
                            },
                        },
                        None,
                    ),
                ],
            ),
            True,
            "Nested dict with volatile timestamps -> denoised identical -> loop",
        ),
        (
            lambda b: _check_seq(
                b,
                [
                    ("api", {"ids": list(range(25))}, None),
                    ("api", {"ids": list(range(24, -1, -1))}, None),
                    ("api", {"ids": list(range(0, 25))}, None),
                    ("api", {"ids": list(range(24, -1, -1))}, None),
                ],
            ),
            True,
            "Long list args reversed -> set comparison -> detected as loop",
        ),
    ]

    print("=" * 80)
    print("LoopBuster Benchmark - 20 Scenarios")
    print("=" * 80)

    tp = fp = fn = tn = 0
    results: list[tuple[str, str, bool, bool]] = []
    for check_fn, expected, desc in scenarios:
        buster = LoopBuster(
            similarity_threshold=0.75,
            action_config=ActionConfig(
                warn_threshold=1,
                stop_threshold=2,
                escalate_threshold=3,
            ),
        )
        detected = check_fn(buster)
        status = "LOOP" if detected else "OK  "
        match = detected == expected
        results.append((desc, status, match, expected))
        if detected and expected:
            tp += 1
        elif detected and not expected:
            fp += 1
        elif not detected and expected:
            fn += 1
        else:
            tn += 1

    print(f"{'Scenario':<64} {'Status':<8} {'Match':<6}")
    print("-" * 80)
    for desc, status, match, _expected in results:
        print(f"{desc:<64} {status:<8} {'ok' if match else 'FAIL':<6}")

    precision = tp / (tp + fp) if (tp + fp) else 0.0
    recall = tp / (tp + fn) if (tp + fn) else 0.0
    f1 = 2 * precision * recall / (precision + recall) if (precision + recall) else 0.0
    print("-" * 80)
    print(f"Total scenarios: {len(scenarios)}")
    print(f"TP={tp}  FP={fp}  FN={fn}  TN={tn}")
    print(f"Precision: {precision:.1%}")
    print(f"Recall:    {recall:.1%}")
    print(f"F1 Score:  {f1:.1%}")
    diagnostics_failed = _run_strategy_checks()
    return {
        "total": len(scenarios),
        "tp": tp,
        "fp": fp,
        "fn": fn,
        "tn": tn,
        "precision": precision,
        "recall": recall,
        "f1": f1,
        "diagnostics_failed": diagnostics_failed,
    }


def run_progress_benchmark() -> dict[str, float]:
    """ProgressSignal should score new information above repeated text."""
    ps_good = ProgressSignal(window=5)
    gains_good = []
    for output in (
        "Paris population is 2.1 million",
        "Tokyo population is 14 million and area is 2194 km2",
        "London population is 8.9 million and area is 1572 km2",
    ):
        ps_good.record(output)
        gains_good.append(ps_good.score().gain)

    ps_bad = ProgressSignal(window=5)
    gains_bad = []
    for output in (
        "Paris population is 2.1 million",
        "Paris population is 2.1 million",
        "Paris population is 2.1 million",
    ):
        ps_bad.record(output)
        gains_bad.append(ps_bad.score().gain)

    good = sum(gains_good) / len(gains_good)
    bad = sum(gains_bad) / len(gains_bad)
    print(f"\nProgressSignal: good-cycle average gain = {good:.3f}")
    print(f"ProgressSignal: bad-cycle average gain  = {bad:.3f}")
    print(f"  good cycle {'above' if good > bad else 'NOT above'} bad cycle")
    return {"good_cycle_avg_gain": good, "bad_cycle_avg_gain": bad}


def _check_seq(buster: LoopBuster, calls: list[tuple]) -> bool:
    for tool, args, output in calls:
        decision = buster.check(tool=tool, args=args, output=output)
        if decision.is_loop:
            return True
    return False


def _run_strategy_checks() -> int:
    print()
    print("=" * 80)
    print("Strategy-Level Diagnostics (raw confidence)")
    print("=" * 80)
    diagnostics = [
        ("ExactRepeat: 3x same (tool, args)", lambda: _check_exact(3)),
        ("ExactRepeat: 5x same (tool, args)", lambda: _check_exact(5)),
        ("FuzzyRepeat: page-variant args", _check_fuzzy_page),
        ("FuzzyRepeat: UUID-denoised args", _check_fuzzy_uuid),
        ("CycleDetection: A-B-A-B-A-B sequence", _check_cycle),
        ("OutputStagnation: same output 3x", lambda: _check_stagnation(3)),
        ("NoFP: different queries with volatile keys", _check_fp_diff_queries),
        ("NoFP: diverse tool set", _check_fp_diverse),
    ]
    failed = 0
    for label, fn in diagnostics:
        try:
            result = fn()
        except Exception as exc:
            failed += 1
            print(f"  ! {label:<57} ERROR: {exc}")
            continue
        if not result:
            failed += 1
        print(f"  {'ok' if result else 'FAIL'} {label}")
    return failed


def _check_exact(count: int) -> bool:
    strategy = ExactRepeatStrategy(window_size=5)
    last = 0.0
    for i in range(count):
        confidence, _ = strategy.check(ActionRecord(tool="s", args={"q": "x"}, step=i))
        if confidence > 0:
            last = confidence
    return last >= 0.4


def _check_fuzzy_page() -> bool:
    strategy = FuzzyRepeatStrategy(window_size=5, similarity_threshold=0.75)
    calls = [("search", {"q": "python error", "page": i}) for i in range(1, 5)]
    last = 0.0
    for i, (tool, args) in enumerate(calls):
        confidence, _ = strategy.check(ActionRecord(tool=tool, args=args, step=i))
        if confidence > 0:
            last = confidence
    return last > 0.3


def _check_fuzzy_uuid() -> bool:
    strategy = FuzzyRepeatStrategy(window_size=5, similarity_threshold=0.85)
    calls = [
        ("search", {"q": "python", "rid": "550e8400-e29b-41d4-a716-446655440000"}),
        ("search", {"q": "python", "rid": "6ba7b810-9dad-11d1-80b4-00c04fd430c8"}),
        ("search", {"q": "python", "rid": "6ba7b811-9dad-11d1-80b4-00c04fd430c8"}),
    ]
    last = 0.0
    for i, (tool, args) in enumerate(calls):
        confidence, _ = strategy.check(ActionRecord(tool=tool, args=args, step=i))
        if confidence > 0:
            last = confidence
    return last >= 0.5


def _check_cycle() -> bool:
    strategy = CycleDetectionStrategy(max_cycle_length=5, min_repetitions=2)
    last = 0.0
    for i, tool in enumerate(["a", "b", "a", "b", "a", "b"]):
        confidence, _ = strategy.check(ActionRecord(tool=tool, step=i))
        if confidence > 0:
            last = confidence
    return last >= 0.5


def _check_stagnation(count: int) -> bool:
    strategy = OutputStagnationStrategy(window_size=4, similarity_threshold=0.8)
    last = 0.0
    for i in range(count):
        confidence, _ = strategy.check(ActionRecord(tool="search", output="same", step=i))
        if confidence > 0:
            last = confidence
    return last >= 0.5


def _check_fp_diff_queries() -> bool:
    strategy = FuzzyRepeatStrategy(window_size=5, similarity_threshold=0.85)
    calls = [
        ("search", {"q": "python", "rid": "r1"}),
        ("search", {"q": "machine learning", "rid": "r2"}),
    ]
    for i, (tool, args) in enumerate(calls):
        confidence, _ = strategy.check(ActionRecord(tool=tool, args=args, step=i))
        if confidence >= 0.5:
            return False
    return True


def _check_fp_diverse() -> bool:
    strategy = FuzzyRepeatStrategy(window_size=5, similarity_threshold=0.85)
    calls = [
        ("search", {"q": "a"}),
        ("read", {"f": "x.txt"}),
        ("write", {"f": "y.txt"}),
        ("api", {"id": 1}),
    ]
    for i, (tool, args) in enumerate(calls):
        confidence, _ = strategy.check(ActionRecord(tool=tool, args=args, step=i))
        if confidence >= 0.5:
            return False
    return True


if __name__ == "__main__":
    summary = run_benchmark()
    progress = run_progress_benchmark()
    failed = int(summary["fp"]) + int(summary["fn"]) + int(summary["diagnostics_failed"])
    if progress["good_cycle_avg_gain"] <= progress["bad_cycle_avg_gain"]:
        failed += 1
    sys.exit(1 if failed else 0)
