"""Scenario_Simulator and cycle orchestration.

``plan_cycle`` runs one Allocation_Cycle as a pure computation:

1. Compute each Farmer's Water_Demand and Essential_Demand.
2. Read each Farmer's Under_Service_Score from the Allocation_Ledger.
3. Allocate Capacity, where Capacity also respects the pump's Delivery_Capacity
   (pump rate x total Power_Window time), so every allocation is deliverable.
4. Schedule the allocation inside the Power_Windows, highest priority first.

``run_cycle`` does the same and then appends revision 1 of the cycle to the
ledger. Outage and shortage scenarios build on these results.

``apply_outage`` rebuilds a cycle after a power cut. Slot portions before the
Outage start count as delivered, everything at or after it is cancelled, the
residual demand is re-allocated within the revised Capacity, and the revised
allocation is scheduled in the Power_Window time after the Outage end. The
result is appended to the ledger as revision ``n + 1`` with final volumes
(delivered plus revised allocation).

``apply_shortage`` simulates falling groundwater: Available_Water and
Extraction_Limit are cut by the given percentages and a new cycle is planned
and committed. ``run_decline_series`` runs one cycle per Available_Water value.

All times are minutes from the start of the Allocation_Cycle and all volumes
are cubic metres.
"""

from __future__ import annotations

import dataclasses
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field

from fairflow.allocator import (
    BINDING_DELIVERY,
    BINDING_DEMAND_MET,
    AllocationInput,
    AllocationResult,
    CapacityInputs,
    FarmerAllocation,
    allocate,
)
from fairflow.config import resolve_config
from fairflow.demand import compute_demands
from fairflow.errors import ValidationError
from fairflow.ledger import DEFAULT_WINDOW, AllocationLedger
from fairflow.models import CycleConfig, Demand, Farmer, PowerWindow
from fairflow.registry import validate_farmer
from fairflow.scheduler import (
    MINUTES_PER_HOUR,
    Schedule,
    Slot,
    delivery_capacity,
    schedule,
    validate_windows,
)

__all__ = [
    "DEFAULT_HISTORY_BOOST",
    "CycleResult",
    "plan_cycle",
    "run_cycle",
    "Outage",
    "apply_outage",
    "apply_outages",
    "Shortage",
    "apply_shortage",
    "run_decline_series",
]

DEFAULT_HISTORY_BOOST = 2.0
"""Default ``history_boost`` (beta) in ``priority = urgency * (1 + beta * under_service)``."""


@dataclass(frozen=True)
class CycleResult:
    """The state of one Allocation_Cycle at one ledger revision."""

    cycle_id: str
    revision: int
    config: CycleConfig
    demands: Mapping[str, Demand]
    allocation: AllocationResult
    schedule: Schedule
    delivered: Mapping[str, float]  # empty for revision 1
    essential_shortfall: Mapping[str, float]  # max(0, essential - allocated) per Farmer
    no_water: bool  # True when Capacity is zero
    under_service: Mapping[str, float] = field(default_factory=dict)  # scores used for this plan
    history_boost: float = DEFAULT_HISTORY_BOOST
    # Set only by Outage revisions (revision >= 2). ``allocation`` then holds the
    # final volumes (delivered + revised) with the original Capacity, while
    # ``revised_allocation`` is the Allocation_Engine result on residual demand
    # within ``revised_capacity``.
    revised_capacity: float | None = None
    revised_allocation: AllocationResult | None = None

    def totals(self) -> dict[str, float]:
        """Allocated (final) volume per Farmer identifier."""
        return self.allocation.totals()


# --------------------------------------------------------------------------- helpers


def _validate_cycle_id(cycle_id: str) -> None:
    if not isinstance(cycle_id, str) or not cycle_id:
        raise ValidationError("cycle_id", f"must be a non-empty string, got {cycle_id!r}")


def _validate_farmers(farmers: Sequence[Farmer]) -> None:
    seen: set[str] = set()
    for farmer in farmers:
        validate_farmer(farmer)
        if farmer.farmer_id in seen:
            raise ValidationError("farmer_id", f"duplicate farmer identifier {farmer.farmer_id!r}")
        seen.add(farmer.farmer_id)


def _essential_shortfall(allocation: AllocationResult) -> dict[str, float]:
    return {a.farmer_id: max(0.0, a.essential - a.total) for a in allocation.allocations}


def _priorities(allocation: AllocationResult) -> dict[str, float]:
    return {a.farmer_id: a.priority for a in allocation.allocations}


# --------------------------------------------------------------------------- cycles


