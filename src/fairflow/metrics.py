"""Comparison_Engine: per-state metrics and before-and-after differences.

``compute_metrics`` summarises one ``CycleResult``:

- per-Farmer allocated volume and Satisfaction_Ratio (allocated over the
  Farmer's original Water_Demand, clamped to 0..1, 1 when demand is zero);
- total demand satisfaction: total allocated over total Water_Demand, clamped
  to 0..1, and 1 when total demand is zero (Req 9.6);
- water utilization: total allocated over Capacity, clamped to 0..1, and 0
  when Capacity is zero (Req 9.5);
- Fairness_Index: Jain's index of the Satisfaction_Ratios (Req 9.4);
- minimum Satisfaction_Ratio;
- Head_Tail_Gap: mean Satisfaction_Ratio of head-segment Farmers (Position in
  [0, 1/3)) minus that of tail-segment Farmers (Position in [2/3, 1]), and 0
  when either segment is empty.

``compare`` computes per-Farmer and per-metric deltas as after minus before
and raises ``ComparisonError`` when the two states hold different Farmers.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from types import MappingProxyType

from fairflow.errors import ComparisonError, ValidationError
from fairflow.ledger import satisfaction_ratio
from fairflow.scenarios import CycleResult

__all__ = [
    "HEAD_END",
    "METRIC_NAMES",
    "TAIL_START",
    "Comparison",
    "Metrics",
    "compare",
    "compute_metrics",
    "jain_index",
    "segment_of",
]

HEAD_END = 1.0 / 3.0
"""Positions below this value are in the head segment."""

TAIL_START = 2.0 / 3.0
"""Positions at or above this value are in the tail segment."""

METRIC_NAMES = (
    "demand_satisfaction",
    "utilization",
    "fairness_index",
    "min_satisfaction",
    "head_tail_gap",
)
"""Scalar metrics reported in ``Comparison.metric_delta``."""


@dataclass(frozen=True)
class Metrics:
    satisfaction: Mapping[str, float]  # per Farmer, 0..1
    allocation: Mapping[str, float]  # per Farmer, cubic metres
    demand_satisfaction: float  # 0..1
    utilization: float  # 0..1
    fairness_index: float  # 1/n..1
    min_satisfaction: float  # 0..1
    head_tail_gap: float  # -1..1

    def scalars(self) -> dict[str, float]:
        """The scalar metrics keyed by the names in ``METRIC_NAMES``."""
        return {name: getattr(self, name) for name in METRIC_NAMES}


@dataclass(frozen=True)
class Comparison:
    before: Metrics
    after: Metrics
    allocation_delta: Mapping[str, float]  # after - before, per Farmer
    satisfaction_delta: Mapping[str, float]  # after - before, per Farmer
    metric_delta: Mapping[str, float]  # after - before, per scalar metric


def _clamp01(value: float) -> float:
    return min(1.0, max(0.0, value))


def jain_index(values: Sequence[float]) -> float:
    """Jain's fairness index ``(sum x)^2 / (n * sum x^2)``.

    Returns 1 for an empty sequence or when every value is zero. For
    non-negative values the result lies in ``[1/n, 1]``.
    """
    xs = [float(v) for v in values]
    if not xs:
        return 1.0
    sum_sq = math.fsum(x * x for x in xs)
    if sum_sq == 0:
        return 1.0
    total = math.fsum(xs)
    # Clamp to absorb floating-point rounding just above 1.
    return min(1.0, (total * total) / (len(xs) * sum_sq))


def segment_of(position: float) -> str:
    """The Position segment: ``head`` [0, 1/3), ``middle`` [1/3, 2/3), ``tail`` [2/3, 1]."""
    if position < HEAD_END:
        return "head"
    if position < TAIL_START:
        return "middle"
    return "tail"


def _mean(values: Sequence[float]) -> float:
    return math.fsum(values) / len(values)


def _capacity(result: CycleResult) -> float:
    """Capacity of the cycle.

    For Outage revisions ``result.allocation`` holds the final volumes together
    with the original Capacity (``revised_capacity`` is only the residual
    budget), so ``allocation.capacity`` is the right denominator in every case.
    """
    return float(result.allocation.capacity)


def _demands(result: CycleResult) -> dict[str, float]:
    """Original Water_Demand per Farmer, falling back to the allocation's demand."""
    demands = {fid: d.demand for fid, d in result.demands.items()}
    for a in result.allocation.allocations:
        demands.setdefault(a.farmer_id, a.demand)
    return demands


def compute_metrics(result: CycleResult, positions: Mapping[str, float]) -> Metrics:
    """Compute the Req 9.1 metrics for one cycle state.

    ``positions`` maps each Farmer identifier to its Position. Raises
    ``ValidationError("positions")`` if a Farmer of the result has no Position.
    """
    demands = _demands(result)
    totals = result.totals()
    allocation = {fid: float(totals.get(fid, 0.0)) for fid in sorted(demands)}

    missing = [fid for fid in allocation if fid not in positions]
    if missing:
        raise ValidationError("positions", f"no Position for farmers {missing!r}")

    satisfaction = {fid: satisfaction_ratio(allocation[fid], demands[fid]) for fid in allocation}

    total_allocated = math.fsum(allocation.values())
    total_demand = math.fsum(demands.values())
    capacity = _capacity(result)

    demand_satisfaction = 1.0 if total_demand <= 0 else _clamp01(total_allocated / total_demand)
    utilization = 0.0 if capacity <= 0 else _clamp01(total_allocated / capacity)

    sats = list(satisfaction.values())
    head = [satisfaction[f] for f in satisfaction if segment_of(positions[f]) == "head"]
    tail = [satisfaction[f] for f in satisfaction if segment_of(positions[f]) == "tail"]
    head_tail_gap = _mean(head) - _mean(tail) if head and tail else 0.0

    return Metrics(
        satisfaction=MappingProxyType(satisfaction),
        allocation=MappingProxyType(allocation),
        demand_satisfaction=demand_satisfaction,
        utilization=utilization,
        fairness_index=jain_index(sats),
        min_satisfaction=min(sats) if sats else 1.0,
        head_tail_gap=head_tail_gap,
    )


def compare(before: CycleResult, after: CycleResult, positions: Mapping[str, float]) -> Comparison:
    """Compare two cycle states over the same Farmers (Req 9.2, 9.7).

    Raises ``ComparisonError`` when the Farmer sets differ, before computing anything.
    """
    before_ids = set(_demands(before))
    after_ids = set(_demands(after))
    if before_ids != after_ids:
        only_before = sorted(before_ids - after_ids)
        only_after = sorted(after_ids - before_ids)
        raise ComparisonError(
            f"farmer sets differ: only before {only_before!r}, only after {only_after!r}"
        )

    m_before = compute_metrics(before, positions)
    m_after = compute_metrics(after, positions)
    ids = sorted(before_ids)
    allocation_delta = {f: m_after.allocation[f] - m_before.allocation[f] for f in ids}
    satisfaction_delta = {f: m_after.satisfaction[f] - m_before.satisfaction[f] for f in ids}
    before_scalars = m_before.scalars()
    after_scalars = m_after.scalars()
    metric_delta = {name: after_scalars[name] - before_scalars[name] for name in METRIC_NAMES}

    return Comparison(
        before=m_before,
        after=m_after,
        allocation_delta=MappingProxyType(allocation_delta),
        satisfaction_delta=MappingProxyType(satisfaction_delta),
        metric_delta=MappingProxyType(metric_delta),
    )
