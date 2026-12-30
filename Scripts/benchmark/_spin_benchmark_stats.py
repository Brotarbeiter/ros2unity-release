#!/usr/bin/env python3
# Copyright (c) 2026 Jianbin Liu.
# SPDX-License-Identifier: Apache-2.0

"""Statistics, bootstrap confidence intervals, and validation helpers for spin benchmarks."""

from __future__ import annotations

import math
import random
import statistics
from typing import Any, Callable

METRICS = (
    ("allocationBytesPerSpin", True),
    ("throughputMessagesPerSecond", False),
    ("spinDurationP95Ms", True),
    ("latencyP95Ms", True),
)


def percentile(values: list[float], probability: float) -> float:
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    return ordered[lower] + (ordered[upper] - ordered[lower]) * (position - lower)


def bootstrap_ci(
    values: list[float],
    seed: int = 28,
    samples: int = 5000,
    statistic: Callable[[list[float]], float] = statistics.median,
) -> list[float] | None:
    if not values:
        return None
    generator = random.Random(seed)
    estimates = []
    for _ in range(samples):
        resample = [values[generator.randrange(len(values))] for _ in values]
        estimates.append(statistic(resample))
    return [percentile(estimates, 0.025), percentile(estimates, 0.975)]


def execution_order(repetition: int) -> tuple[str, str]:
    if repetition < 1:
        raise ValueError("repetition must be positive")
    return ("A", "B") if repetition % 2 else ("B", "A")


def sample_outliers(values: list[float]) -> list[dict[str, float | int]]:
    if len(values) < 4:
        return []
    lower_quartile = percentile(values, 0.25)
    upper_quartile = percentile(values, 0.75)
    spread = upper_quartile - lower_quartile
    lower_fence = lower_quartile - 1.5 * spread
    upper_fence = upper_quartile + 1.5 * spread
    return [
        {"repetition": index, "value": value}
        for index, value in enumerate(values, start=1)
        if value < lower_fence or value > upper_fence
    ]


def bootstrap_relative_change_ci(
    a_values: list[float],
    b_values: list[float],
    seed: int = 28,
    samples: int = 5000,
) -> tuple[list[float] | None, int]:
    if not a_values or len(a_values) != len(b_values):
        return None, 0
    generator = random.Random(seed)
    estimates = []
    invalid_samples = 0
    for _ in range(samples):
        indices = [generator.randrange(len(a_values)) for _ in a_values]
        sample_a = [a_values[index] for index in indices]
        sample_b = [b_values[index] for index in indices]
        baseline_median = statistics.median(sample_a)
        if baseline_median == 0:
            invalid_samples += 1
            continue
        candidate_median = statistics.median(sample_b)
        estimates.append((candidate_median - baseline_median) / baseline_median * 100.0)
    if invalid_samples or not estimates:
        return None, invalid_samples
    return [percentile(estimates, 0.025), percentile(estimates, 0.975)], 0


def metric_value(result: dict[str, Any], metric: str) -> float | None:
    value = result.get("metrics", {}).get(metric)
    if value is None:
        return None
    numeric = float(value)
    return numeric if math.isfinite(numeric) else None


def metric_is_applicable(metric: str, load: str) -> bool:
    return metric != "latencyP95Ms" or load != "idle"


def validate_spin_duration_capacity(result: dict[str, Any], variant: str, entities: int, load: str) -> None:
    value = result.get("metrics", {}).get("spinDurationCapacityExpansions")
    if type(value) is not int or value < 0:
        raise RuntimeError(
            f"{variant} benchmark reported invalid spin duration capacity expansion count "
            f"for {entities}/{load}"
        )
    if value != 0:
        raise RuntimeError(
            f"{variant} benchmark expanded spin duration samples for {entities}/{load}: {value}"
        )



def summarize_pair(
    a_values: list[float],
    b_values: list[float],
    lower_is_better: bool,
) -> dict[str, Any]:
    differences = [b - a for a, b in zip(a_values, b_values)]
    baseline_mean = statistics.fmean(a_values) if a_values else None
    candidate_mean = statistics.fmean(b_values) if b_values else None
    baseline_median = statistics.median(a_values) if a_values else None
    candidate_median = statistics.median(b_values) if b_values else None
    relative_change = None
    if baseline_median not in (None, 0):
        relative_change = (candidate_median - baseline_median) / baseline_median * 100.0
    mean_relative_change = None
    if baseline_mean not in (None, 0):
        mean_relative_change = (candidate_mean - baseline_mean) / baseline_mean * 100.0
    improvement = None if relative_change is None else (
        -relative_change if lower_is_better else relative_change
    )
    difference_ci = bootstrap_ci(differences)
    relative_change_ci, invalid_relative_samples = bootstrap_relative_change_ci(
        a_values,
        b_values,
    )
    return {
        "status": "PASS",
        "statistics": "median",
        "baseline": {
            "count": len(a_values),
            "mean": baseline_mean,
            "median": baseline_median,
            "outliers": sample_outliers(a_values),
        },
        "candidate": {
            "count": len(b_values),
            "mean": candidate_mean,
            "median": candidate_median,
            "outliers": sample_outliers(b_values),
        },
        "differenceCandidateMinusBaseline": {
            "mean": statistics.fmean(differences) if differences else None,
            "median": statistics.median(differences) if differences else None,
            "bootstrap95Ci": difference_ci,
            "bootstrapStatistic": "median",
        },
        "relativeChangePercent": relative_change,
        "meanRelativeChangePercent": mean_relative_change,
        "relativeChange95Ci": relative_change_ci,
        "relativeChangeBootstrap": {
            "statistic": "paired-median-ratio",
            "requestedSamples": 5000,
            "validSamples": 5000 - invalid_relative_samples,
            "invalidBaselineMedianSamples": invalid_relative_samples,
            "status": "PASS" if not invalid_relative_samples else "INVALID_BASELINE_MEDIAN",
        },
        "improvementPercent": improvement,
        "lowerIsBetter": lower_is_better,
    }


