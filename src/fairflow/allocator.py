"""Allocation_Engine: two-tier weighted water-filling.

Tier 1 divides Capacity over Essential_Demand. Tier 2 divides whatever is left
over the remaining demand (``demand - essential``). In both tiers a Farmer's
weight is ``tier_cap * priority`` with
``priority = urgency * (1 + history_boost * under_service)``.

Position is deliberately not an input, so allocation is position neutral by
construction (Req 5.7).
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Mapping, Sequence

from fairflow.errors import ValidationError

BINDING_DEMAND_MET = "demand_fully_met"
BINDING_EXTRACTION = "extraction_limit"
BINDING_AVAILABLE = "available_water"
BINDING_DELIVERY = "delivery_capacity"


@dataclass(frozen=True)
class AllocationInput:
    farmer_id: str
    demand: float
    essential: float
    urgency: float
    under_service: float  # 0..1 from the ledger


@dataclass(frozen=True)
class CapacityInputs:
    available_water: float
    extraction_limit: float
    delivery_capacity: float | None = None


@dataclass(frozen=True)
class FarmerAllocation:
    farmer_id: str
    demand: float
    essential: float
    priority: float
    tier1: float  # volume granted towards Essential_Demand
    tier2: float  # volume granted beyond Essential_Demand
    total: float  # tier1 + tier2


@dataclass(frozen=True)
class AllocationResult:
    capacity: float
    binding_constraint: str
    allocations: tuple[FarmerAllocation, ...]  # sorted by farmer_id

    def totals(self) -> dict[str, float]:
        """Allocated volume per Farmer identifier."""
        return {a.farmer_id: a.total for a in self.allocations}

    def by_farmer(self) -> dict[str, FarmerAllocation]:
        return {a.farmer_id: a for a in self.allocations}

    @property
    def total_allocated(self) -> float:
        return math.fsum(a.total for a in self.allocations)


# --------------------------------------------------------------------------- validation


def _check_volume(field: str, value: float) -> None:
    if not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValidationError(field, f"must be a finite number >= 0, got {value!r}")


def _validate_capacity(cap: CapacityInputs) -> None:
    _check_volume("available_water", cap.available_water)
    _check_volume("extraction_limit", cap.extraction_limit)
    if cap.delivery_capacity is not None:
        _check_volume("delivery_capacity", cap.delivery_capacity)


def _validate_inputs(inputs: Sequence[AllocationInput], history_boost: float) -> None:
    if not isinstance(history_boost, (int, float)) or not math.isfinite(history_boost) or history_boost < 0:
        raise ValidationError("history_boost", f"must be a finite number >= 0, got {history_boost!r}")
    seen: set[str] = set()
    for item in inputs:
        if item.farmer_id in seen:
            raise ValidationError("farmer_id", f"duplicate farmer identifier {item.farmer_id!r}")
        seen.add(item.farmer_id)
        _check_volume("demand", item.demand)
        _check_volume("essential", item.essential)
        if item.essential > item.demand:
            raise ValidationError(
                "essential", f"essential demand {item.essential!r} exceeds demand {item.demand!r}"
            )
        if not isinstance(item.urgency, (int, float)) or not math.isfinite(item.urgency) or item.urgency <= 0:
            raise ValidationError("urgency", f"must be a finite number > 0, got {item.urgency!r}")
        u = item.under_service
        if not isinstance(u, (int, float)) or not math.isfinite(u) or not 0 <= u <= 1:
            raise ValidationError("under_service", f"must be between 0 and 1, got {u!r}")


# --------------------------------------------------------------------------- core


def compute_capacity(c: CapacityInputs) -> float:
    """Capacity = min(Available_Water, Extraction_Limit[, Delivery_Capacity])."""
    _validate_capacity(c)
    limits = [c.available_water, c.extraction_limit]
    if c.delivery_capacity is not None:
        limits.append(c.delivery_capacity)
    return float(min(limits))


def _binding_constraint(c: CapacityInputs, capacity: float, total_demand: float) -> str:
    if total_demand <= capacity:
        return BINDING_DEMAND_MET
    if c.extraction_limit == capacity:
        return BINDING_EXTRACTION
    if c.available_water == capacity:
        return BINDING_AVAILABLE
    return BINDING_DELIVERY


def weighted_fill(
    budget: float, caps: Mapping[str, float], weights: Mapping[str, float]
) -> dict[str, float]:
    """Progressive weighted filling of ``budget`` up to each Farmer's cap.

    Each Farmer ends with ``min(cap_i, lambda * w_i)`` for a common ``lambda``.
    Farmers with a non-positive cap or weight receive 0. The result does not
    depend on the order of the mappings because Farmers are processed in sorted
    identifier order.
    """
    ids = sorted(caps)
    result = {fid: 0.0 for fid in ids}
    active = [fid for fid in ids if caps[fid] > 0 and weights.get(fid, 0.0) > 0]
    if budget <= 0 or not active:
        return result

    if budget >= math.fsum(caps[fid] for fid in active):
        for fid in active:
            result[fid] = float(caps[fid])
        return result

    saturated_total: list[float] = []
    while active:
        remaining = budget - math.fsum(saturated_total)
        if remaining <= 0:
            break
        total_w = math.fsum(weights[fid] for fid in active)
        shares = {fid: remaining * weights[fid] / total_w for fid in active}
        saturated = [fid for fid in active if caps[fid] <= shares[fid]]
        if not saturated:
            for fid in active:
                result[fid] = min(shares[fid], float(caps[fid]))
            break
        for fid in saturated:
            result[fid] = float(caps[fid])
            saturated_total.append(float(caps[fid]))
        sat = set(saturated)
        active = [fid for fid in active if fid not in sat]
    return result


def allocate(
    inputs: Sequence[AllocationInput],
    cap: CapacityInputs,
    history_boost: float = 2.0,
) -> AllocationResult:
    """Divide Capacity among Farmers, Essential_Demand first.

    Raises ``ValidationError`` for negative or non-finite volumes, an
    essential demand above demand, non-positive urgency, an under-service score
    outside 0..1, a negative ``history_boost``, or duplicate identifiers.
    """
    _validate_inputs(inputs, history_boost)
    capacity = compute_capacity(cap)

    items = sorted(inputs, key=lambda i: i.farmer_id)
    priority = {i.farmer_id: i.urgency * (1.0 + history_boost * i.under_service) for i in items}
    demand = {i.farmer_id: float(i.demand) for i in items}
    essential = {i.farmer_id: float(i.essential) for i in items}
    extra = {fid: max(0.0, demand[fid] - essential[fid]) for fid in demand}

    total_demand = math.fsum(demand.values())
    total_essential = math.fsum(essential.values())

    if total_demand <= capacity:
        # Every need is met exactly.
        tier1 = dict(essential)
        tier2 = extra
    else:
        tier1 = weighted_fill(
            capacity, essential, {fid: essential[fid] * priority[fid] for fid in essential}
        )
        if capacity < total_essential:
            # Essential needs are not all met, so nothing goes beyond them (Req 4.5).
            tier2 = {fid: 0.0 for fid in demand}
        else:
            budget2 = max(0.0, capacity - math.fsum(tier1.values()))
            tier2 = weighted_fill(budget2, extra, {fid: extra[fid] * priority[fid] for fid in extra})

    allocations = []
    for fid in demand:
        t1 = min(tier1[fid], essential[fid])
        total = min(demand[fid], t1 + tier2[fid])
        allocations.append(
            FarmerAllocation(
                farmer_id=fid,
                demand=demand[fid],
                essential=essential[fid],
                priority=priority[fid],
                tier1=t1,
                tier2=total - t1,
                total=total,
            )
        )

    return AllocationResult(
        capacity=capacity,
        binding_constraint=_binding_constraint(cap, capacity, total_demand),
        allocations=tuple(allocations),
    )
