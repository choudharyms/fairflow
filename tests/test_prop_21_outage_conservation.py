# Feature: fairflow-irrigation-fairness, Property 21: An Outage conserves volume
"""Property 21: for any cycle result and valid Outage, the revised Capacity
equals ``min(capacity - total delivered, Delivery_Capacity of windows after the
Outage end)`` floored at 0, the revised allocation is computed on residual
demand ``max(0, demand - delivered)``, each Farmer's final volume equals
delivered plus revised allocation and is at most that Farmer's Water_Demand,
and the total of final volumes is at most the original Capacity.
**Validates: Requirements 7.3, 7.4, 7.6**
"""

from __future__ import annotations

import dataclasses
import math

from hypothesis import assume, event, given
from hypothesis import strategies as st

from fairflow.ledger import AllocationLedger
from fairflow.models import EPS
from fairflow.scenarios import Outage, apply_outage, run_cycle
from fairflow.scheduler import MINUTES_PER_HOUR
from strategies import MINUTES_PER_DAY, cycle_configs, farmer_lists

REL_TOL = 1e-9

positive_volumes = st.floats(min_value=1.0, max_value=1e5, allow_nan=False, allow_infinity=False)
pump_rates = st.floats(min_value=0.5, max_value=500.0, allow_nan=False, allow_infinity=False)
start_fractions = st.floats(min_value=0.0, max_value=1.0, exclude_max=True, allow_nan=False)
end_fractions = st.floats(min_value=0.0, max_value=1.0, exclude_min=True, allow_nan=False)


@st.composite
def scheduled_cycle_configs(draw):
    """A Cycle_Config with at least one Power_Window, positive pump rate, and water to give."""
    cfg = draw(cycle_configs(min_windows=1, max_windows=4))
    return dataclasses.replace(
        cfg,
        et0_mm_per_day=draw(st.floats(min_value=1.0, max_value=12.0, allow_nan=False)),
        available_water=draw(positive_volumes),
        extraction_limit=draw(positive_volumes),
        pump_rate_m3_per_h=draw(pump_rates),
    )


def oracle_remaining_delivery(windows, outage_end: float, rate: float) -> float:
    """Pump volume left in the Power_Windows clipped to start at the Outage end."""
    minutes = 0.0
    for w in windows:
        start = max(w.start, outage_end)
        if w.end > start:
            minutes += w.end - start
    return rate * minutes / MINUTES_PER_HOUR


def tol(scale: float) -> float:
    """Absolute EPS plus a relative allowance for float error at large volumes."""
    return EPS + REL_TOL * abs(scale)


@given(
    farmers=farmer_lists(min_size=1, max_size=6),
    cfg=scheduled_cycle_configs(),
    data=st.data(),
)
def test_outage_conserves_volume(farmers, cfg, data):
    ledger = AllocationLedger()
    result = run_cycle(farmers, cfg, ledger, "C1")
    slots = result.schedule.slots
    assume(slots)

    # Choose an Outage that overlaps a chosen slot: start inside it, end later in the cycle.
    slot = slots[data.draw(st.integers(0, len(slots) - 1), label="slot index")]
    start = slot.start + data.draw(start_fractions, label="start fraction") * (slot.end - slot.start)
    cycle_end = cfg.cycle_days * MINUTES_PER_DAY
    horizon = max(cycle_end, slot.end)
    end = start + data.draw(end_fractions, label="end fraction") * (horizon - start)
    assume(slot.start <= start < slot.end and end > start)
    outage = Outage(start=start, end=end)

    revised = apply_outage(result, outage, ledger)
    assert revised.revision == result.revision + 1, "an overlapping Outage must add a revision"
    assert revised.revised_capacity is not None and revised.revised_allocation is not None

    capacity = result.allocation.capacity
    rate = cfg.pump_rate_m3_per_h
    delivered = {fid: revised.delivered.get(fid, 0.0) for fid in result.demands}
    total_delivered = math.fsum(delivered.values())

    # Req 7.3: revised Capacity = max(0, min(capacity - delivered, remaining delivery)).
    remaining = oracle_remaining_delivery(cfg.windows, outage.end, rate)
    expected_capacity = max(0.0, min(capacity - total_delivered, remaining))
    assert math.isclose(
        revised.revised_capacity, expected_capacity, rel_tol=REL_TOL, abs_tol=EPS
    ), f"revised Capacity {revised.revised_capacity} != oracle {expected_capacity}"
    event("delivery-bound" if remaining < capacity - total_delivered else "capacity-bound")

    revised_totals = revised.revised_allocation.totals()
    final_totals = revised.totals()
    for fid, d in result.demands.items():
        residual = max(0.0, d.demand - delivered[fid])
        got_revised = revised_totals.get(fid, 0.0)
        # Req 7.4: the revised allocation is drawn from residual demand only.
        assert got_revised <= residual + tol(d.demand), (
            f"{fid}: revised {got_revised} exceeds residual demand {residual}"
        )
        # Req 7.6: final = delivered + revised, and never above Water_Demand.
        final = final_totals[fid]
        want = delivered[fid] + got_revised
        assert math.isclose(final, want, rel_tol=REL_TOL, abs_tol=EPS), (
            f"{fid}: final {final} != delivered {delivered[fid]} + revised {got_revised}"
        )
        assert final <= d.demand + tol(d.demand), f"{fid}: final {final} > demand {d.demand}"

    # Req 7.3 / 7.6: the revised allocation fits the revised Capacity and the
    # final volumes fit the original Capacity.
    revised_sum = math.fsum(revised_totals.values())
    assert revised_sum <= revised.revised_capacity + tol(capacity), (
        f"revised total {revised_sum} > revised Capacity {revised.revised_capacity}"
    )
    final_sum = math.fsum(final_totals.values())
    assert final_sum <= capacity + tol(capacity), (
        f"final total {final_sum} > original Capacity {capacity}"
    )
    assert revised.allocation.capacity == capacity, "final result must keep the original Capacity"