def plan_cycle(
    farmers: Sequence[Farmer],
    cfg: CycleConfig | None,
    ledger: AllocationLedger,
    cycle_id: str,
    history_boost: float = DEFAULT_HISTORY_BOOST,
) -> CycleResult:
    """Plan one Allocation_Cycle as revision 1 without writing to the ledger.

    ``cfg=None`` uses the default Cycle_Config. Raises ``ValidationError`` for
    an invalid cycle identifier, Farmer, Cycle_Config, Power_Window, or
    ``history_boost``.
    """
    _validate_cycle_id(cycle_id)
    _validate_farmers(farmers)
    cfg = resolve_config(cfg)
    windows = validate_windows(cfg.windows)

    demands = compute_demands(farmers, cfg)
    scores = ledger.under_service_scores(sorted(demands), window=DEFAULT_WINDOW)

    inputs = [
        AllocationInput(
            farmer_id=fid,
            demand=d.demand,
            essential=d.essential,
            urgency=d.urgency,
            under_service=scores[fid],
        )
        for fid, d in demands.items()
    ]
    capacity = CapacityInputs(
        available_water=cfg.available_water,
        extraction_limit=cfg.extraction_limit,
        delivery_capacity=delivery_capacity(cfg.pump_rate_m3_per_h, windows),
    )
    allocation = allocate(inputs, capacity, history_boost=history_boost)
    slots = schedule(allocation.totals(), _priorities(allocation), cfg.pump_rate_m3_per_h, windows)

    return CycleResult(
        cycle_id=cycle_id,
        revision=1,
        config=cfg,
        demands=demands,
        allocation=allocation,
        schedule=slots,
        delivered={},
        essential_shortfall=_essential_shortfall(allocation),
        no_water=allocation.capacity == 0,
        under_service=scores,
        history_boost=float(history_boost),
    )


def run_cycle(
    farmers: Sequence[Farmer],
    cfg: CycleConfig | None,
    ledger: AllocationLedger,
    cycle_id: str,
    history_boost: float = DEFAULT_HISTORY_BOOST,
) -> CycleResult:
    """Plan one Allocation_Cycle and append it to the ledger as revision 1.

    All validation happens in ``plan_cycle`` before the ledger is touched, and
    the ledger itself rejects a ``cycle_id`` whose revision 1 already exists,
    so a failed call leaves the ledger unchanged.
    """
    result = plan_cycle(farmers, cfg, ledger, cycle_id, history_boost=history_boost)
    ledger.append_revision(result.cycle_id, result.revision, result.allocation.allocations)
    return result


# --------------------------------------------------------------------------- outages


@dataclass(frozen=True)
class Outage:
    """An interval, in minutes from the cycle start, without electricity."""

    start: float
    end: float  # must be after start


def _validate_outage(outage: Outage) -> None:
    start, end = outage.start, outage.end
    for value in (start, end):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
            raise ValidationError("outage", f"Outage times must be finite numbers, got {outage}")
    if end <= start:
        raise ValidationError("outage", f"Outage end {end!r} must be after its start {start!r}")


def _overlaps(slot: Slot, outage: Outage) -> bool:
    return slot.start < outage.end and slot.end > outage.start


def _kept_slots(slots: Sequence[Slot], cutoff: float, rate: float) -> list[Slot]:
    """Slot portions that lie before ``cutoff``; later portions are cancelled."""
    kept: list[Slot] = []
    for slot in slots:
        if slot.end <= cutoff:
            kept.append(slot)
        elif slot.start < cutoff:
            kept.append(
                Slot(
                    farmer_id=slot.farmer_id,
                    start=slot.start,
                    end=cutoff,
                    volume=rate * (cutoff - slot.start) / MINUTES_PER_HOUR,
                )
            )
    return kept


def _windows_after(windows: Sequence[PowerWindow], cutoff: float) -> list[PowerWindow]:
    """Power_Windows clipped to start at or after ``cutoff``, empty ones dropped."""
    remaining: list[PowerWindow] = []
    for w in windows:
        start = max(w.start, cutoff)
        if w.end > start:
            remaining.append(PowerWindow(start, w.end))
    return remaining


