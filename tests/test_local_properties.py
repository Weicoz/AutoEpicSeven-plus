"""Stdlib-only property-based tests with deterministic shrinking for local features.

Covers four property families with zero third-party test dependencies:
1. ``tasks/dungeon/repeat.py`` Leif budget cap (``50 * step``), OCR counter cap
   (``100 * step``), stamina conversion, and optimal counter action planning.
2. ``Combat.Combat.RepeatCombat*`` safe HTTP round-trip read/write, idempotence,
   zero cross-contamination, and strict 400 rejection on invalid inputs.
3. Multi-threaded concurrent atomic config writes/reads and fault-injected write
   interruptions preserving valid JSON and leaving no stray ``.tmp`` files.
4. ``LocalApiServer`` loopback/token/Host/proxy security invariants and
   ``StdioMcpServer`` structured error handling for malformed inputs.
"""

from __future__ import annotations

import copy
import http.client
import io
import json
import os
import random
import string
import tempfile
import threading
import time
import unittest
from collections import deque
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from typing import Any, TypeVar
from unittest.mock import Mock, patch

from deploy.Windows import atomic as atomic_mod
from module.local_api.client import LocalApiClient, LocalApiError
from module.local_api.mcp_server import TOOLS, StdioMcpServer
from module.local_api.server import (
    ARGS_JSON_PATH,
    LocalApiServer,
    get_config_data,
    update_config_data,
)
from tasks.dungeon.burnout import SERVER_REPEAT_LEIF_STAMINA
from tasks.dungeon.prepare import CombatPrepare
from tasks.dungeon.repeat import (
    SERVER_REPEAT_COUNTER_MAX_PER_STEP,
    SERVER_REPEAT_LEIF_MAX,
    CombatRepeatMixin,
    calculate_server_repeat_leif_count,
    plan_server_repeat_counter_action,
)

ROOT = Path(__file__).resolve().parents[1]
TEMPLATE_JSON_PATH = ROOT / "config" / "template.json"

T = TypeVar("T")


# =============================================================================
# Pure-stdlib property-based testing & deterministic minimal shrinker engine
# =============================================================================


class PropertyFailure(AssertionError):
    """AssertionError carrying original and deterministically shrunk counterexample."""

    def __init__(
        self,
        *,
        name: str,
        seed: int,
        trial: int,
        original_example: Any,
        shrunk_example: Any,
        shrink_steps: int,
        cause: BaseException | None,
    ) -> None:
        self.name = name
        self.seed = seed
        self.trial = trial
        self.original_example = original_example
        self.shrunk_example = shrunk_example
        self.shrink_steps = shrink_steps
        self.cause = cause
        detail = f"{type(cause).__name__}: {cause}" if cause is not None else "predicate returned False"
        super().__init__(
            f"Property {name!r} failed on trial #{trial} (seed={seed})\n"
            f"  original: {original_example!r}\n"
            f"  minimal:  {shrunk_example!r} (after {shrink_steps} shrink step(s))\n"
            f"  reason:   {detail}"
        )


def shrink_int(value: int, target: int = 0) -> Iterator[int]:
    """Yield integers strictly closer to ``target`` in deterministic order."""
    if value == target:
        return
    seen: set[int] = {value}
    diff = value - target

    # Try exact target first, then halving steps from target toward value,
    # then a single step toward target for fine boundary convergence.
    candidates: list[int] = [target]
    step = diff
    while abs(step) > 1:
        step = int(step / 2)
        candidates.append(target + step)
        candidates.append(value - step)
    candidates.append(value - (1 if diff > 0 else -1))

    # Order strictly by distance to target, breaking ties deterministically.
    candidates.sort(key=lambda c: (abs(c - target), c))
    for cand in candidates:
        if cand not in seen and abs(cand - target) < abs(diff):
            seen.add(cand)
            yield cand


def shrink_bool(value: bool) -> Iterator[bool]:
    """Shrink ``True`` to ``False``."""
    if value:
        yield False


