# Feature: fairflow-irrigation-fairness, Property 13: Position does not affect allocation
"""Property 13: Position does not affect allocation.

For any valid Farmer pair that differs only in Position, with equal ledger
history, a full ``plan_cycle`` gives both Farmers the same allocation.

The pair is built from one generated Farmer with ``dataclasses.replace``: only
the identifier (``PA``/``PB``) and the Position differ. Conveyance_Efficiency is
a separate field and stays equal, so Position alone is varied. Other Farmers may
share the network, and the ledger history gives both pair members identical
records in every cycle, so their Under_Service_Scores are equal.

**Validates: Requirements 5.7**
"""
from __future__ import annotations

import dataclasses
import math

from hypothesis import given
from hypothesis import strategies as st

from fairflow.allocator import FarmerAllocation
from fairflow.ledger import AllocationLedger
from fairflow.models import EPS
from fairflow.scenarios import plan_cycle
from strategies import cycle_configs, farmer_lists, farmers, unit_interval, volumes

history_boosts = st.one_of(
    st.just(0.0),
    st.just(2.0),
    st.floats(min_value=0.0, max_value=10.0, allow_nan=False, allow_infinity=False),
)


def _record(fid: str, demand: float, allocated: float) -> FarmerAllocation:
    """A ledger-ready record; the ledger reads farmer_id, demand, essential, total."""
    return FarmerAllocation(
        farmer_id=fid,
        demand=demand,
        essential=0.0,
        priority=1.0,
        tier1=0.0,
        tier2=allocated,
        total=allocated,
    )


@st.composite
def position_pairs(draw):
    """Two Farmers equal in every field except identifier and Position."""
    base = draw(farmers())
    pos_a, pos_b = draw(st.lists(unit_interval, min_size=2, max_size=2, unique=True))
    return (
        dataclasses.replace(base, farmer_id="PA", name="Farmer PA", position=pos_a),
        dataclasses.replace(base, farmer_id="PB", name="Farmer PB", position=pos_b),
    )


@st.composite
def equal_history_ledgers(draw, other_ids: list[str]) -> AllocationLedger:
    """A ledger (possibly empty) where PA and PB have identical records in every cycle."""
    ledger = AllocationLedger()
    for c in range(draw(st.integers(0, 4))):
        records = []
        if draw(st.booleans()):  # the pair takes part in this cycle, both or neither
            demand = draw(volumes)
            allocated = demand * draw(unit_interval)
            records += [_record("PA", demand, allocated), _record("PB", demand, allocated)]
        for fid in other_ids:
            if draw(st.booleans()):
                demand = draw(volumes)
                records.append(_record(fid, demand, demand * draw(unit_interval)))
        for revision in range(1, draw(st.integers(1, 2)) + 1):
            ledger.append_revision(f"H{c}", revision, records)
    return ledger


@st.composite
def scenarios(draw):
    pair = draw(position_pairs())
    others = draw(st.one_of(st.just([]), farmer_lists(min_size=1, max_size=8)))
    ledger = draw(equal_history_ledgers([f.farmer_id for f in others]))
    return pair, others, ledger


@given(scenario=scenarios(), cfg=cycle_configs(), boost=history_boosts, pair_first=st.booleans())
def test_position_does_not_affect_allocation(scenario, cfg, boost, pair_first):
    (a, b), others, ledger = scenario
    network = [a, b, *others] if pair_first else [*others, b, a]

    result = plan_cycle(network, cfg, ledger, "C1", history_boost=boost)

    assert result.under_service["PA"] == result.under_service["PB"]
    totals = result.totals()
    assert math.isclose(totals["PA"], totals["PB"], rel_tol=0.0, abs_tol=EPS), (
        f"PA (position {a.position}) got {totals['PA']}, "
        f"PB (position {b.position}) got {totals['PB']}"
    )
