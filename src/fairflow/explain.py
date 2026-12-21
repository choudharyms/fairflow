"""Explainer: plain-language reasons for each Farmer's allocation.

For every Farmer in a ``CycleResult`` the Explainer reports the inputs that
drove the allocation (Water_Demand, Essential_Demand, Urgency_Weight,
Under_Service_Score, priority weight), how the allocated volume splits into an
essential part and a part beyond it, the binding constraint, and, for a
scenario, the change relative to a baseline.

The text is built from fixed templates with fixed rounding and Farmers are
processed in sorted identifier order, so identical inputs always produce
identical explanations (Req 10.7). Every text contains the words ``demand``,
``urgency``, and ``history``, plus a constraint phrase from
``CONSTRAINT_LABELS`` (Req 10.5).
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, replace

from fairflow.allocator import (
    BINDING_AVAILABLE,
    BINDING_DELIVERY,
    BINDING_DEMAND_MET,
    BINDING_EXTRACTION,
)
from fairflow.errors import ComparisonError, ValidationError
from fairflow.models import EPS
from fairflow.scenarios import CycleResult

__all__ = ["CONSTRAINT_LABELS", "Explanation", "explain"]

CONSTRAINT_LABELS: Mapping[str, str] = {
    BINDING_AVAILABLE: "Available_Water",
    BINDING_EXTRACTION: "Extraction_Limit",
    BINDING_DELIVERY: "Delivery_Capacity",
    BINDING_DEMAND_MET: "demand was fully met",
}
"""Human-readable name of each binding constraint used in explanation text."""


@dataclass(frozen=True)
class Explanation:
    farmer_id: str
    demand: float  # Water_Demand, m³
    essential: float  # Essential_Demand, m³
    urgency: float  # Urgency_Weight of the current Growth_Stage
    under_service: float  # Under_Service_Score, 0..1
    history_boost_pct: float  # priority increase from history, percent
    cycles_considered: int  # ledger cycles used for the score
    priority: float  # priority weight used by the Allocation_Engine
    essential_granted: float  # part of the allocation that serves Essential_Demand
    extra_granted: float  # part of the allocation beyond Essential_Demand
    allocated: float  # final allocated volume, m³
    binding_constraint: str  # key of CONSTRAINT_LABELS
    delta_vs_baseline: float | None  # allocated minus baseline allocation, or None
    text: str


# --------------------------------------------------------------------------- formatting


def _round(value: float, digits: int) -> float:
    r = round(value, digits)
    return 0.0 if r == 0 else r  # avoid "-0.0"


def _vol(value: float) -> str:
    return f"{_round(value, 1):.1f} m³"


def _render(e: Explanation) -> str:
    parts = [
        f"Farmer {e.farmer_id} has a water demand of {_vol(e.demand)}, "
        f"of which {_vol(e.essential)} is essential to keep the crop alive.",
        f"The crop's current growth stage has urgency {_round(e.urgency, 2):.2f}.",
    ]
    if e.under_service > 0:
        parts.append(
            f"Allocation history over the last {e.cycles_considered} cycles left this farmer "
            f"under-served (score {_round(e.under_service, 2):.2f}), raising priority by "
            f"{_round(e.history_boost_pct, 1):.1f}% to {_round(e.priority, 2):.2f}."
        )
    else:
        parts.append(
            f"No history adjustment was applied (score 0.00), "
            f"so priority is {_round(e.priority, 2):.2f}."
        )
    grant = (
        f"{_vol(e.allocated)} was granted: {_vol(e.essential_granted)} essential "
        f"and {_vol(e.extra_granted)} beyond it."
    )
    if e.binding_constraint == BINDING_DEMAND_MET:
        parts.append(f"Water was sufficient and the demand was fully met, so {grant}")
    else:
        label = CONSTRAINT_LABELS.get(e.binding_constraint, e.binding_constraint)
        parts.append(f"Water was limited by the {label}, so {grant}")
    if e.delta_vs_baseline is not None:
        if abs(e.delta_vs_baseline) <= EPS:
            parts.append("Compared with the baseline, the allocation is unchanged.")
        elif e.delta_vs_baseline > 0:
            parts.append(
                f"Compared with the baseline, the allocation rose by {_vol(e.delta_vs_baseline)}."
            )
        else:
            parts.append(
                f"Compared with the baseline, the allocation fell by {_vol(-e.delta_vs_baseline)}."
            )
    return " ".join(parts)


# --------------------------------------------------------------------------- explain


def explain(
    result: CycleResult,
    scores: Mapping[str, float],
    cycles_considered: int,
    baseline: CycleResult | None = None,
) -> dict[str, Explanation]:
    """One ``Explanation`` per Farmer of ``result``, keyed by Farmer identifier.

    The Under_Service_Score reported for a Farmer is the one the Allocation_Engine
    actually used (``result.under_service``), so the score, history increase,
    and priority stay consistent with the allocation. ``scores`` is the fallback
    for Farmers missing from ``result.under_service``, then 0.
    ``allocated`` is the Farmer's final volume (``result.totals()``), which for
    an Outage revision includes water delivered before the Outage. When
    ``baseline`` is given, ``delta_vs_baseline`` is the allocation change
    relative to it (Req 10.6).

    Raises ``ValidationError("cycles_considered")`` for a negative or
    non-integer cycle count and ``ComparisonError`` when ``baseline`` covers a
    different set of Farmers.
    """
    if isinstance(cycles_considered, bool) or not isinstance(cycles_considered, int) or cycles_considered < 0:
        raise ValidationError(
            "cycles_considered", f"must be an integer >= 0, got {cycles_considered!r}"
        )

    totals = result.totals()
    by_farmer = result.allocation.by_farmer()
    farmer_ids = sorted(result.demands)

    baseline_totals: dict[str, float] | None = None
    if baseline is not None:
        baseline_totals = baseline.totals()
        if set(baseline.demands) != set(farmer_ids):
            raise ComparisonError("baseline and scenario results contain different Farmers")

    explanations: dict[str, Explanation] = {}
    for fid in farmer_ids:
        d = result.demands[fid]
        allocated = float(totals.get(fid, 0.0))
        essential_granted = min(allocated, d.essential)
        extra_granted = allocated - essential_granted

        score = result.under_service.get(fid, scores.get(fid, 0.0))
        score = min(1.0, max(0.0, float(score)))
        fa = by_farmer.get(fid)
        priority = fa.priority if fa is not None else d.urgency * (1.0 + result.history_boost * score)

        delta = None
        if baseline_totals is not None:
            delta = allocated - float(baseline_totals.get(fid, 0.0))

        draft = Explanation(
            farmer_id=fid,
            demand=d.demand,
            essential=d.essential,
            urgency=d.urgency,
            under_service=score,
            history_boost_pct=result.history_boost * score * 100.0,
            cycles_considered=cycles_considered,
            priority=priority,
            essential_granted=essential_granted,
            extra_granted=extra_granted,
            allocated=allocated,
            binding_constraint=result.allocation.binding_constraint,
            delta_vs_baseline=delta,
            text="",
        )
        explanations[fid] = replace(draft, text=_render(draft))
    return explanations