def apply_outage(result: CycleResult, outage: Outage, ledger: AllocationLedger) -> CycleResult:
    """Rebuild ``result`` after ``outage`` and append revision ``n + 1`` to the ledger.

    Steps (design, Scenario_Simulator):

    1. Raise ``ValidationError("outage")`` unless ``end > start``.
    2. If no slot overlaps the Outage, return ``result`` unchanged and append nothing.
    3. Keep slot portions before the Outage start; their volume is ``delivered``.
    4. Clip the Power_Windows to start at or after the Outage end.
    5. ``revised_capacity = max(0, min(capacity - total delivered, Delivery_Capacity
       of the clipped windows))``, where ``capacity`` is the cycle's original
       Capacity (stable across several Outages).
    6. Residual demand and essential demand are the original values minus
       ``delivered``, floored at 0. Under_Service_Scores and ``history_boost``
       come from the original plan.
    7. Allocate the residual within ``revised_capacity`` and schedule it in the
       clipped windows.
    8. Final volume = delivered + revised allocation. The returned result's
       ``allocation`` holds the final volumes with the original Capacity, and the
       ledger revision records them against the original demands.

    ``no_water`` is carried over from ``result``: it describes the source, and
    an Outage does not change how much water the source holds.
    """
    _validate_outage(outage)
    if not any(_overlaps(slot, outage) for slot in result.schedule.slots):
        return result

    cfg = result.config
    rate = cfg.pump_rate_m3_per_h
    windows = validate_windows(cfg.windows)
    original = result.allocation
    farmer_ids = [a.farmer_id for a in original.allocations]

    # Step 3: delivered water and retained slot portions.
    kept = _kept_slots(result.schedule.slots, outage.start, rate)
    delivered = {fid: 0.0 for fid in farmer_ids}
    for slot in kept:
        delivered[slot.farmer_id] += slot.volume
    total_delivered = math.fsum(delivered.values())

    # Steps 4-5: remaining pump time and revised Capacity.
    remaining_windows = _windows_after(windows, outage.end)
    remaining_delivery = delivery_capacity(rate, remaining_windows)
    revised_capacity = max(0.0, min(original.capacity - total_delivered, remaining_delivery))

    # Steps 6-7: re-allocate residual demand and reschedule after the Outage.
    by_farmer = original.by_farmer()
    inputs = []
    for fid in farmer_ids:
        d = result.demands[fid]
        inputs.append(
            AllocationInput(
                farmer_id=fid,
                demand=max(0.0, d.demand - delivered[fid]),
                essential=max(0.0, d.essential - delivered[fid]),
                urgency=d.urgency,
                under_service=result.under_service.get(fid, 0.0),
            )
        )
    revised = allocate(
        inputs,
        CapacityInputs(available_water=revised_capacity, extraction_limit=revised_capacity),
        history_boost=result.history_boost,
    )
    revised_schedule = schedule(revised.totals(), _priorities(revised), rate, remaining_windows)

    # Step 8: final volumes against the original demands.
    revised_totals = revised.totals()
    final_allocations = []
    for fid in farmer_ids:
        d = result.demands[fid]
        total = min(d.demand, delivered[fid] + revised_totals[fid])
        tier1 = min(total, d.essential)
        final_allocations.append(
            FarmerAllocation(
                farmer_id=fid,
                demand=d.demand,
                essential=d.essential,
                priority=by_farmer[fid].priority,
                tier1=tier1,
                tier2=total - tier1,
                total=total,
            )
        )

    residual_total = math.fsum(i.demand for i in inputs)
    if residual_total <= revised_capacity:
        binding = BINDING_DEMAND_MET
    elif remaining_delivery < original.capacity - total_delivered:
        binding = BINDING_DELIVERY
    elif original.binding_constraint != BINDING_DEMAND_MET:
        binding = original.binding_constraint
    else:
        binding = revised.binding_constraint

    final = AllocationResult(
        capacity=original.capacity,
        binding_constraint=binding,
        allocations=tuple(final_allocations),
    )
    merged = Schedule(
        slots=tuple(sorted(kept + list(revised_schedule.slots), key=lambda s: (s.start, s.end))),
        unscheduled=dict(revised_schedule.unscheduled),
    )
    new_result = CycleResult(
        cycle_id=result.cycle_id,
        revision=result.revision + 1,
        config=cfg,
        demands=result.demands,
        allocation=final,
        schedule=merged,
        delivered=delivered,
        essential_shortfall=_essential_shortfall(final),
        no_water=result.no_water,
        under_service=result.under_service,
        history_boost=result.history_boost,
        revised_capacity=revised_capacity,
        revised_allocation=revised,
    )
    ledger.append_revision(new_result.cycle_id, new_result.revision, final.allocations)
    return new_result