def shrink_str(value: str, min_len: int = 0) -> Iterator[str]:
    """Yield strictly simpler strings (shorter substrings, then simpler chars)."""
    n = len(value)
    seen: set[str] = {value}

    if n > min_len:
        # Try minimal length prefix/suffix and binary chunk deletions first.
        if min_len == 0 and "" not in seen:
            seen.add("")
            yield ""
        chunk = max(1, (n - min_len) // 2)
        while chunk >= 1:
            for start in range(n - chunk + 1):
                if n - chunk < min_len:
                    continue
                cand = value[:start] + value[start + chunk :]
                if cand not in seen:
                    seen.add(cand)
                    yield cand
            if chunk == 1:
                break
            chunk //= 2

    # Shrink individual characters toward 'a' or '0' while preserving length.
    for idx, ch in enumerate(value):
        target_ch = "0" if ch.isdigit() else "a"
        if ch == target_ch:
            continue
        for cand_ch in (target_ch, chr(ord(ch) - 1) if ord(ch) > ord(target_ch) else target_ch):
            cand = value[:idx] + cand_ch + value[idx + 1 :]
            if cand not in seen and cand != value:
                seen.add(cand)
                yield cand


def shrink_sequence(
    items: list[Any] | tuple[Any, ...],
    elem_shrinker: Callable[[Any], Iterator[Any]] | None = None,
    min_len: int = 0,
) -> Iterator[Any]:
    """Yield strictly simpler lists/tuples by dropping chunks then shrinking items."""
    is_tuple = isinstance(items, tuple)
    seq = list(items)
    n = len(seq)
    shrink_elem = elem_shrinker or shrink_value

    if n > min_len:
        if min_len == 0:
            yield () if is_tuple else []
        chunk = max(1, (n - min_len) // 2)
        while chunk >= 1:
            for start in range(n - chunk + 1):
                if n - chunk < min_len:
                    continue
                cand = seq[:start] + seq[start + chunk :]
                yield tuple(cand) if is_tuple else cand
            if chunk == 1:
                break
            chunk //= 2

    for idx, item in enumerate(seq):
        for smaller in shrink_elem(item):
            cand = seq[:idx] + [smaller] + seq[idx + 1 :]
            yield tuple(cand) if is_tuple else cand


def shrink_tuple(
    values: tuple[Any, ...],
    shrinkers: tuple[Callable[[Any], Iterator[Any]], ...],
) -> Iterator[tuple[Any, ...]]:
    """Shrink fixed-arity tuples coordinate-by-coordinate."""
    for idx, (val, fn) in enumerate(zip(values, shrinkers)):
        for smaller in fn(val):
            yield values[:idx] + (smaller,) + values[idx + 1 :]


def shrink_dict(
    mapping: dict[Any, Any],
    value_shrinker: Callable[[Any], Iterator[Any]] | None = None,
    min_keys: int = 0,
) -> Iterator[dict[Any, Any]]:
    """Yield strictly simpler dicts by removing keys then shrinking values."""
    keys = list(mapping.keys())
    n = len(keys)
    shrink_val = value_shrinker or shrink_value

    if n > min_keys:
        if min_keys == 0:
            yield {}
        chunk = max(1, (n - min_keys) // 2)
        while chunk >= 1:
            for start in range(n - chunk + 1):
                if n - chunk < min_keys:
                    continue
                drop = set(keys[start : start + chunk])
                yield {k: v for k, v in mapping.items() if k not in drop}
            if chunk == 1:
                break
            chunk //= 2

    for key in keys:
        for smaller in shrink_val(mapping[key]):
            cand = dict(mapping)
            cand[key] = smaller
            yield cand


def shrink_value(value: Any) -> Iterator[Any]:
    """Generic deterministic shrinker for primitive and container values."""
    if isinstance(value, bool):
        yield from shrink_bool(value)
    elif isinstance(value, int):
        yield from shrink_int(value)
    elif isinstance(value, str):
        yield from shrink_str(value)
    elif isinstance(value, tuple):
        yield from shrink_tuple(value, tuple(shrink_value for _ in value))
    elif isinstance(value, list):
        yield from shrink_sequence(value, shrink_value)
    elif isinstance(value, dict):
        yield from shrink_dict(value, shrink_value)


def _eval_predicate(predicate: Callable[[T], Any], value: T) -> tuple[bool, BaseException | None]:
    try:
        outcome = predicate(value)
    except Exception as exc:  # noqa: BLE001
        return False, exc
    if outcome is False:
        return False, None
    return True, None


def shrink_counterexample(
    example: T,
    predicate: Callable[[T], Any],
    shrinker: Callable[[T], Iterator[T]] | None = None,
    *,
    max_steps: int = 256,
) -> tuple[T, int, BaseException | None]:
    """Deterministically reduce a failing example to a local minimum."""
    fn = shrinker or shrink_value
    current = example
    _, last_cause = _eval_predicate(predicate, current)
    steps = 0

    while steps < max_steps:
        improved = False
        for candidate in fn(current):
            passed, cause = _eval_predicate(predicate, candidate)
            if not passed:
                current = candidate
                last_cause = cause
                steps += 1
                improved = True
                break
        if not improved:
            break
    return current, steps, last_cause


def for_all(
    generator: Callable[[random.Random], T],
    predicate: Callable[[T], Any],
    *,
    trials: int = 120,
    seed: int = 20261208,
    shrinker: Callable[[T], Iterator[T]] | None = None,
    edge_cases: tuple[T, ...] | list[T] = (),
    name: str = "property",
) -> int:
    """Run ``edge_cases`` then ``trials`` random inputs; shrink deterministically on failure."""
    rng = random.Random(seed)
    total = 0

    for idx, sample in enumerate(edge_cases, start=1):
        total += 1
        passed, _ = _eval_predicate(predicate, sample)
        if not passed:
            minimal, steps, cause = shrink_counterexample(sample, predicate, shrinker)
            raise PropertyFailure(
                name=name,
                seed=seed,
                trial=-idx,
                original_example=sample,
                shrunk_example=minimal,
                shrink_steps=steps,
                cause=cause,
            )

    for trial in range(1, trials + 1):
        sample = generator(rng)
        total += 1
        passed, _ = _eval_predicate(predicate, sample)
        if not passed:
            minimal, steps, cause = shrink_counterexample(sample, predicate, shrinker)
            raise PropertyFailure(
                name=name,
                seed=seed,
                trial=trial,
                original_example=sample,
                shrunk_example=minimal,
                shrink_steps=steps,
                cause=cause,
            )

    return total


# =============================================================================
# Self-tests for the deterministic shrinker engine
# =============================================================================


class ShrinkerEngineTests(unittest.TestCase):
    """Verify the shrinker itself converges deterministically to minimal counterexamples."""

    def test_shrink_int_converges_to_exact_positive_and_negative_boundaries(self) -> None:
        minimal_pos, steps_pos, _ = shrink_counterexample(987654, lambda x: x < 74, shrink_int)
        self.assertEqual(minimal_pos, 74)
        self.assertGreater(steps_pos, 0)

        minimal_neg, steps_neg, _ = shrink_counterexample(-54321, lambda x: x > -17, shrink_int)
        self.assertEqual(minimal_neg, -17)
        self.assertGreater(steps_neg, 0)

    def test_shrink_tuple_finds_minimal_step_and_maximum_pair(self) -> None:
        # Property: whenever step >= 2, maximum <= 100 * step.
        # Minimal counterexample for (step, maximum) with step >= 2 is (2, 201).
        def shrink_pair(pair: tuple[int, int]) -> Iterator[tuple[int, int]]:
            return shrink_tuple(pair, (lambda s: shrink_int(s, target=1), shrink_int))

        minimal, _, _ = shrink_counterexample(
            (7, 98765),
            lambda p: not (p[0] >= 2 and p[1] > 100 * p[0]),
            shrink_pair,
        )
        self.assertEqual(minimal, (2, 201))

    def test_shrink_string_isolates_single_trigger_character(self) -> None:
        minimal, _, _ = shrink_counterexample(
            "prefix-noise-X-suffix-noise",
            lambda s: "X" not in s,
            shrink_str,
        )
        self.assertEqual(minimal, "X")

    def test_shrink_dict_drops_irrelevant_keys_and_minimizes_offending_value(self) -> None:
        sample: dict[str, Any] = {"keep": 1, "offender": 999, "extra_a": "noise", "extra_b": True}
        minimal, _, _ = shrink_counterexample(
            sample,
            lambda d: d.get("offender", 0) < 50,
            shrink_dict,
        )
        self.assertEqual(minimal, {"offender": 50})

    def test_for_all_raises_deterministic_property_failure(self) -> None:
        def gen(rng: random.Random) -> tuple[int, int]:
            return rng.randint(2, 20), rng.randint(500, 5000)

        def prop(pair: tuple[int, int]) -> bool:
            step, val = pair
            return step < 2 or val <= 100 * step

        with self.assertRaises(PropertyFailure) as first:
            for_all(gen, prop, trials=20, seed=42, name="demo-cap")
        with self.assertRaises(PropertyFailure) as second:
            for_all(gen, prop, trials=20, seed=42, name="demo-cap")

        self.assertEqual(first.exception.original_example, second.exception.original_example)
        self.assertEqual(first.exception.shrunk_example, (2, 201))
        self.assertEqual(first.exception.shrunk_example, second.exception.shrunk_example)
        self.assertIn("minimal:  (2, 201)", str(first.exception))


# =============================================================================
# Family 1: repeat.py maximum & step boundary properties
# =============================================================================


class _FakeClickDevice:
    def __init__(self, clicks: list[tuple[str, int]]) -> None:
        self._clicks = clicks

    def multi_click(self, button: Any, n: int = 1, interval: tuple[float, float] = (0.2, 0.3)) -> None:
        del interval
        self._clicks.append((button.name, n))


class _RepeatStepHarness(CombatRepeatMixin, CombatPrepare):
    """Lightweight offline harness exercising real CombatRepeatMixin methods."""

    def __init__(
        self,
        *,
        step: int | None = 1,
        configured: Any = 1,
        ocr_counter: tuple[int, int] = (1, 50),
        domain: str = "Hunt",
        grade: str = "Hell",
    ) -> None:
        self._override_step = step
        self._domain = domain
        self._grade = grade
        self._ocr_counter = ocr_counter
        self.config = SimpleNamespace(Combat_RepeatCombatLeifCount=configured)
        self.clicks: list[tuple[str, int]] = []
        self.device = _FakeClickDevice(self.clicks)

    def _dungeon_domain(self) -> str:
        return self._domain

    def _combat_grade(self) -> str:
        return self._grade

    def _repeat_leif_step(self) -> int:
        if self._override_step is not None:
            return self._override_step
        return super()._repeat_leif_step()

    def _ocr_repeat_leif_counter(self) -> tuple[int, int]:
        return self._ocr_counter

    def appear(self, button: Any, interval: float = 0) -> bool:
        del button, interval
        return True

    def appear_then_click(self, button: Any, interval: float = 0) -> bool:
        del interval
        self.clicks.append((button.name, 1))
        return True

    def interval_is_reached(self, button: Any, interval: float = 0) -> bool:
        del button, interval
        return True

    def interval_reset(self, button: Any, interval: float = 0) -> None:
        del button, interval


class RepeatMaximumAndStepPropertyTests(unittest.TestCase):
    """Property tests for repeat.py budget cap, OCR counter cap, and click planner."""

    def test_constants_and_step_scaled_caps(self) -> None:
        self.assertEqual(SERVER_REPEAT_LEIF_MAX, 50)
        self.assertEqual(SERVER_REPEAT_COUNTER_MAX_PER_STEP, 100)

        # Real domain/grade mapping: Dimensional Hunt uses step=2, all others step=1.
        dim = _RepeatStepHarness(step=None, domain="Hunt", grade="Dimensional")
        self.assertEqual(dim._repeat_leif_step(), 2)
        self.assertEqual(dim._repeat_leif_budget_max(), 100)
        self.assertEqual(dim._repeat_leif_counter_max(), 200)

        for domain, grade in (
            ("Hunt", "Hell"),
            ("Hunt", "13"),
            ("SpiritAltar", "Dimensional"),
            ("SpiritAltar", "Hell"),
            ("Episode", "Normal"),
        ):
            normal = _RepeatStepHarness(step=None, domain=domain, grade=grade)
            self.assertEqual(normal._repeat_leif_step(), 1)
            self.assertEqual(normal._repeat_leif_budget_max(), 50)
            self.assertEqual(normal._repeat_leif_counter_max(), 100)

        # Arbitrary positive step scaling property.
        for_all(
            lambda rng: rng.randint(1, 32),
            lambda step: (
                _RepeatStepHarness(step=step)._repeat_leif_budget_max() == 50 * step
                and _RepeatStepHarness(step=step)._repeat_leif_counter_max() == 100 * step
            ),
            trials=100,
            seed=101,
            edge_cases=(1, 2, 3, 4, 5, 10, 16, 32),
            name="repeat-step-scaled-caps",
        )

    def test_budget_cap_and_step_alignment_property(self) -> None:
        edge_budgets = (-100, -1, 0, 1, 2, 3, 49, 50, 51, 74, 75, 100, 101, 200, 201, 10_000)
        edge_cases = [(step, b) for step in (1, 2, 3, 4) for b in edge_budgets]

        def gen(rng: random.Random) -> tuple[int, int]:
            step = rng.choice([1, 2, 3, 4, rng.randint(5, 12)])
            bucket = rng.randint(0, 3)
            if bucket == 0:
                budget = rng.randint(-500, 0)
            elif bucket == 1:
                budget = rng.randint(1, 50 * step)
            elif bucket == 2:
                budget = rng.randint(50 * step + 1, 50 * step + 500)
            else:
                budget = rng.randint(50 * step + 501, 100_000)
            return step, budget

        def prop(sample: tuple[int, int]) -> None:
            step, budget = sample
            harness = _RepeatStepHarness(step=step, configured=budget)
            actual = harness._repeat_combat_leif_count()
            budget_max = 50 * step

            # <= 0 forbids Leif spend (returns 0); positive values stay aligned in [step, 50 * step].
            self.assertGreaterEqual(actual, 0)
            self.assertLessEqual(actual, budget_max)
            self.assertEqual(actual % step, 0)

            if budget <= 0:
                self.assertEqual(actual, 0)
            elif budget <= budget_max:
                # Valid budget in (0, 50 * step] is never falsely clamped to 50.
                expected = max(budget, step) // step * step
                self.assertEqual(actual, expected)
            else:
                self.assertEqual(actual, budget_max)

        for_all(
            gen,
            prop,
            trials=250,
            seed=102,
            edge_cases=edge_cases,
            shrinker=lambda p: shrink_tuple(p, (lambda s: shrink_int(s, target=1), shrink_int)),
            name="repeat-budget-cap-50-times-step",
        )

        # Explicit Dimensional Hunt regression checks (<=0 -> 0, 74 & 100 never misclamped).
        for budget, expected in ((74, 74), (100, 100), (101, 100), (0, 0), (-5, 0), ("bad", 2), (None, 2)):
            h = _RepeatStepHarness(step=None, domain="Hunt", grade="Dimensional", configured=budget)
            self.assertEqual(h._repeat_combat_leif_count(), expected)

    def test_ocr_counter_accepts_all_valid_ranges_up_to_100_times_step(self) -> None:
        # Include explicit Dimensional Hunt high-cap cases (74, 100, 200).
        edge_cases: list[tuple[int, int, int, int]] = [
            (1, 1, 1, 1),
            (1, 50, 50, 50),
            (1, 74, 100, 74),
            (1, 100, 100, 100),
            (2, 2, 74, 24),
            (2, 74, 74, 74),
            (2, 2, 100, 100),
            (2, 100, 100, 100),
            (2, 2, 200, 100),
            (2, 200, 200, 200),
            (2, 74, 75, 76),
            (3, 3, 300, 150),
            (4, 8, 400, 399),
        ]

        def gen(rng: random.Random) -> tuple[int, int, int, int]:
            step = rng.choice([1, 2, 3, 4, rng.randint(5, 10)])
            counter_max = 100 * step
            maximum = rng.randint(step, counter_max)
            max_multiple = maximum // step
            current = rng.randint(1, max_multiple) * step
            requested = rng.choice([
                -10,
                0,
                1,
                step,
                current,
                maximum,
                rng.randint(1, counter_max + 50),
            ])
            return step, current, maximum, requested

        def prop(sample: tuple[int, int, int, int]) -> None:
            step, current, maximum, requested = sample
            harness = _RepeatStepHarness(step=step, ocr_counter=(current, maximum))
            if requested <= 0:
                self.assertFalse(harness._ensure_repeat_leif_count(requested))
                self.assertFalse(hasattr(harness, "_repeat_combat_prepared_leif_count"))
                self.assertEqual(harness.clicks, [])
                return

            aligned_max = maximum // step * step
            expected_target = min(max(requested, step), aligned_max) // step * step

            confirmed = harness._ensure_repeat_leif_count(requested)
            if current == expected_target:
                self.assertTrue(confirmed)
                self.assertEqual(harness._repeat_combat_prepared_leif_count, expected_target)
                self.assertEqual(harness.clicks, [])
            else:
                self.assertFalse(confirmed)
                self.assertFalse(hasattr(harness, "_repeat_combat_prepared_leif_count"))
                # Must NOT silently reject valid counters: exactly one planned action must fire.
                self.assertEqual(len(harness.clicks), 1)
                action = plan_server_repeat_counter_action(current, expected_target, aligned_max, step)
                btn_name, n_clicks = harness.clicks[0]
                if action == "minimum":
                    self.assertEqual((btn_name, n_clicks), ("REPEAT_COMBAT_TIMES_MINIMUM", 1))
                elif action == "maximum":
                    self.assertEqual((btn_name, n_clicks), ("REPEAT_COMBAT_TIMES_MAX", 1))
                else:
                    expected_btn = (
                        "REPEAT_COMBAT_TIMES_PLUS"
                        if expected_target > current
                        else "REPEAT_COMBAT_TIMES_MINUS"
                    )
                    self.assertEqual((btn_name, n_clicks), (expected_btn, abs(expected_target - current) // step))

        for_all(
            gen,
            prop,
            trials=300,
            seed=103,
            edge_cases=edge_cases,
            shrinker=lambda t: shrink_tuple(
                t,
                (lambda s: shrink_int(s, target=1), shrink_int, shrink_int, shrink_int),
            ),
            name="repeat-ocr-counter-valid-acceptance",
        )

    def test_ocr_counter_rejects_all_invalid_counters_with_zero_clicks(self) -> None:
        edge_cases: list[tuple[int, int, int, int]] = [
            (1, 0, 50, 10),
            (1, -1, 50, 10),
            (1, 1, 0, 10),
            (1, 1, -1, 10),
            (1, 51, 50, 10),
            (1, 1, 101, 10),
            (1, 100, 101, 10),
            (2, 0, 74, 24),
            (2, 1, 74, 24),
            (2, 3, 74, 24),
            (2, 76, 74, 24),
            (2, 2, 1, 24),
            (2, 2, 201, 24),
            (2, 200, 201, 24),
            (2, 2, 999, 24),
            (3, 2, 300, 30),
            (3, 4, 300, 30),
            (3, 3, 301, 30),
        ]

        def gen(rng: random.Random) -> tuple[int, int, int, int]:
            step = rng.choice([1, 2, 3, 4, rng.randint(5, 10)])
            counter_max = 100 * step
            reason = rng.randint(0, 4)
            if reason == 0:
                # Non-positive current or maximum
                current = rng.randint(-100, 0)
                maximum = rng.randint(-100, counter_max)
            elif reason == 1:
                # 0 < current < step (when step == 1, fall back to current <= 0)
                current = rng.randint(1, step - 1) if step > 1 else 0
                maximum = rng.randint(step, counter_max)
            elif reason == 2:
                # current > maximum
                maximum = rng.randint(0, counter_max)
                current = maximum + rng.randint(1, 50)
            elif reason == 3:
                # maximum > 100 * step
                maximum = rng.randint(counter_max + 1, counter_max + 5000)
                current = rng.randint(1, 100) * step
            else:
                # current % step != 0 (when step == 1, force maximum > 100)
                if step > 1:
                    maximum = rng.randint(step, counter_max)
                    base = rng.randint(1, max(1, maximum // step)) * step
                    offset = rng.randint(1, step - 1)
                    current = base + offset
                    if current > maximum:
                        current = max(1, base - offset)
                else:
                    maximum = rng.randint(101, 5000)
                    current = rng.randint(1, 100)
            requested = rng.randint(1, counter_max)
            return step, current, maximum, requested

        def prop(sample: tuple[int, int, int, int]) -> None:
            step, current, maximum, requested = sample
            # Precondition: sample must genuinely violate the counter guard.
            is_valid = (step <= current <= maximum <= 100 * step) and (current % step == 0)
            self.assertFalse(is_valid, f"generator produced valid counter {sample!r}")

            harness = _RepeatStepHarness(step=step, ocr_counter=(current, maximum))
            self.assertFalse(harness._ensure_repeat_leif_count(requested))
            self.assertEqual(harness.clicks, [])
            self.assertFalse(hasattr(harness, "_repeat_combat_prepared_leif_count"))

        for_all(
            gen,
            prop,
            trials=300,
            seed=104,
            edge_cases=edge_cases,
            shrinker=lambda t: shrink_tuple(
                t,
                (lambda s: shrink_int(s, target=1), shrink_int, shrink_int, shrink_int),
            ),
            name="repeat-ocr-counter-invalid-rejection",
        )

    def test_calculate_server_repeat_leif_count_bounds_and_monotonicity(self) -> None:
        edge_cases = [
            (-100, 50),
            (0, 50),
            (79, 50),
            (80, 50),
            (8000, 50),
            (8000, 0),
            (8000, -1),
            (8000, 74),
            (8000, 100),
            (16000, 200),
        ]

        def gen(rng: random.Random) -> tuple[int, int]:
            stamina = rng.choice([-100, -1, 0, rng.randint(1, 30_000)])
            maximum = rng.choice([-10, -1, 0, 1, 50, 74, 100, 200, rng.randint(1, 500)])
            return stamina, maximum

        def prop(sample: tuple[int, int]) -> None:
            stamina, maximum = sample
            result = calculate_server_repeat_leif_count(stamina, maximum=maximum)
            self.assertGreaterEqual(result, 0)
            self.assertLessEqual(result, max(maximum, 0))
            self.assertLessEqual(result, max(stamina, 0) // SERVER_REPEAT_LEIF_STAMINA)
            self.assertEqual(result, min(max(stamina, 0) // SERVER_REPEAT_LEIF_STAMINA, max(maximum, 0)))

            # Monotonicity in stamina and maximum.
            self.assertGreaterEqual(
                calculate_server_repeat_leif_count(stamina + SERVER_REPEAT_LEIF_STAMINA, maximum=maximum),
                result,
            )
            self.assertGreaterEqual(
                calculate_server_repeat_leif_count(stamina, maximum=maximum + 1),
                result,
            )

        for_all(
            gen,
            prop,
            trials=250,
            seed=105,
            edge_cases=edge_cases,
            name="calculate-server-repeat-leif-count",
        )

    def test_plan_server_repeat_counter_action_optimality_and_invalid_step(self) -> None:
        edge_cases = [
            (1, 1, 1, 1),
            (1, 1, 50, 50),
            (2, 2, 46, 50),
            (2, 50, 6, 50),
            (2, 24, 14, 50),
            (2, 2, 74, 74),
            (2, 2, 200, 200),
            (3, 6, 297, 300),
        ]

        def gen_valid(rng: random.Random) -> tuple[int, int, int, int]:
            step = rng.choice([1, 2, 3, 4, rng.randint(5, 10)])
            max_units = rng.randint(1, 100)
            maximum = max_units * step
            current = rng.randint(1, max_units) * step
            target = rng.randint(1, max_units) * step
            return step, current, target, maximum

        def prop_optimal(sample: tuple[int, int, int, int]) -> None:
            step, current, target, maximum = sample
            action = plan_server_repeat_counter_action(current, target, maximum, step=step)
            costs = {
                "adjust": abs(target - current) // step,
                "minimum": 1 + (target - step) // step,
                "maximum": 1 + (maximum - target) // step,
            }
            self.assertIn(action, costs)
            self.assertEqual(costs[action], min(costs.values()))
            if current == target:
                self.assertEqual(action, "adjust")

            # Applying the action reaches target in at most 2 planner transitions.
            if action == "minimum":
                next_cur = step
            elif action == "maximum":
                next_cur = maximum
            else:
                next_cur = target
            self.assertGreaterEqual(next_cur, step)
            self.assertLessEqual(next_cur, maximum)
            self.assertEqual(next_cur % step, 0)
            if next_cur != target:
                second = plan_server_repeat_counter_action(next_cur, target, maximum, step=step)
                self.assertEqual(second, "adjust")

        for_all(
            gen_valid,
            prop_optimal,
            trials=300,
            seed=106,
            edge_cases=edge_cases,
            shrinker=lambda t: shrink_tuple(
                t,
                (lambda s: shrink_int(s, target=1), shrink_int, shrink_int, shrink_int),
            ),
            name="plan-counter-action-optimality",
        )

        # Non-positive step must always raise ValueError.
        def gen_bad_step(rng: random.Random) -> tuple[int, int, int, int]:
            return (
                rng.randint(-100, 0),
                rng.randint(0, 100),
                rng.randint(0, 100),
                rng.randint(0, 200),
            )

        def prop_bad_step(sample: tuple[int, int, int, int]) -> None:
            step, current, target, maximum = sample
            with self.assertRaises(ValueError):
                plan_server_repeat_counter_action(current, target, maximum, step=step)

        for_all(
            gen_bad_step,
            prop_bad_step,
            trials=100,
            seed=107,
            edge_cases=[(0, 2, 4, 50), (-1, 2, 4, 50), (-2, 2, 74, 74), (-999, 1, 1, 1)],
            name="plan-counter-action-nonpositive-step",
        )


# =============================================================================
# Family 2: Combat.Combat.RepeatCombat* config safe read/write properties
# =============================================================================


EXPECTED_REPEAT_COMBAT_KEYS = (
    "RepeatCombatLeifCount",
    "RepeatCombatPrioritizeStamina",
    "RepeatCombatGearMode",
    "RepeatCombatEquipmentScore",
    "RepeatCombatHeroSpeedFilter",
    "RepeatCombatHeroSpeed",
    "RepeatCombatLegendarySpeedFilter",
    "RepeatCombatLegendarySpeed",
    "RepeatCombatFlatMainStatExceptSpeed",
    "RepeatCombatExcludeOtherworldLegendary",
)


def _load_repeat_combat_schema() -> dict[str, dict[str, Any]]:
    args_json = json.loads(ARGS_JSON_PATH.read_text(encoding="utf-8"))
    combat_group = args_json["Combat"]["Combat"]
    return {k: v for k, v in combat_group.items() if k.startswith("RepeatCombat")}


def _encode_bool_variant(rng: random.Random, value: bool) -> Any:
    variants = (
        [True, 1, "true", "TRUE", " 1 ", "yes", "Yes", "on", "ON"]
        if value
        else [False, 0, "false", "FALSE", " 0 ", "no", "No", "off", "OFF"]
    )
    return rng.choice(variants)


def _encode_int_variant(rng: random.Random, value: int) -> Any:
    return rng.choice([value, str(value), f" {value} "])


class CombatConfigRoundTripPropertyTests(unittest.TestCase):
    """HTTP round-trip safety, idempotence, isolation, and 400 validation properties."""

    def setUp(self) -> None:
        self.schema = _load_repeat_combat_schema()
        self.token = "prop-test-token-combat-config-0123456789"
        self.server = LocalApiServer(host="127.0.0.1", port=0, token=self.token)
        self.server.start()
        self.client = LocalApiClient(base_url=self.server.url, token=self.token)
        self.addCleanup(self.client.close)
        self.addCleanup(self.server.stop)

    def test_args_json_contains_all_ten_repeat_combat_keys(self) -> None:
        self.assertEqual(tuple(self.schema.keys()), EXPECTED_REPEAT_COMBAT_KEYS)
        self.assertEqual(len(self.schema), 10)
        self.assertEqual(self.schema["RepeatCombatGearMode"]["option"], ["Sell", "Extract"])
        self.assertEqual(self.schema["RepeatCombatEquipmentScore"]["option"], [22, 24, 26, 28, 30, 32])
        self.assertEqual(self.schema["RepeatCombatHeroSpeed"]["option"], [2, 3, 4])
        self.assertEqual(self.schema["RepeatCombatLegendarySpeed"]["option"], [2, 3, 4, 5])

    def test_repeat_combat_http_roundtrip_idempotence_and_isolation(self) -> None:
        template = json.loads(TEMPLATE_JSON_PATH.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_name = "prop_combat_cfg"
            cfg_path = Path(tmpdir) / f"{cfg_name}.json"
            cfg_path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")

            def gen(rng: random.Random) -> tuple[dict[str, Any], dict[str, Any], bool]:
                count = rng.randint(1, len(EXPECTED_REPEAT_COMBAT_KEYS))
                chosen = rng.sample(EXPECTED_REPEAT_COMBAT_KEYS, k=count)
                raw_fields: dict[str, Any] = {}
                expected_fields: dict[str, Any] = {}
                for key in chosen:
                    spec = self.schema[key]
                    default = spec["value"]
                    options = spec.get("option")
                    if isinstance(default, bool):
                        canonical_bool = rng.choice([True, False])
                        raw_fields[key] = _encode_bool_variant(rng, canonical_bool)
                        expected_fields[key] = canonical_bool
                    elif isinstance(options, list):
                        picked = rng.choice(options)
                        expected_fields[key] = picked
                        raw_fields[key] = _encode_int_variant(rng, picked) if isinstance(picked, int) else picked
                    else:
                        canonical_int = rng.choice([1, 2, 24, 50, 74, 100, rng.randint(1, 200)])
                        expected_fields[key] = canonical_int
                        raw_fields[key] = _encode_int_variant(rng, canonical_int)
                use_nested = rng.choice([True, False])
                return raw_fields, expected_fields, use_nested

            # Explicit edge case covering all 10 keys simultaneously in string/mixed forms.
            full_10_raw = {
                "RepeatCombatLeifCount": "74",
                "RepeatCombatPrioritizeStamina": "off",
                "RepeatCombatGearMode": "Sell",
                "RepeatCombatEquipmentScore": "32",
                "RepeatCombatHeroSpeedFilter": "0",
                "RepeatCombatHeroSpeed": "3",
                "RepeatCombatLegendarySpeedFilter": "yes",
                "RepeatCombatLegendarySpeed": "5",
                "RepeatCombatFlatMainStatExceptSpeed": "FALSE",
                "RepeatCombatExcludeOtherworldLegendary": "true",
            }
            full_10_expected = {
                "RepeatCombatLeifCount": 74,
                "RepeatCombatPrioritizeStamina": False,
                "RepeatCombatGearMode": "Sell",
                "RepeatCombatEquipmentScore": 32,
                "RepeatCombatHeroSpeedFilter": False,
                "RepeatCombatHeroSpeed": 3,
                "RepeatCombatLegendarySpeedFilter": True,
                "RepeatCombatLegendarySpeed": 5,
                "RepeatCombatFlatMainStatExceptSpeed": False,
                "RepeatCombatExcludeOtherworldLegendary": True,
            }

            with (
                patch("module.local_api.server._list_instances", return_value=[cfg_name]),
                patch("module.local_api.server.filepath_config", return_value=str(cfg_path)),
            ):

                def prop(sample: tuple[dict[str, Any], dict[str, Any], bool]) -> None:
                    raw_fields, expected_fields, use_nested = sample
                    before_full = json.loads(cfg_path.read_text(encoding="utf-8"))
                    before_snapshot = copy.deepcopy(before_full)

                    if use_nested:
                        payload: dict[str, Any] = {"Combat": {"Combat": raw_fields}}
                    else:
                        payload = {f"Combat.Combat.{k}": v for k, v in raw_fields.items()}

                    written = self.client.update_config(payload, config=cfg_name)
                    self.assertEqual(written["config"], cfg_name)
                    for key, exp_val in expected_fields.items():
                        got_val = written["updated"][f"Combat.Combat.{key}"]
                        self.assertEqual(got_val, exp_val)
                        self.assertIs(type(got_val), type(exp_val))

                    # Read back via two-segment get_config(config=..., task="Combat").
                    read_back = self.client.get_config(config=cfg_name, task="Combat")
                    self.assertEqual(set(read_back.keys()), {"config", "task", "data"})
                    self.assertEqual(read_back["config"], cfg_name)
                    self.assertEqual(read_back["task"], "Combat")
                    combat_group = read_back["data"]["Combat"]
                    for key, exp_val in expected_fields.items():
                        self.assertEqual(combat_group[key], exp_val)
                        self.assertIs(type(combat_group[key]), type(exp_val))

                    bytes_after_first = cfg_path.read_bytes()

                    # Idempotence: writing the read-back values again yields identical data & bytes.
                    rewrite_payload = {
                        f"Combat.Combat.{k}": combat_group[k] for k in EXPECTED_REPEAT_COMBAT_KEYS
                    }
                    self.client.update_config(rewrite_payload, config=cfg_name)
                    read_back_again = self.client.get_config(config=cfg_name, task="Combat")
                    self.assertEqual(read_back_again, read_back)
                    self.assertEqual(cfg_path.read_bytes(), bytes_after_first)

                    # Zero cross-contamination outside Combat.Combat target keys.
                    after_full = json.loads(bytes_after_first.decode("utf-8"))
                    self.assertEqual(set(after_full.keys()), set(before_snapshot.keys()))
                    for task_name in before_snapshot:
                        if task_name != "Combat":
                            self.assertEqual(
                                json.dumps(after_full[task_name], sort_keys=True),
                                json.dumps(before_snapshot[task_name], sort_keys=True),
                            )

                    self.assertEqual(set(after_full["Combat"].keys()), set(before_snapshot["Combat"].keys()))
                    for group_name in before_snapshot["Combat"]:
                        if group_name != "Combat":
                            self.assertEqual(
                                json.dumps(after_full["Combat"][group_name], sort_keys=True),
                                json.dumps(before_snapshot["Combat"][group_name], sort_keys=True),
                            )

                    for key, old_val in before_snapshot["Combat"]["Combat"].items():
                        if key not in expected_fields:
                            self.assertEqual(after_full["Combat"]["Combat"][key], old_val)

                for_all(
                    gen,
                    prop,
                    trials=60,
                    seed=201,
                    edge_cases=[
                        (full_10_raw, full_10_expected, False),
                        (full_10_raw, full_10_expected, True),
                    ],
                    name="combat-repeat-config-roundtrip-idempotent-isolated",
                )

    def test_invalid_repeat_combat_updates_return_400_without_disk_mutation(self) -> None:
        template = json.loads(TEMPLATE_JSON_PATH.read_text(encoding="utf-8"))

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_name = "prop_combat_invalid"
            cfg_path = Path(tmpdir) / f"{cfg_name}.json"
            cfg_path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")

            edge_cases: list[dict[str, Any]] = [
                {},
                {"Combat": {}},
                {"Combat": {"Combat": {}}},
                {"Combat.Combat.RepeatCombatGearMode": "Destroy"},
                {"Combat.Combat.RepeatCombatEquipmentScore": 25},
                {"Combat.Combat.RepeatCombatHeroSpeed": 9},
                {"Combat.Combat.RepeatCombatLegendarySpeed": 1},
                {"Combat.Combat.RepeatCombatLeifCount": True},
                {"Combat.Combat.RepeatCombatLeifCount": "not_an_int"},
                {"Combat.Combat.RepeatCombatPrioritizeStamina": "maybe"},
                {"Combat.Combat.RepeatCombatPrioritizeStamina": 2},
                {"Combat.Combat.RepeatCombatNonExistent": 1},
                {"Combat.RepeatCombatGearMode": "Sell"},
                # Mixed valid + invalid in same batch must roll back atomically.
                {
                    "Combat.Combat.RepeatCombatGearMode": "Sell",
                    "Combat.Combat.RepeatCombatEquipmentScore": 999,
                },
            ]

            def gen(rng: random.Random) -> dict[str, Any]:
                kind = rng.randint(0, 5)
                if kind == 0:
                    # Invalid enum option
                    key, bad_val = rng.choice([
                        ("RepeatCombatGearMode", rng.choice(["Delete", "sell", "EXTRACT", "", 123])),
                        ("RepeatCombatEquipmentScore", rng.choice([0, 20, 23, 25, 27, 34, 99, "25"])),
                        ("RepeatCombatHeroSpeed", rng.choice([-1, 0, 1, 5, 10, "5"])),
                        ("RepeatCombatLegendarySpeed", rng.choice([-1, 0, 1, 6, 10, "6"])),
                    ])
                    return {f"Combat.Combat.{key}": bad_val}
                if kind == 1:
                    # Invalid integer value (bool, non-numeric str, float, None, list)
                    key = rng.choice([
                        "RepeatCombatLeifCount",
                        "RepeatCombatEquipmentScore",
                        "RepeatCombatHeroSpeed",
                        "RepeatCombatLegendarySpeed",
                    ])
                    bad_val = rng.choice([True, False, "abc", "12.5", "", 3.14, None, [2]])
                    return {f"Combat.Combat.{key}": bad_val}
                if kind == 2:
                    # Invalid boolean value
                    key = rng.choice([
                        "RepeatCombatPrioritizeStamina",
                        "RepeatCombatHeroSpeedFilter",
                        "RepeatCombatLegendarySpeedFilter",
                        "RepeatCombatFlatMainStatExceptSpeed",
                        "RepeatCombatExcludeOtherworldLegendary",
                    ])
                    bad_val = rng.choice(["maybe", "2", "", 2, -1, 0.5, None, []])
                    return {f"Combat.Combat.{key}": bad_val}
                if kind == 3:
                    # Unknown key or wrong segment count
                    suffix = "".join(rng.choices(string.ascii_letters, k=rng.randint(3, 10)))
                    return rng.choice([
                        {f"Combat.Combat.RepeatCombat{suffix}": 1},
                        {f"Combat.RepeatCombat{suffix}": 1},
                        {f"Combat.Combat.RepeatCombatGearMode.{suffix}": "Sell"},
                    ])
                if kind == 4:
                    # Empty nested dict
                    return rng.choice([{}, {"Combat": {}}, {"Combat": {"Combat": {}}}])
                # Atomic mixed batch: one valid key + one invalid key
                return {
                    "Combat.Combat.RepeatCombatGearMode": rng.choice(["Sell", "Extract"]),
                    "Combat.Combat.RepeatCombatLeifCount": rng.choice(["bad", True, None]),
                }

            with (
                patch("module.local_api.server._list_instances", return_value=[cfg_name]),
                patch("module.local_api.server.filepath_config", return_value=str(cfg_path)),
            ):

                def prop(bad_updates: dict[str, Any]) -> None:
                    before_bytes = cfg_path.read_bytes()
                    with self.assertRaises(LocalApiError) as ctx:
                        self.client.update_config(bad_updates, config=cfg_name)
                    self.assertEqual(ctx.exception.status, 400)
                    self.assertEqual(cfg_path.read_bytes(), before_bytes)

                for_all(
                    gen,
                    prop,
                    trials=60,
                    seed=202,
                    edge_cases=edge_cases,
                    shrinker=shrink_dict,
                    name="combat-repeat-config-invalid-400",
                )


# =============================================================================
# Family 3: Atomic config write concurrency & fault-interruption properties
# =============================================================================


@dataclass(frozen=True)
class _AtomicCommitSnapshot:
    leif: int
    mode: str
    score: int
    hero_speed: int
    legendary_speed: int
    prioritize: bool

    @classmethod
    def from_commit_id(cls, commit_id: int) -> _AtomicCommitSnapshot:
        return cls(
            leif=commit_id,
            mode="Sell" if commit_id % 2 == 0 else "Extract",
            score=(22, 24, 26, 28, 30, 32)[commit_id % 6],
            hero_speed=(2, 3, 4)[commit_id % 3],
            legendary_speed=(2, 3, 4, 5)[commit_id % 4],
            prioritize=bool(commit_id % 2),
        )

    @classmethod
    def from_combat_group(cls, group: dict[str, Any]) -> _AtomicCommitSnapshot:
        return cls(
            leif=group["RepeatCombatLeifCount"],
            mode=group["RepeatCombatGearMode"],
            score=group["RepeatCombatEquipmentScore"],
            hero_speed=group["RepeatCombatHeroSpeed"],
            legendary_speed=group["RepeatCombatLegendarySpeed"],
            prioritize=group["RepeatCombatPrioritizeStamina"],
        )

    def to_updates(self) -> dict[str, Any]:
        return {
            "Combat.Combat.RepeatCombatLeifCount": self.leif,
            "Combat.Combat.RepeatCombatGearMode": self.mode,
            "Combat.Combat.RepeatCombatEquipmentScore": self.score,
            "Combat.Combat.RepeatCombatHeroSpeed": self.hero_speed,
            "Combat.Combat.RepeatCombatLegendarySpeed": self.legendary_speed,
            "Combat.Combat.RepeatCombatPrioritizeStamina": self.prioritize,
        }


def _read_disk_json_windows_safe(path: Path) -> dict[str, Any]:
    """Read raw file directly; retry only Windows sharing PermissionError, never JSON errors."""
    last_perm: PermissionError | None = None
    for _ in range(10):
        try:
            text = path.read_text(encoding="utf-8")
            if not text:
                raise AssertionError(f"Observed empty config file on disk: {path}")
            return json.loads(text)
        except PermissionError as exc:
            last_perm = exc
            time.sleep(0.002)
    raise AssertionError(f"Persistent PermissionError reading {path}: {last_perm}")


class AtomicConfigConcurrencyPropertyTests(unittest.TestCase):
    """Concurrent multi-thread atomic write/read and fault-interruption properties."""

    def test_high_concurrency_writes_and_reads_never_corrupt_or_tear_json(self) -> None:
        template = json.loads(TEMPLATE_JSON_PATH.read_text(encoding="utf-8"))
        initial_snap = _AtomicCommitSnapshot.from_combat_group(template["Combat"]["Combat"])

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_name = "prop_atomic_cfg"
            cfg_path = Path(tmpdir) / f"{cfg_name}.json"
            cfg_path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")

            num_writers = 4
            commits_per_writer = 20
            valid_snapshots: set[_AtomicCommitSnapshot] = {initial_snap}
            for wid in range(num_writers):
                for seq in range(1, commits_per_writer + 1):
                    valid_snapshots.add(_AtomicCommitSnapshot.from_commit_id(wid * 100 + seq))

            committed_lock = threading.Lock()
            committed_snapshots: set[_AtomicCommitSnapshot] = {initial_snap}
            errors: list[BaseException] = []
            stop_readers = threading.Event()
            start_barrier = threading.Barrier(num_writers + 2)
            read_counts = {"api": 0, "disk": 0}

            def writer_worker(worker_id: int) -> None:
                rng = random.Random(300 + worker_id)
                try:
                    start_barrier.wait(timeout=5.0)
                    for seq in range(1, commits_per_writer + 1):
                        commit_id = worker_id * 100 + seq
                        snap = _AtomicCommitSnapshot.from_commit_id(commit_id)
                        # Interleave invalid updates (~25%) to verify failed writes never corrupt.
                        if rng.random() < 0.25:
                            with self.assertRaises(ValueError):
                                update_config_data(
                                    cfg_name,
                                    {
                                        "Combat.Combat.RepeatCombatLeifCount": commit_id,
                                        "Combat.Combat.RepeatCombatGearMode": "INVALID_ENUM",
                                    },
                                )
                        res = update_config_data(cfg_name, snap.to_updates())
                        self.assertEqual(res["updated"]["Combat.Combat.RepeatCombatLeifCount"], commit_id)
                        with committed_lock:
                            committed_snapshots.add(snap)
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            def api_reader_worker() -> None:
                try:
                    start_barrier.wait(timeout=5.0)
                    while not stop_readers.is_set():
                        got = get_config_data(cfg_name, task="Combat")
                        snap = _AtomicCommitSnapshot.from_combat_group(got["data"]["Combat"])
                        self.assertIn(snap, valid_snapshots)
                        read_counts["api"] += 1
                        time.sleep(0.001)
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            def disk_reader_worker() -> None:
                try:
                    start_barrier.wait(timeout=5.0)
                    while not stop_readers.is_set():
                        raw = _read_disk_json_windows_safe(cfg_path)
                        snap = _AtomicCommitSnapshot.from_combat_group(raw["Combat"]["Combat"])
                        self.assertIn(snap, valid_snapshots)
                        read_counts["disk"] += 1
                        time.sleep(0.001)
                except BaseException as exc:  # noqa: BLE001
                    errors.append(exc)

            with (
                patch("module.local_api.server._list_instances", return_value=[cfg_name]),
                patch("module.local_api.server.filepath_config", return_value=str(cfg_path)),
            ):
                writers = [
                    threading.Thread(target=writer_worker, args=(wid,), daemon=True)
                    for wid in range(num_writers)
                ]
                readers = [
                    threading.Thread(target=api_reader_worker, daemon=True),
                    threading.Thread(target=disk_reader_worker, daemon=True),
                ]
                for t in writers + readers:
                    t.start()
                for t in writers:
                    t.join(timeout=15.0)
                    self.assertFalse(t.is_alive(), "Writer thread timed out")
                stop_readers.set()
                for t in readers:
                    t.join(timeout=5.0)
                    self.assertFalse(t.is_alive(), "Reader thread timed out")

            self.assertEqual(errors, [], f"Concurrent workers raised errors: {errors!r}")
            self.assertGreater(read_counts["api"], 0)
            self.assertGreater(read_counts["disk"], 0)

            # Final state on disk must be valid JSON equal to a committed snapshot, with no .tmp leftovers.
            final_raw = json.loads(cfg_path.read_text(encoding="utf-8"))
            final_snap = _AtomicCommitSnapshot.from_combat_group(final_raw["Combat"]["Combat"])
            self.assertIn(final_snap, committed_snapshots)
            self.assertNotEqual(final_snap, initial_snap)
            stray_tmps = [p.name for p in Path(tmpdir).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(stray_tmps, [])

    def test_fault_injected_write_interruption_preserves_last_valid_commit_and_cleans_tmp(self) -> None:
        template = json.loads(TEMPLATE_JSON_PATH.read_text(encoding="utf-8"))
        real_replace = os.replace

        with tempfile.TemporaryDirectory() as tmpdir:
            cfg_name = "prop_fault_cfg"
            cfg_path = Path(tmpdir) / f"{cfg_name}.json"
            cfg_path.write_text(json.dumps(template, ensure_ascii=False, indent=2), encoding="utf-8")

            with (
                patch("module.local_api.server._list_instances", return_value=[cfg_name]),
                patch("module.local_api.server.filepath_config", return_value=str(cfg_path)),
            ):
                last_good = _AtomicCommitSnapshot.from_commit_id(10)
                update_config_data(cfg_name, last_good.to_updates())
                last_good_bytes = cfg_path.read_bytes()

                # Property over randomized failure/success sequences:
                # Whenever os.replace fails with an OSError (simulated power/disk fault),
                # target JSON stays byte-identical to last_good and replace_tmp unlinks the .tmp file.
                def gen(rng: random.Random) -> list[tuple[int, bool]]:
                    return [
                        (rng.randint(1, 200), rng.random() < 0.5)
                        for _ in range(rng.randint(4, 10))
                    ]

                def prop(ops: list[tuple[int, bool]]) -> None:
                    nonlocal last_good, last_good_bytes
                    for commit_id, should_fail in ops:
                        snap = _AtomicCommitSnapshot.from_commit_id(commit_id)
                        if should_fail:

                            def failing_replace(src: str, dst: str) -> None:
                                del src, dst
                                raise OSError("simulated atomic replace interruption")

                            with (
                                patch.object(atomic_mod.os, "replace", side_effect=failing_replace),
                                self.assertRaises(OSError),
                            ):
                                update_config_data(cfg_name, snap.to_updates())

                            # Disk file untouched & valid JSON, zero .tmp left behind.
                            self.assertEqual(cfg_path.read_bytes(), last_good_bytes)
                            parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
                            self.assertEqual(
                                _AtomicCommitSnapshot.from_combat_group(parsed["Combat"]["Combat"]),
                                last_good,
                            )
                            stray = [p.name for p in Path(tmpdir).iterdir() if p.name.endswith(".tmp")]
                            self.assertEqual(stray, [])
                        else:
                            with patch.object(atomic_mod.os, "replace", side_effect=real_replace):
                                update_config_data(cfg_name, snap.to_updates())
                            last_good = snap
                            last_good_bytes = cfg_path.read_bytes()
                            parsed = json.loads(last_good_bytes.decode("utf-8"))
                            self.assertEqual(
                                _AtomicCommitSnapshot.from_combat_group(parsed["Combat"]["Combat"]),
                                last_good,
                            )

                for_all(
                    gen,
                    prop,
                    trials=15,
                    seed=305,
                    edge_cases=[[(11, True), (12, True), (13, False), (14, True)]],
                    name="atomic-write-fault-interruption",
                )


# =============================================================================
# Family 4: Token auth, local listener security & StdioMcpServer error properties
# =============================================================================


class _RawHttpClient:
    """Persistent HTTP/1.1 client allowing arbitrary raw Host & proxy headers."""

    def __init__(self, host: str, port: int) -> None:
        self._host = host
        self._port = port
        self._conn: http.client.HTTPConnection | None = None

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            except OSError:
                pass
            self._conn = None

    def get(
        self,
        path: str,
        *,
        headers: dict[str, str],
        send_host: bool = True,
    ) -> tuple[int, dict[str, Any]]:
        for attempt in range(2):
            reused = self._conn is not None
            try:
                if self._conn is None:
                    self._conn = http.client.HTTPConnection(self._host, self._port, timeout=5.0)
                self._conn.putrequest("GET", path, skip_host=not send_host, skip_accept_encoding=True)
                self._conn.putheader("Connection", "keep-alive")
                for k, v in headers.items():
                    self._conn.putheader(k, v)
                self._conn.endheaders()
                resp = self._conn.getresponse()
                status = resp.status
                body = resp.read().decode("utf-8", errors="replace")
                if resp.will_close:
                    self.close()
                return status, json.loads(body) if body else {}
            except (OSError, http.client.HTTPException):
                self.close()
                if attempt == 0 and reused:
                    continue
                raise
        raise AssertionError("Unreachable raw HTTP retry loop")


class LocalApiSecurityAndMcpPropertyTests(unittest.TestCase):
    """Security invariants for loopback bind, env token auth, Host/proxy guards, and MCP."""

    def test_refuses_arbitrary_non_loopback_hosts_and_empty_tokens(self) -> None:
        edge_hosts = (
            "0.0.0.0",
            "::",
            "192.168.1.1",
            "10.0.0.1",
            "172.16.0.1",
            "127.0.0.2",
            "example.com",
            "",
            " 127.0.0.1",
            "localhost.",
            "[::1]",
        )

        def gen_host(rng: random.Random) -> str:
            kind = rng.randint(0, 4)
            if kind == 0:
                return f"192.168.{rng.randint(0, 255)}.{rng.randint(1, 254)}"
            if kind == 1:
                return f"10.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}"
            if kind == 2:
                return f"172.{rng.randint(16, 31)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}"
            if kind == 3:
                return f"127.0.0.{rng.randint(2, 254)}"
            label = "".join(rng.choices(string.ascii_lowercase + string.digits, k=rng.randint(3, 12)))
            tld = rng.choice(["com", "net", "local", "internal", "lan"])
            return f"{label}.{tld}"

        def prop_host(host: str) -> None:
            with self.assertRaises(ValueError):
                LocalApiServer(host=host, port=0, token="valid-secret-token-1234567890")

        for_all(
            gen_host,
            prop_host,
            trials=120,
            seed=401,
            edge_cases=edge_hosts,
            shrinker=shrink_str,
            name="local-api-reject-non-loopback-bind",
        )

        # Empty or whitespace-only tokens must always raise ValueError.
        for_all(
            lambda rng: "".join(rng.choices([" ", "\t", "\r", "\n"], k=rng.randint(0, 8))),
            lambda tok: self.assertRaises(ValueError, LocalApiServer, host="127.0.0.1", port=0, token=tok),
            trials=40,
            seed=402,
            edge_cases=("", " ", "\t", "\n", "   \t\n  "),
            name="local-api-reject-empty-token",
        )

    def test_env_token_auth_and_host_proxy_header_security_properties(self) -> None:
        env_token = "EnvSecretToken_2026_LoopbackGuard_XYZ789"
        with patch.dict(os.environ, {"AES_LOCAL_API_TOKEN": env_token}, clear=False):
            server = LocalApiServer(host="127.0.0.1", port=0)
            self.assertEqual(server.token, env_token)
            server.start()
            self.addCleanup(server.stop)
            host, port = server.address
            raw_http = _RawHttpClient(host, port)
            self.addCleanup(raw_http.close)

            # Client with token=None resolves AES_LOCAL_API_TOKEN automatically and succeeds (200).
            client = LocalApiClient(base_url=server.url)
            self.addCleanup(client.close)
            self.assertEqual(client.request("GET", "/api/v1/health"), {"ok": True})

            # 1) Wrong / missing / truncated / prefix-tampered tokens -> HTTP 401.
            alphabet = string.ascii_letters + string.digits + "_-."

            def gen_bad_auth(rng: random.Random) -> str | None:
                kind = rng.randint(0, 5)
                if kind == 0:
                    return None
                if kind == 1:
                    # Truncated prefix
                    cut = rng.randint(0, len(env_token) - 1)
                    return f"Bearer {env_token[:cut]}"
                if kind == 2:
                    # Extra suffix
                    extra = "".join(rng.choices(alphabet, k=rng.randint(1, 8)))
                    return f"Bearer {env_token}{extra}"
                if kind == 3:
                    # Single-char mutation
                    idx = rng.randrange(len(env_token))
                    repl = rng.choice([c for c in alphabet if c != env_token[idx]])
                    mutated = env_token[:idx] + repl + env_token[idx + 1 :]
                    return f"Bearer {mutated}"
                if kind == 4:
                    # Scheme / prefix tampering
                    prefix = rng.choice(["", "Basic ", "bearer ", "BEARER ", "Token ", "Bearer"])
                    return f"{prefix}{env_token}"
                # Completely random token
                tok = "".join(rng.choices(alphabet, k=rng.randint(1, 48)))
                if tok == env_token:
                    tok += "X"
                return f"Bearer {tok}"

            def prop_401(auth_header: str | None) -> None:
                hdrs = {"Host": f"127.0.0.1:{port}"}
                if auth_header is not None:
                    hdrs["Authorization"] = auth_header
                status, payload = raw_http.get("/api/v1/health", headers=hdrs, send_host=False)
                self.assertEqual(status, 401)
                self.assertIn("error", payload)

            for_all(
                gen_bad_auth,
                prop_401,
                trials=80,
                seed=403,
                edge_cases=(
                    None,
                    "",
                    "Bearer ",
                    f"bearer {env_token}",
                    f"Basic {env_token}",
                    f"Bearer {env_token[:-1]}",
                    f"Bearer {env_token[1:]}",
                    f"Bearer {env_token}!",
                ),
                name="local-api-invalid-token-401",
            )

            # 2) Non-loopback or empty Host header -> HTTP 403 even with valid token.
            def gen_bad_host(rng: random.Random) -> str | None:
                kind = rng.randint(0, 4)
                if kind == 0:
                    return None
                if kind == 1:
                    return ""
                if kind == 2:
                    return f"192.168.{rng.randint(0, 255)}.{rng.randint(1, 254)}:{port}"
                if kind == 3:
                    return f"10.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}"
                label = "".join(rng.choices(string.ascii_lowercase, k=rng.randint(3, 10)))
                return rng.choice([
                    f"{label}.example.com:{port}",
                    f"127.0.0.1.{label}.com:{port}",
                    f"[::2]:{port}",
                    f"0.0.0.0:{port}",
                ])

            def prop_bad_host_403(bad_host: str | None) -> None:
                hdrs = {"Authorization": f"Bearer {env_token}"}
                if bad_host is not None:
                    hdrs["Host"] = bad_host
                status, payload = raw_http.get("/api/v1/health", headers=hdrs, send_host=False)
                self.assertEqual(status, 403)
                self.assertIn("error", payload)

            for_all(
                gen_bad_host,
                prop_bad_host_403,
                trials=60,
                seed=404,
                edge_cases=(None, "", f"0.0.0.0:{port}", "evil.example", f"127.0.0.2:{port}", f"[::2]:{port}"),
                name="local-api-bad-host-403",
            )

            # 3) Proxy forwarding headers -> HTTP 403 even with valid Host + valid token.
            proxy_headers = ("X-Forwarded-For", "X-Forwarded-Host", "X-Real-IP", "Forwarded")

            def gen_proxy_hdr(rng: random.Random) -> tuple[str, str]:
                hdr = rng.choice(proxy_headers)
                # Randomize header casing (HTTP headers are case-insensitive).
                hdr_cased = "".join(c.lower() if rng.random() < 0.4 else c.upper() for c in hdr)
                val = rng.choice([
                    f"{rng.randint(1, 223)}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}",
                    "127.0.0.1",
                    "for=192.0.2.60;proto=http",
                    "proxy.internal:8080",
                ])
                return hdr_cased, val

            def prop_proxy_403(item: tuple[str, str]) -> None:
                hdr_name, hdr_val = item
                hdrs = {
                    "Host": f"127.0.0.1:{port}",
                    "Authorization": f"Bearer {env_token}",
                    hdr_name: hdr_val,
                }
                status, payload = raw_http.get("/api/v1/health", headers=hdrs, send_host=False)
                self.assertEqual(status, 403)
                self.assertIn("error", payload)

            for_all(
                gen_proxy_hdr,
                prop_proxy_403,
                trials=60,
                seed=405,
                edge_cases=[
                    ("X-Forwarded-For", "127.0.0.1"),
                    ("X-Forwarded-Host", "localhost"),
                    ("X-Real-IP", "10.0.0.1"),
                    ("Forwarded", "for=1.2.3.4"),
                ],
                name="local-api-proxy-headers-403",
            )

            # 4) Valid loopback Host + valid env token -> HTTP 200.
            valid_hosts = (
                "127.0.0.1",
                f"127.0.0.1:{port}",
                "localhost",
                f"localhost:{port}",
                f"LOCALHOST:{port}",
                "[::1]",
                f"[::1]:{port}",
            )
            for_all(
                lambda rng: rng.choice(valid_hosts),
                lambda ok_host: self.assertEqual(
                    raw_http.get(
                        "/api/v1/health",
                        headers={"Host": ok_host, "Authorization": f"Bearer {env_token}"},
                        send_host=False,
                    ),
                    (200, {"ok": True}),
                ),
                trials=30,
                seed=406,
                edge_cases=valid_hosts,
                name="local-api-valid-loopback-200",
            )

    def test_stdio_mcp_server_malformed_params_arguments_and_lines(self) -> None:
        # Use a dummy client that should never be reached for malformed inputs;
        # even if invoked, LocalApiError is caught as a structured isError=True result.
        dummy_client = LocalApiClient(base_url="http://127.0.0.1:1", token="unused-token", timeout=0.05)
        self.addCleanup(dummy_client.close)
        mcp = StdioMcpServer(client=dummy_client)
        tool_names = tuple(t["name"] for t in TOOLS)

        def gen_bad_params(rng: random.Random) -> tuple[str, Any]:
            method = rng.choice(["initialize", "ping", "tools/list", "tools/call", "unknown/method"])
            bad_params = rng.choice([0, 1, -5, 3.14, True, False, "", "not-a-dict", [], [1, 2]])
            return method, bad_params

        def prop_bad_params(sample: tuple[str, Any]) -> None:
            method, bad_params = sample
            reply = mcp.handle_message({"jsonrpc": "2.0", "id": 1, "method": method, "params": bad_params})
            self.assertIsNotNone(reply)
            assert reply is not None
            self.assertIn("error", reply)
            self.assertEqual(reply["error"]["code"], -32602)

        for_all(
            gen_bad_params,
            prop_bad_params,
            trials=80,
            seed=407,
            edge_cases=[("tools/call", []), ("initialize", "bad"), ("ping", 123), ("tools/list", True)],
            name="mcp-malformed-params",
        )

        # Malformed `arguments` (non-dict, non-None) in tools/call -> structured isError=True.
        def gen_bad_args(rng: random.Random) -> tuple[str, Any]:
            name = rng.choice((*tool_names, "unknown_tool", ""))
            bad_args = rng.choice([0, 42, -1, 1.5, True, False, "", "abc", [], ["x"]])
            return name, bad_args

        def prop_bad_args(sample: tuple[str, Any]) -> None:
            tool_name, bad_args = sample
            reply = mcp.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "tools/call",
                    "params": {"name": tool_name, "arguments": bad_args},
                }
            )
            self.assertIsNotNone(reply)
            assert reply is not None
            self.assertIn("result", reply)
            self.assertTrue(reply["result"]["isError"])
            self.assertTrue(reply["result"]["content"][0]["text"].startswith("Error:"))

        for_all(
            gen_bad_args,
            prop_bad_args,
            trials=80,
            seed=408,
            edge_cases=[("aes_status", []), ("aes_config", "bad"), ("aes_logs", True), ("aes_run_task", 123)],
            name="mcp-malformed-arguments",
        )

        # Malformed `lines` in aes_logs -> structured isError=True (never uncaught exception).
        bad_lines_values: tuple[Any, ...] = (True, False, "50", "abc", "", 1.5, None, [], {})

        def prop_bad_lines(bad_lines: Any) -> None:
            reply = mcp.handle_message(
                {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "tools/call",
                    "params": {"name": "aes_logs", "arguments": {"lines": bad_lines}},
                }
            )
            self.assertIsNotNone(reply)
            assert reply is not None
            self.assertIn("result", reply)
            self.assertTrue(reply["result"]["isError"])
            self.assertIn("lines", reply["result"]["content"][0]["text"])

        for_all(
            lambda rng: rng.choice(bad_lines_values),
            prop_bad_lines,
            trials=50,
            seed=409,
            edge_cases=bad_lines_values,
            name="mcp-malformed-lines",
        )

        # Invalid JSON lines in serve() emit JSON-RPC -32700 Parse error and keep serving.
        stdin = io.StringIO("{not valid json\n" + json.dumps({"jsonrpc": "2.0", "id": 9, "method": "ping"}) + "\n")
        stdout = io.StringIO()
        mcp.serve(stdin=stdin, stdout=stdout)
        replies = [json.loads(line) for line in stdout.getvalue().splitlines() if line.strip()]
        self.assertEqual(len(replies), 2)
        self.assertEqual(replies[0]["error"]["code"], -32700)
        self.assertEqual(replies[1], {"jsonrpc": "2.0", "id": 9, "result": {}})


class AuditR1ContractPropertyTests(unittest.TestCase):
    """Seeded >=200-trial properties for the AES-01..AES-06 audit fixes."""

    def test_aes01_fault_reopen_sequence_property_and_minimal_regression(self) -> None:
        from module.local_api import run_journal

        def gen(rng: random.Random) -> tuple[str, str, str, tuple[str, ...]]:
            task = rng.choice(("Arena", "Combat", "DataUpdate", "SanctuaryDaily"))
            error_code = rng.choice(("TaskFailed", "GameStuckError", "ScriptError"))
            summary = rng.choice(("entry failed", "timeout", "resource observation incomplete"))
            events = tuple(rng.choice(("recur", "resolve")) for _ in range(rng.randint(1, 6)))
            return task, error_code, summary, events

        def prop(sample: tuple[str, str, str, tuple[str, ...]]) -> None:
            task, error_code, summary, events = sample
            fault_path.unlink(missing_ok=True)
            expected_occurrences = 0
            resolved = False
            for event in events:
                if event == "resolve" and fault_path.is_file():
                    rows = [
                        json.loads(line)
                        for line in fault_path.read_text(encoding="utf-8").splitlines()
                        if line.strip()
                    ]
                    if rows:
                        rows[0].update(
                            {
                                "status": "resolved",
                                "resolved_at": "2026-12-23T05:14:31+08:00",
                                "resolution_commit": "abc1234",
                                "resolution_summary": "fixed",
                            }
                        )
                        fault_path.write_text(
                            "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
                            encoding="utf-8",
                        )
                        resolved = True
                    continue
                record = run_journal.record_fault(
                    task=task,
                    error_code=error_code,
                    summary=summary,
                    log_path=fault_path,
                )
                self.assertIsNotNone(record)
                assert record is not None
                expected_occurrences += 1
                self.assertEqual(record["occurrences"], expected_occurrences)
                self.assertEqual(record["status"], "open")
                if resolved:
                    self.assertEqual(record.get("reopened_at"), record["last_seen"])
                    self.assertNotIn("resolved_at", record)
                    self.assertNotIn("resolution_commit", record)
                    self.assertNotIn("resolution_summary", record)
                    history = record.get("resolution_history")
                    self.assertTrue(history)
                    self.assertEqual(history[-1]["resolution_commit"], "abc1234")
                    resolved = False

        edge = (
            ("Arena", "TaskFailed", "entry failed", ("recur",)),
            ("Arena", "TaskFailed", "entry failed", ("recur", "resolve", "recur")),
            (
                "Arena",
                "TaskFailed",
                "entry failed",
                ("recur", "resolve", "recur", "resolve", "recur"),
            ),
        )
        with tempfile.TemporaryDirectory() as tmpdir:
            fault_path = Path(tmpdir) / "faults.jsonl"
            for_all(gen, prop, trials=200, seed=20261231, edge_cases=edge, name="aes01-fault-reopen")

    def test_aes02_redaction_closure_property_and_linear_time(self) -> None:
        from module.local_api import run_journal

        redact_text = next(
            getattr(run_journal, name)
            for name in dir(run_journal)
            if name.startswith("redact_") and name.endswith("_text")
        )
        normal_values = {
            "direction": "left",
            "swipe_direction": "right",
            "redirect_count": 3,
            "direct_click": True,
            "profile": "global_cn",
            "telemetry_ms": 120,
            "guide_step": 4,
            "fluid_mode": True,
        }

        def gen(rng: random.Random) -> tuple[Any, ...]:
            token = f"tok{rng.randrange(10**9):09d}"
            scheme = rng.choice(
                ("Token", "ApiKey", "CustomScheme", "AWS4-HMAC-SHA256", "OAuth")
            )
            user = f"user{rng.randrange(10**7):07d}"
            fname = f"secret{rng.randrange(10**7):07d}"
            sep1 = rng.choice(("\\", "/", "\\\\", "\\/"))
            sep2 = rng.choice(("\\", "/", "\\/", "/\\"))
            sep3 = rng.choice(("\\", "/"))
            drive = rng.choice("CDEFX")
            path = f"{drive}:{sep1}Users{sep2}{user}{sep3}AppData{sep3}Local{sep3}{fname}.json"
            text_key = rng.choice(("accessToken", "refreshToken", "clientSecret", "password", "api_key"))
            payload_key = rng.choice(
                (
                    "accessToken",
                    "playerUid",
                    "cookies",
                    "filePath",
                    "phoneNumber",
                    "homeDir",
                    "refreshToken",
                )
            )
            camel_secret = f"val{rng.randrange(10**8):08d}"
            phone = rng.randint(13_000_000_000, 19_999_999_999)
            safe_phone = rng.choice((13_000_000_000, 19_999_999_999))

            lines: list[str] = []
            plain_expected: list[str] = []
            for key, value in normal_values.items():
                if rng.random() < 0.5:
                    pair = f"{key}={value}"
                    lines.append(pair)
                    plain_expected.append(pair)
            json_normal = {
                key: value for key, value in normal_values.items() if rng.random() < 0.5
            }
            variant = rng.randrange(5)
            if variant == 0:
                auth_json = {
                    "Authorization": f'CustomScheme "quoted" {token}',
                    "status": 200,
                    **json_normal,
                }
                lines.append(json.dumps(auth_json, ensure_ascii=False))
            elif variant == 1:
                auth_json = {
                    "Authorization": {"scheme": "Token", "secret": token},
                    "status": 200,
                    **json_normal,
                }
                lines.append(json.dumps(auth_json, ensure_ascii=False))
            elif variant == 2:
                auth_json = {
                    "Authorization": f"Bearer {token}",
                    "status": 200,
                    **json_normal,
                }
                lines.append(json.dumps(auth_json, ensure_ascii=False))
            elif variant == 3:
                lines.append(f"Authorization: {scheme} {token}")
            else:
                lines.append(f"Authorization\u00a0: {scheme} {token}")
            if rng.random() < 0.7:
                lines.append(f"path={path}")
            if rng.random() < 0.7:
                lines.append(f"{text_key}={camel_secret}")
            if rng.random() < 0.7:
                lines.append(f"cookies: session={camel_secret}; Path=/")
            if rng.random() < 0.5:
                lines.append(f"Authorization: Bearer [REDACTED_TOKEN] {token}")
            rng.shuffle(lines)
            text = "\n".join(lines)
            secrets = tuple(
                secret for secret in (token, user, fname, camel_secret) if secret in text
            )
            payload: dict[str, Any] = {
                payload_key: camel_secret,
                "ocr_number": phone,
                "gold": safe_phone,
                "nested": {"accessToken": token},
                **normal_values,
            }
            return (
                text,
                secrets,
                payload,
                (camel_secret, token),
                phone,
                tuple(plain_expected),
                tuple(json_normal.items()),
                tuple(normal_values.items()),
            )

        def prop(sample: tuple[Any, ...]) -> None:
            (
                text,
                secrets,
                payload,
                payload_secrets,
                phone,
                plain_expected,
                json_expected,
                normal_payload_expected,
            ) = sample
            redacted = redact_text(text)
            for secret in secrets:
                self.assertNotIn(secret, redacted)
            self.assertEqual(redact_text(redacted), redacted)
            for pair in plain_expected:
                self.assertIn(pair, redacted, msg=f"normal pair {pair!r} was redacted")
            input_lines = text.splitlines()
            output_lines = redacted.splitlines()
            self.assertEqual(len(output_lines), len(input_lines))
            for raw_line, out_line in zip(input_lines, output_lines):
                try:
                    parsed_input = json.loads(raw_line)
                except (TypeError, ValueError):
                    continue
                parsed_output = json.loads(out_line)
                self.assertIsInstance(parsed_output, dict)
                self.assertEqual(parsed_output.get("status"), parsed_input.get("status"))
                self.assertIn(
                    parsed_output.get("Authorization"),
                    ("[REDACTED_TOKEN]", "Bearer [REDACTED_TOKEN]"),
                )
                for key, value in json_expected:
                    self.assertEqual(parsed_output.get(key), value)
            sanitized = run_journal._sanitize_fault_value(payload)
            serialized = json.dumps(sanitized, ensure_ascii=False)
            for secret in payload_secrets:
                self.assertNotIn(secret, serialized)
            self.assertNotIn(str(phone), serialized)
            self.assertEqual(sanitized["ocr_number"], run_journal._PHONE_REDACTED)
            self.assertEqual(sanitized["gold"], payload["gold"])
            for key, value in normal_payload_expected:
                self.assertEqual(sanitized[key], value, msg=f"normal key {key!r} was redacted")
            self.assertEqual(run_journal._sanitize_fault_value(sanitized), sanitized)

        edge = (
            (
                json.dumps(
                    {"Authorization": 'CustomScheme "quoted" tok_999', "status": 200},
                    ensure_ascii=False,
                ),
                ("tok_999",),
                {"accessToken": "edge_secret_1", "ocr_number": 13812345678, "gold": 13812345679},
                ("edge_secret_1",),
                13812345678,
                (),
                (("status", 200),),
                (),
            ),
            (
                json.dumps(
                    {
                        "Authorization": {"scheme": "Token", "secret": "tok_888"},
                        "direction": "left",
                        "status": 200,
                    },
                    ensure_ascii=False,
                ),
                ("tok_888",),
                {"playerUid": "edge_secret_2", "ocr_number": 13812345678, "gold": 2},
                ("edge_secret_2",),
                13812345678,
                (),
                (("direction", "left"), ("status", 200)),
                (),
            ),
            (
                "direction=left\nswipe_direction=right\nAuthorization: Bearer [REDACTED_TOKEN] tok_777",
                ("tok_777",),
                {"filePath": "edge_secret_3", "ocr_number": 13812345678, "gold": 3},
                ("edge_secret_3",),
                13812345678,
                ("direction=left", "swipe_direction=right"),
                (),
                (),
            ),
            (
                "Authorization\u00a0: Token secret_666",
                ("secret_666",),
                {"cookies": "edge_secret_4", "ocr_number": 13812345678, "gold": 4},
                ("edge_secret_4",),
                13812345678,
                (),
                (),
                (),
            ),
        )
        for_all(
            gen,
            prop,
            trials=200,
            seed=20261232,
            edge_cases=edge,
            shrinker=lambda _x: iter(()),
            name="aes02-redaction-closure",
        )

        # Linear-time hygiene on repeated auth headers (no catastrophic backtracking).
        adversarial = "\n".join(
            f"Authorization: CustomScheme token{i:08d} trailing words" for i in range(2000)
        )
        started = time.perf_counter()
        output = redact_text(adversarial)
        elapsed = time.perf_counter() - started
        self.assertNotIn("token00000001", output)
        self.assertLess(elapsed, 1.5, f"redaction took {elapsed:.3f}s")

    def test_aes03_login_click_guard_predictor_equivalence_property(self) -> None:
        import module.device.device as device_mod
        from module.exception import GameTooManyClickError
        from tasks.login.login import Login

        labels = (
            "TOUCH_TO_CLOSE",
            "LOGIN_CONFIRM",
            "NETWORK_ERROR_DISCONNECT",
            "NETWORK_ERROR_ABNORMAL",
            "CHOOSE_OPTION_CONFIRM",
            "BLESSING_CONFIRM",
            "BACK",
        )

        def gen(rng: random.Random) -> tuple[tuple[str, ...], str]:
            mode = rng.randrange(3)
            length = rng.randint(0, 30)
            if mode == 0:
                sequence = tuple(rng.choice(labels) for _ in range(1)) * length
            elif mode == 1:
                first, second = rng.sample(labels, 2)
                sequence = tuple(first if index % 2 == 0 else second for index in range(length))
            else:
                sequence = tuple(rng.choice(labels) for _ in range(length))
            return sequence, rng.choice(labels)

        def predict(sequence: tuple[str, ...], button: str) -> bool:
            login = object.__new__(Login)
            login.device = SimpleNamespace(click_record=deque(sequence, maxlen=30))
            return bool(Login._login_click_would_trip_guard(login, button))

        def actual(sequence: tuple[str, ...], button: str) -> bool:
            device = object.__new__(device_mod.Device)
            device.click_record = deque(sequence, maxlen=30)
            device_mod.Device.click_record_add(device, button)
            try:
                device_mod.Device.click_record_check(device)
                return False
            except GameTooManyClickError:
                return True

        def prop(sample: tuple[tuple[str, ...], str]) -> None:
            sequence, button = sample
            self.assertEqual(predict(sequence, button), actual(sequence, button), msg=repr(sample))

        edge = (
            ((), "TOUCH_TO_CLOSE"),
            (("TOUCH_TO_CLOSE",) * 10, "TOUCH_TO_CLOSE"),
            (("TOUCH_TO_CLOSE",) * 11, "TOUCH_TO_CLOSE"),
            (("LOGIN_CONFIRM",) * 6 + ("TOUCH_TO_CLOSE",) * 5, "TOUCH_TO_CLOSE"),
            (("LOGIN_CONFIRM",) * 6 + ("TOUCH_TO_CLOSE",) * 5, "LOGIN_CONFIRM"),
            (("LOGIN_CONFIRM",) * 6 + ("TOUCH_TO_CLOSE",) * 6, "BACK"),
            (("CHOOSE_OPTION_CONFIRM",) + ("BLESSING_CONFIRM",) * 12, "BLESSING_CONFIRM"),
        )
        with (
            patch.object(device_mod, "show_function_call", lambda: None),
            patch.object(device_mod, "logger", Mock()),
        ):
            for_all(
                gen,
                prop,
                trials=200,
                seed=20261233,
                edge_cases=edge,
                shrinker=lambda _x: iter(()),
                name="aes03-login-click-guard-equivalence",
            )

    def test_aes03_login_retry_interval_gating_regression(self) -> None:
        from tasks.base.assets.assets_base_popup import TOUCH_TO_CLOSE
        from tasks.login.login import Login

        login = object.__new__(Login)
        login.device = SimpleNamespace(
            click_record=deque(["TOUCH_TO_CLOSE"] * 11, maxlen=30)
        )
        calls: list[tuple[Any, Any]] = []
        login.interval_is_reached = lambda button, interval=5: (
            calls.append((button, interval)) or False
        )
        self.assertFalse(Login._should_defer_login_retry(login, TOUCH_TO_CLOSE))
        self.assertEqual(calls[-1][1], 5)
        login.interval_is_reached = lambda button, interval=5: True
        self.assertTrue(Login._should_defer_login_retry(login, TOUCH_TO_CLOSE))

    def test_aes04_stamina_reserve_type_tz_property_and_minimal_regression(self) -> None:
        import tasks.base.stamina_reserve as stamina

        base = datetime(2026, 12, 22, 20, 20, 0)
        cap_choices: tuple[Any, ...] = (
            360,
            100,
            400,
            0,
            -1,
            True,
            False,
            20.9,
            360.0,
            float("inf"),
            float("-inf"),
            float("nan"),
            "360",
            "360.0",
            "bad",
            None,
        )
        current_choices: tuple[Any, ...] = (
            0,
            1,
            50,
            92,
            280,
            300,
            360,
            400,
            300.9,
            float("inf"),
            float("nan"),
            True,
            False,
            -1,
            None,
            "300",
            "bad",
        )
        cost_choices: tuple[Any, ...] = (
            0,
            1,
            20,
            20.9,
            0.0,
            float("inf"),
            float("nan"),
            True,
            False,
            -1,
            None,
            "20",
            "bad",
        )
        extra_choices: tuple[Any, ...] = (
            0,
            3,
            20,
            20.9,
            float("inf"),
            True,
            False,
            -1,
            None,
            "20",
        )

        def build(kind: int, offset_seconds: int) -> datetime | None:
            if kind == 0:
                return None
            value = base + timedelta(seconds=offset_seconds)
            if kind == 2:
                return value.replace(tzinfo=timezone(timedelta(hours=8)))
            if kind == 3:
                return value.replace(tzinfo=timezone.utc)
            return value

        def gen(rng: random.Random) -> tuple[int, int, Any, Any, Any, Any, int, int]:
            now_kind = rng.choice((1, 1, 0, 2, 3))
            obs_kind = rng.choice((1, 1, 0, 2, 3))
            return (
                now_kind,
                rng.randint(-172800, 172800),
                rng.choice(cap_choices),
                rng.choice(current_choices),
                rng.choice(cost_choices),
                rng.choice(extra_choices),
                obs_kind,
                rng.randint(-172800, 172800),
            )

        def prop(sample: tuple[int, int, Any, Any, Any, Any, int, int]) -> None:
            now_kind, now_offset, cap, current, cost, extra, obs_kind, obs_offset = sample
            now = build(now_kind, now_offset)
            observed_at = build(obs_kind, obs_offset)
            cfg = SimpleNamespace(
                modified={
                    stamina.STAMINA_RESERVE_ENABLE_PATH: True,
                    stamina.STAMINA_CAP_PATH: cap,
                }
            )
            try:
                floor = stamina.compute_stamina_reserve_floor(now, cap=cap, enabled=True)
                self.assertGreaterEqual(floor, 0)
                self.assertLessEqual(floor, stamina._normalize_cap(cap))
                decision = stamina.evaluate_stamina_spend(
                    current, cost, cfg, now, extra_reserve=extra
                )
                target = stamina.next_stamina_spendable_time(
                    current,
                    cost,
                    cfg,
                    now=now,
                    extra_reserve=extra,
                    observed_at=observed_at,
                    capacity=cap,
                    horizon_hours=8,
                )
            except (OverflowError, TypeError, ValueError) as exc:
                self.fail(f"stamina reserve raised {type(exc).__name__}: {exc} on {sample!r}")
            parsed_current = stamina._nonnegative_int(current)
            parsed_cost = stamina._nonnegative_int(cost)
            parsed_extra = stamina._nonnegative_int(0 if extra is None else extra)
            if (
                parsed_current is None
                or parsed_cost is None
                or parsed_extra is None
            ):
                self.assertFalse(decision.allowed, msg=f"invalid input allowed: {sample!r}")
            self.assertEqual(decision.floor, floor)
            if decision.allowed:
                self.assertEqual(decision.remaining, decision.current - decision.cost)
                self.assertGreaterEqual(decision.current - decision.cost, decision.required)
                self.assertGreaterEqual(decision.required, decision.floor)
                self.assertGreaterEqual(decision.required, parsed_extra)
                assert parsed_current is not None and parsed_cost is not None
                more = stamina.evaluate_stamina_spend(
                    parsed_current + 1, cost, cfg, now, extra_reserve=extra
                )
                self.assertTrue(more.allowed, msg=f"non-monotonic current on {sample!r}")
                if parsed_cost > 0:
                    less = stamina.evaluate_stamina_spend(
                        current, parsed_cost - 1, cfg, now, extra_reserve=extra
                    )
                    self.assertTrue(less.allowed, msg=f"non-monotonic cost on {sample!r}")
            if target is not None:
                self.assertIsInstance(target, datetime)
                input_naive = (now is None or now.tzinfo is None) and (
                    observed_at is None or observed_at.tzinfo is None
                )
                self.assertEqual(target.tzinfo is None, input_naive, msg=repr(sample))
                if (
                    now is not None
                    and parsed_current is not None
                    and parsed_cost is not None
                    and parsed_extra is not None
                ):
                    moment = stamina._to_shanghai(target)
                    base_now = stamina._to_shanghai(now)
                    self.assertGreaterEqual(moment, base_now)
                    anchor = (
                        stamina._to_shanghai(observed_at)
                        if observed_at is not None
                        else base_now
                    )
                    elapsed = max(0.0, (moment - anchor).total_seconds())
                    _, cfg_cap = stamina.stamina_reserve_settings(cfg)
                    capacity_parsed = stamina._nonnegative_int(cap)
                    predict_cap = stamina._normalize_cap(
                        capacity_parsed if capacity_parsed else cfg_cap
                    )
                    predicted = stamina._predict_stamina(
                        parsed_current,
                        predict_cap,
                        stamina.STAMINA_REGEN_MINUTES,
                        elapsed,
                    )
                    at_target = stamina.evaluate_stamina_spend(
                        predicted,
                        parsed_cost,
                        cfg,
                        moment,
                        extra_reserve=parsed_extra,
                    )
                    self.assertTrue(at_target.allowed, msg=f"target not allowed on {sample!r}")

        edge = (
            (1, 0, 360, 300, 20.9, 0, 0, 0),
            (1, 0, float("inf"), 300, 20, 0, 0, 0),
            (1, 0, 360, 300, float("inf"), 0, 0, 0),
            (1, 0, 360, True, 20, 0, 0, 0),
            (0, 0, 360, 360, 20, 0, 1, 0),
            (0, 0, 360, 280, 20, 0, 1, 0),
            (2, 0, 360, 280, 20, 0, 1, 0),
        )
        for_all(
            gen,
            prop,
            trials=200,
            seed=20261234,
            edge_cases=edge,
            shrinker=lambda _x: iter(()),
            name="aes04-stamina-reserve-type-tz",
        )

    def test_aes05_season_countdown_fail_closed_property(self) -> None:
        import tasks.base.season_countdown as season

        base = datetime(2026, 12, 23, 10, 0, 0)
        valid_updates = ("02:00", "18:00", "11:00", "02:00,18:00", "03:00")
        invalid_updates: tuple[Any, ...] = (
            None,
            "",
            " ",
            "invalid_time",
            "25:00",
            "12:60",
            "02:00,bad",
            "99:99",
            "02:00:00",
            123,
        )

        def gen(rng: random.Random) -> tuple[str, str, str, int, int, Any]:
            category = rng.choice(("valid", "neg", "date", "zero_large", "noise"))
            if category == "valid":
                days = rng.randint(0, 60)
                hours = rng.randint(0, 23) if days < 60 else 0
                minutes = rng.randint(0, 59)
                if days == 0 and hours == 0 and minutes == 0:
                    minutes = 5
                if days > 0:
                    text = f"剩余{days}天" if rng.random() < 0.5 else f"剩余{days}天{hours}小时"
                elif hours > 0:
                    text = f"剩余{hours}小时" if rng.random() < 0.5 else f"剩余{hours}小时{minutes}分钟"
                else:
                    text = f"剩余{minutes}分钟"
            elif category == "neg":
                amount = rng.randint(1, 20)
                text = rng.choice(
                    (f"-{amount}天", f"剩余-{amount}天", f"−{amount}小时", f"剩余－{amount}分钟")
                )
            elif category == "date":
                month = rng.randint(1, 12)
                day = rng.randint(1, 28)
                text = rng.choice(
                    (
                        f"2026年{month}月{day}日",
                        f"2026-{month:02d}-{day:02d}",
                        f"{month}月{day}日",
                        "2026年",
                    )
                )
            elif category == "zero_large":
                text = rng.choice(("剩余0天", "剩余0小时", "剩余61天", "剩余999天", "abc"))
            else:
                text = rng.choice(("没有排名", "章节 12", "剩余", "No season data"))
            now_offset = rng.randint(-86400 * 30, 86400 * 30)
            now_kind = rng.choice((1, 1, 2, 3))
            update = (
                rng.choice(valid_updates)
                if rng.random() < 0.5
                else rng.choice(invalid_updates)
            )
            return category, text, update, now_kind, now_offset, update

        def prop(sample: tuple[str, str, str, int, int, Any]) -> None:
            category, text, _update_label, now_kind, now_offset, update = sample
            now = base + timedelta(seconds=now_offset)
            if now_kind == 2:
                now = now.replace(tzinfo=timezone(timedelta(hours=8)))
            elif now_kind == 3:
                now = now.replace(tzinfo=timezone.utc)
            parsed = season.parse_season_remaining(text)
            if category == "valid":
                self.assertIsNotNone(parsed, msg=f"valid text rejected: {text!r}")
                assert parsed is not None
                self.assertGreater(parsed.delta, timedelta(0))
                self.assertLessEqual(parsed.delta, timedelta(days=60))
            else:
                self.assertIsNone(parsed, msg=f"{category} text accepted: {text!r}")
            try:
                boundary = season._next_server_boundary_after(now, update)
                self.assertGreater(boundary, now)
                self.assertLessEqual(boundary, now + timedelta(days=1))
                self.assertEqual(boundary.tzinfo, now.tzinfo)
                reset = season.compute_next_season_reset(
                    parsed, update, now=now, buffer_minutes=10
                )
                self.assertGreater(reset, now)
                self.assertLessEqual(reset, now + timedelta(days=61))
            except Exception as exc:  # noqa: BLE001
                self.fail(
                    f"season countdown raised {type(exc).__name__}: {exc} on {sample!r}"
                )

        edge = (
            ("valid", "剩余16天", "18:00", 1, 0, "18:00"),
            ("valid", "剩余10小时", "02:00", 1, 0, "02:00"),
            ("neg", "-5天", "02:00", 1, 0, "02:00"),
            ("date", "2026年12月23日", "02:00", 1, 0, "02:00"),
            ("valid", "剩余16天", "invalid_time", 1, 0, "invalid_time"),
            ("valid", "剩余1天", "bad", 2, 0, "bad"),
        )
        for_all(
            gen,
            prop,
            trials=200,
            seed=20261235,
            edge_cases=edge,
            shrinker=lambda _x: iter(()),
            name="aes05-season-countdown-fail-closed",
        )

    def test_aes06_local_api_port_fallback_property(self) -> None:
        import module.local_api.server as server_mod

        default_port = server_mod.DEFAULT_PORT

        def expected(raw: str) -> int:
            try:
                value = int(raw.strip(), 10)
            except (TypeError, ValueError, OverflowError):
                return default_port
            return value if 1 <= value <= 65535 else default_port

        def gen(rng: random.Random) -> str:
            mode = rng.randrange(4)
            if mode == 0:
                return str(rng.randint(1, 65535))
            if mode == 1:
                return rng.choice(
                    (
                        "",
                        " ",
                        "not_a_port",
                        "-1",
                        "0",
                        "65536",
                        "999999999999999999999999999999",
                        "1.5",
                        "0x10",
                        "abc123",
                        "+-5",
                    )
                )
            if mode == 2:
                return f" {rng.choice(('1', '22670', '65535', '0', '70000', 'bad'))} "
            return "".join(rng.choice(string.printable) for _ in range(rng.randint(1, 12)))

        def prop(raw: str) -> None:
            port = server_mod._resolve_local_api_port(raw)
            self.assertIsInstance(port, int)
            self.assertTrue(1 <= port <= 65535)
            self.assertEqual(port, expected(raw))

        class _FakeServer:
            def __init__(self, host: str, port: int) -> None:
                self.host = host
                self.port = port

            def start(self) -> None:
                return None

        def prop_startup(raw: str) -> None:
            with (
                patch.dict(
                    os.environ,
                    {
                        "AES_LOCAL_API_PORT": raw,
                        "AES_LOCAL_API_DISABLE": "",
                        "AES_LOCAL_API_HOST": "127.0.0.1",
                    },
                ),
                patch.object(server_mod, "LocalApiServer", _FakeServer),
                patch.object(server_mod, "_ACTIVE_SERVER", None),
            ):
                server = server_mod.start_local_api()
                self.assertIsNotNone(server)
                assert server is not None
                self.assertEqual(server.port, expected(raw))

        edge = ("", "not_a_port", "-1", "0", "65536", "999999999999999999999999", "22670", " 22671 ")
        with patch.object(server_mod.logger, "warning", Mock()):
            for_all(
                gen,
                prop,
                trials=200,
                seed=20261236,
                edge_cases=edge,
                shrinker=lambda _x: iter(()),
                name="aes06-port-resolution",
            )
            for raw in edge:
                with self.subTest(raw=raw):
                    prop_startup(raw)


    def test_p2_login_retry_button_selection_property(self) -> None:
        from tasks.base.assets.assets_base_popup import (
            NETWORK_ERROR_ABNORMAL,
            NETWORK_ERROR_DISCONNECT,
            TOUCH_TO_CLOSE,
        )
        from tasks.login.login import Login

        labels = (
            "NETWORK_ERROR_DISCONNECT",
            "TOUCH_TO_CLOSE",
            "NETWORK_ERROR_ABNORMAL",
            "LOGIN_ERROR",
            "BACK",
        )

        def gen(rng: random.Random) -> tuple[tuple[str, ...], bool, bool]:
            present = tuple(label for label in labels if rng.random() < 0.5)
            disconnected = "NETWORK_ERROR_DISCONNECT" in present
            version_error = "TOUCH_TO_CLOSE" in present and rng.random() < 0.5
            return present, disconnected, version_error

        def prop(sample: tuple[tuple[str, ...], bool, bool]) -> None:
            _present, disconnected, version_error = sample
            if disconnected:
                expected = NETWORK_ERROR_DISCONNECT
            elif version_error:
                expected = TOUCH_TO_CLOSE
            else:
                expected = NETWORK_ERROR_ABNORMAL
            got = Login._select_login_retry_button(disconnected, version_error)
            self.assertIs(got, expected, msg=repr(sample))
            if not disconnected and not version_error:
                self.assertIs(got, NETWORK_ERROR_ABNORMAL)
                self.assertIsNot(got, TOUCH_TO_CLOSE)

        edge = (
            (("NETWORK_ERROR_ABNORMAL",), False, False),
            (("NETWORK_ERROR_DISCONNECT",), True, False),
            (("TOUCH_TO_CLOSE",), False, True),
            (("NETWORK_ERROR_DISCONNECT", "TOUCH_TO_CLOSE"), True, True),
            ((), False, False),
        )
        for_all(
            gen,
            prop,
            trials=200,
            seed=20261237,
            edge_cases=edge,
            shrinker=lambda _x: iter(()),
            name="p2-login-retry-button",
        )

    def test_p2_season_server_update_strict_time_property_and_regression(self) -> None:
        import re

        import tasks.base.season_countdown as season

        base = datetime(2026, 12, 23, 10, 0, 0)
        update_parts = (
            "02:00", "2:00", "18:00", "23:59", "00:00", "9:05", "03:00",
            "02_0:00", "-0:00", "2:5", "+2:+0", "\u0662:\u0660\u0660", "24:00",
            "02:60", "02:0", "02:00:00", "12\uff1a00", "invalid",
        )

        def expected(probe: datetime, update: str) -> datetime:
            raw = update.strip() if isinstance(update, str) else ""
            if not raw:
                raw = season.DEFAULT_SERVER_UPDATE
            parts = [p.strip() for p in raw.split(",") if p.strip()]
            candidates: list[datetime] = []
            for part in parts:
                if not re.fullmatch(r"[0-9]{1,2}:[0-9]{2}", part):
                    continue
                hour_s, minute_s = part.split(":", 1)
                hour, minute = int(hour_s, 10), int(minute_s, 10)
                if not (0 <= hour <= 23 and 0 <= minute <= 59):
                    continue
                dt = probe.replace(hour=hour, minute=minute, second=0, microsecond=0)
                if dt <= probe:
                    dt += timedelta(days=1)
                candidates.append(dt)
            if candidates:
                return min(candidates)
            fallback = probe.replace(hour=2, minute=0, second=0, microsecond=0)
            while fallback <= probe:
                fallback += timedelta(days=1)
            return fallback

        def gen(rng: random.Random) -> tuple[datetime, str]:
            count = rng.randint(1, 3)
            update = ",".join(rng.choice(update_parts) for _ in range(count))
            if rng.random() < 0.25:
                update = " " + update + " "
            probe = base + timedelta(seconds=rng.randint(-86400 * 30, 86400 * 30))
            if rng.random() < 0.3:
                probe = probe.replace(tzinfo=timezone(timedelta(hours=8)))
            elif rng.random() < 0.3:
                probe = probe.replace(tzinfo=timezone.utc)
            return probe, update

        def prop(sample: tuple[datetime, str]) -> None:
            probe, update = sample
            got = season._next_server_boundary_after(probe, update)
            want = expected(probe, update)
            self.assertEqual(got, want, msg=f"probe={probe!r} update={update!r}")
            self.assertGreater(got, probe)
            self.assertLessEqual(got, probe + timedelta(days=1))
            self.assertEqual(got.tzinfo, probe.tzinfo)

        edge = tuple(
            (base, update)
            for update in (
                "02_0:00",
                "-0:00",
                "2:5",
                "+2:+0",
                "\u0662:\u0660\u0660",
                "02:00,18:00",
                "",
                "02:00,bad",
            )
        )
        for_all(
            gen,
            prop,
            trials=200,
            seed=20261238,
            edge_cases=edge,
            shrinker=lambda _x: iter(()),
            name="p2-season-strict-update",
        )

        for weird in ("02_0:00", "-0:00", "2:5", "+2:+0", "\u0662:\u0660\u0660"):
            self.assertEqual(
                season._next_server_boundary_after(base, weird),
                season._next_server_boundary_after(base, "02:00"),
            )
            self.assertEqual(
                season._next_server_boundary_after(base, weird),
                base.replace(day=24, hour=2, minute=0),
            )

if __name__ == "__main__":
    unittest.main()
