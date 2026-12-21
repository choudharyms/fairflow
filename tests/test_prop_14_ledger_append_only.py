# Feature: fairflow-irrigation-fairness, Property 14: The ledger is append-only and complete
"""Property 14: The ledger is append-only and complete.

For any ledger and any sequence of appended revisions, the records before each
append are an unchanged prefix of the records after it, and each append adds
exactly one record per Farmer with the cycle identifier, revision, demand,
essential demand, allocated volume, and Satisfaction_Ratio. Applying an Outage
that overlaps a slot appends a new revision and keeps earlier records unchanged.

**Validates: Requirements 5.1, 5.2, 7.7**
"""

from __future__ import annotations

import dataclasses

from hypothesis import assume, given
from hypothesis import strategies as st

from fairflow.allocator import FarmerAllocation
from fairflow.ledger import AllocationLedger, satisfaction_ratio
from fairflow.scenarios import Outage, apply_outage, run_cycle
from strategies import cycle_configs, farmer_id, farmer_lists, volumes

CYCLE_IDS = ("C1", "C2", "C3")


# --------------------------------------------------------------------------- helpers


def assert_append(before, after, cycle_id, revision, allocations):
    """``after`` is ``before`` plus exactly one correct record per allocation."""
    assert after[: len(before)] == before
    added = after[len(before):]
    assert len(added) == len(allocations)

    by_farmer = {a.farmer_id: a for a in allocations}
    assert {r.farmer_id for r in added} == set(by_farmer)
    for r in added:
        a = by_farmer[r.farmer_id]
        assert r.cycle_id == cycle_id
        assert r.revision == revision
        assert r.demand == a.demand
        assert r.essential == a.essential
        assert r.allocated == a.total
        assert r.satisfaction == satisfaction_ratio(a.total, a.demand)


@st.composite
def farmer_allocation(draw, fid: str) -> FarmerAllocation:
    demand = draw(st.one_of(st.just(0.0), volumes))
    essential = demand * draw(st.floats(min_value=0.0, max_value=1.0))
    total = draw(st.one_of(st.just(0.0), st.just(demand), volumes))
    tier1 = min(total, essential)
    return FarmerAllocation(
        farmer_id=fid,
        demand=demand,
        essential=essential,
        priority=1.0,
        tier1=tier1,
        tier2=total - tier1,
        total=total,
    )


@st.composite
def revision_batches(draw):
    """A list of ``(cycle_id, allocations)`` appends; revisions are assigned later."""
    n = draw(st.integers(1, 8))
    batches = []
    for _ in range(n):
        cycle_id = draw(st.sampled_from(CYCLE_IDS))
        k = draw(st.integers(0, 6))
        indices = draw(st.lists(st.integers(0, 20), min_size=k, max_size=k, unique=True))
        allocations = [draw(farmer_allocation(farmer_id(i))) for i in indices]
        batches.append((cycle_id, allocations))
    return batches


# --------------------------------------------------------------------------- properties


@given(batches=revision_batches())
def test_append_revision_keeps_prefix_and_adds_one_record_per_farmer(batches):
    ledger = AllocationLedger()
    latest: dict[str, int] = {}
    for cycle_id, allocations in batches:
        revision = latest.get(cycle_id, 0) + 1
        latest[cycle_id] = revision

        before = ledger.records()
        ledger.append_revision(cycle_id, revision, allocations)
        after = ledger.records()

        assert_append(before, after, cycle_id, revision, allocations)


@st.composite
def outage_configs(draw):
    """The default Cycle_Config, or a generated one able to schedule water."""
    if draw(st.booleans()):
        return None
    cfg = draw(cycle_configs(min_windows=1, max_windows=4))
    return dataclasses.replace(
        cfg,
        et0_mm_per_day=draw(st.floats(min_value=1.0, max_value=12.0)),
        available_water=draw(st.floats(min_value=1.0, max_value=1e5)),
        extraction_limit=draw(st.floats(min_value=1.0, max_value=1e5)),
        pump_rate_m3_per_h=draw(st.floats(min_value=1.0, max_value=500.0)),
    )


@given(
    farmers=farmer_lists(min_size=1, max_size=8),
    cfg=outage_configs(),
    with_history=st.booleans(),
    start_frac=st.floats(min_value=0.0, max_value=0.9),
    end_frac=st.floats(min_value=0.1, max_value=1.0),
)
def test_outage_appends_new_revision_and_keeps_earlier_records(
    farmers, cfg, with_history, start_frac, end_frac
):
    ledger = AllocationLedger()
    if with_history:
        before = ledger.records()
        prior = run_cycle(farmers, cfg, ledger, "C0")
        assert_append(before, ledger.records(), "C0", 1, prior.allocation.allocations)

    before = ledger.records()
    result = run_cycle(farmers, cfg, ledger, "C1")
    assert_append(before, ledger.records(), "C1", 1, result.allocation.allocations)
    assert len(result.allocation.allocations) == len(farmers)

    assume(result.schedule.slots)
    first = min(result.schedule.slots, key=lambda s: (s.start, s.end))
    start = first.start + start_frac * (first.end - first.start)
    end = start + end_frac * (first.end - start)
    assume(first.start <= start < end <= first.end)

    before = ledger.records()
    revised = apply_outage(result, Outage(start, end), ledger)
    after = ledger.records()

    assert revised.revision == result.revision + 1
    assert_append(before, after, "C1", revised.revision, revised.allocation.allocations)
    assert len(revised.allocation.allocations) == len(farmers)