def apply_outages(
    result: CycleResult, outages: Sequence[Outage], ledger: AllocationLedger
) -> CycleResult:
    """Apply several Outages in order of start time (ties by end time).

    Every Outage is validated before any is applied. Each Outage is applied to
    the result of the previous one; an Outage that overlaps no slot of the
    current schedule is skipped and appends no revision, so the ledger gains
    one revision per applied Outage.
    """
    for outage in outages:
        _validate_outage(outage)
    current = result
    for outage in sorted(outages, key=lambda o: (o.start, o.end)):
        current = apply_outage(current, outage, ledger)
    return current


# --------------------------------------------------------------------------- shortages


@dataclass(frozen=True)
class Shortage:
    """A groundwater shortage as percentage cuts (0..100) of the source limits."""

    available_reduction_pct: float = 0.0  # cut to Available_Water
    extraction_reduction_pct: float = 0.0  # cut to Extraction_Limit


def _validate_percentage(value: float, name: str) -> None:
    if (
        isinstance(value, bool)
        or not isinstance(value, (int, float))
        or math.isnan(value)
        or not 0 <= value <= 100
    ):
        raise ValidationError("percentage", f"{name} must be a number from 0 to 100, got {value!r}")


def _validate_shortage(shortage: Shortage) -> None:
    _validate_percentage(shortage.available_reduction_pct, "available_reduction_pct")
    _validate_percentage(shortage.extraction_reduction_pct, "extraction_reduction_pct")


def _reduced_config(cfg: CycleConfig, shortage: Shortage) -> CycleConfig:
    """A copy of ``cfg`` with Available_Water and Extraction_Limit cut by ``shortage``."""
    return dataclasses.replace(
        cfg,
        available_water=cfg.available_water * (1 - shortage.available_reduction_pct / 100),
        extraction_limit=cfg.extraction_limit * (1 - shortage.extraction_reduction_pct / 100),
    )


def apply_shortage(
    farmers: Sequence[Farmer],
    cfg: CycleConfig | None,
    shortage: Shortage,
    ledger: AllocationLedger,
    cycle_id: str,
    history_boost: float = DEFAULT_HISTORY_BOOST,
) -> CycleResult:
    """Plan and commit a cycle with Available_Water and Extraction_Limit reduced.

    Each percentage must be from 0 to 100, otherwise ``ValidationError("percentage")``
    is raised before anything changes. ``cfg`` itself is never modified: the
    reduced values live in a new Cycle_Config, which is stored in the returned
    result. ``cfg=None`` uses the default Cycle_Config.

    The cycle is run with ``run_cycle``, so it is appended to ``ledger`` as
    revision 1 of ``cycle_id``. The result reports
    ``essential_shortfall[f] = max(0, essential - allocated)`` and
    ``no_water = True`` when the reduced Capacity is zero.
    """
    _validate_shortage(shortage)
    reduced = _reduced_config(resolve_config(cfg), shortage)
    return run_cycle(farmers, reduced, ledger, cycle_id, history_boost=history_boost)


def run_decline_series(
    farmers: Sequence[Farmer],
    cfg: CycleConfig | None,
    available_series: Sequence[float],
    ledger: AllocationLedger,
    cycle_prefix: str,
    history_boost: float = DEFAULT_HISTORY_BOOST,
) -> list[CycleResult]:
    """Run one committed cycle per Available_Water value, in the given order.

    Cycle ``i`` (0-based) uses ``cfg`` with ``available_water = available_series[i]``
    and the cycle identifier ``f"{cycle_prefix}-{i + 1}"``. Each cycle reads the
    ledger as left by the previous one, so history weighting carries forward.

    The series is meant to decline, but monotonicity is not enforced: any
    finite, non-negative values are accepted and run in the order given. All
    inputs (farmers, config, values, prefix, and that none of the generated
    cycle identifiers already exist in the ledger) are validated before the
    first cycle runs, so a failed call leaves the ledger unchanged.
    """
    _validate_cycle_id(cycle_prefix)
    _validate_farmers(farmers)
    base = resolve_config(cfg)
    validate_windows(base.windows)
    values = list(available_series)
    for i, value in enumerate(values):
        if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
            raise ValidationError(
                "available_water", f"series value {i} must be a finite number >= 0, got {value!r}"
            )
    cycle_ids = [f"{cycle_prefix}-{i + 1}" for i in range(len(values))]
    existing = set(ledger.cycle_ids())
    clashes = [cid for cid in cycle_ids if cid in existing]
    if clashes:
        raise ValidationError("cycle_id", f"cycle identifiers already in the ledger: {clashes}")

    return [
        run_cycle(
            farmers,
            dataclasses.replace(base, available_water=float(value)),
            ledger,
            cid,
            history_boost=history_boost,
        )
        for value, cid in zip(values, cycle_ids)
    ]
