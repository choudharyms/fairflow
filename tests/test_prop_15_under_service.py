# Feature: fairflow-irrigation-fairness, Property 15: Under_Service_Score follows the reference definition
"""Property 15: Under_Service_Score follows the reference definition.

For any ledger and window, each Under_Service_Score lies in 0 to 1 and equals
the clamped difference between the network mean and the Farmer's mean
Satisfaction_Ratio over the latest revision of each of the last N cycles, a
Farmer without records scores 0, and each Satisfaction_Ratio equals allocated
over demand, or 1 when demand is zero (clamped to [0, 1]).

**Validates: Requirements 5.3, 5.4**

The reference below is computed only from what the test appended, never from
ledger internals.
"""
from __future__ import annotations

import math

from hypothesis import given
from hypothesis import strategies as st

from fairflow.allocator import FarmerAllocation
from fairflow.ledger import AllocationLedger

FARMER_POOL = [f"F{i:02d}" for i in range(8)]
# Identifiers that are never written to the ledger.
ABSENT_IDS = ["X00", "X01", "F99"]
CYCLE_POOL = [f"C{i}" for i in range(8)]


# --------------------------------------------------------------------------- strategies


@st.composite
def allocation(draw, farmer_id: str) -> FarmerAllocation:
    demand = draw(
        st.one_of(
            st.just(0.0),
            st.floats(min_value=0.0, max_value=1e4, allow_nan=False, allow_infinity=False),
        )
    )
    # Allocated may exceed demand, which exercises the clamp to 1.
    allocated = draw(
        st.one_of(
            st.just(0.0),
            st.floats(min_value=0.0, max_value=1.5, allow_nan=False).map(lambda f: f * demand),
            st.floats(min_value=0.0, max_value=1e4, allow_nan=False, allow_infinity=False),
        )
    )
    essential = draw(st.floats(min_value=0.0, max_value=1.0, allow_nan=False)) * demand
    return FarmerAllocation(
        farmer_id=farmer_id,
        demand=demand,
        essential=essential,
        priority=1.0,
        tier1=min(allocated, essential),
        tier2=allocated - min(allocated, essential),
        total=allocated,
    )


@st.composite
def revision_appends(draw) -> list[tuple[str, int, list[FarmerAllocation]]]:
    """Appends with unique (cycle_id, revision) pairs, in arbitrary order.

    Each append has at least one Farmer so every append produces records.
    """
    keys = draw(
        st.lists(
            st.tuples(st.sampled_from(CYCLE_POOL), st.integers(1, 3)),
            min_size=0,
            max_size=12,
            unique=True,
        )
    )
    appends = []
    for cycle_id, revision in keys:
        ids = draw(st.lists(st.sampled_from(FARMER_POOL), min_size=1, max_size=len(FARMER_POOL), unique=True))
        appends.append((cycle_id, revision, [draw(allocation(fid)) for fid in ids]))
    return appends


# --------------------------------------------------------------------------- reference


def ref_satisfaction(allocated: float, demand: float) -> float:
    if demand == 0:
        return 1.0
    return min(1.0, max(0.0, allocated / demand))


def ref_scores(
    appends: list[tuple[str, int, list[FarmerAllocation]]],
    farmer_ids: list[str],
    window: int,
) -> dict[str, float]:
    # Cycles in order of first appearance.
    cycles: list[str] = []
    for cycle_id, _, _ in appends:
        if cycle_id not in cycles:
            cycles.append(cycle_id)
    recent = cycles[-window:] if cycles else []

    sats: dict[str, list[float]] = {}
    for cycle_id in recent:
        latest = max(rev for cid, rev, _ in appends if cid == cycle_id)
        for cid, rev, allocs in appends:
            if cid == cycle_id and rev == latest:
                for a in allocs:
                    sats.setdefault(a.farmer_id, []).append(ref_satisfaction(a.total, a.demand))

    if not sats:
        return {fid: 0.0 for fid in farmer_ids}
    means = {fid: math.fsum(v) / len(v) for fid, v in sats.items()}
    network_mean = math.fsum(means.values()) / len(means)
    return {
        fid: min(1.0, max(0.0, network_mean - means[fid])) if fid in means else 0.0
        for fid in farmer_ids
    }


# --------------------------------------------------------------------------- property


@given(
    appends=revision_appends(),
    window=st.integers(1, 6),
    farmer_ids=st.lists(st.sampled_from(FARMER_POOL + ABSENT_IDS), min_size=1, max_size=11, unique=True),
)
def test_under_service_score_matches_reference(appends, window, farmer_ids):
    ledger = AllocationLedger()
    for cycle_id, revision, allocs in appends:
        ledger.append_revision(cycle_id, revision, allocs)

    # Each Satisfaction_Ratio equals allocated / demand (1 when demand is 0), clamped to 0..1.
    for record in ledger.records():
        assert 0.0 <= record.satisfaction <= 1.0
        assert math.isclose(
            record.satisfaction, ref_satisfaction(record.allocated, record.demand), abs_tol=1e-12
        ), record

    scores = ledger.under_service_scores(farmer_ids, window=window)
    expected = ref_scores(appends, farmer_ids, window)

    assert set(scores) == set(farmer_ids)
    for fid in farmer_ids:
        assert 0.0 <= scores[fid] <= 1.0, (fid, scores[fid])
        assert math.isclose(scores[fid], expected[fid], abs_tol=1e-12), (fid, scores[fid], expected[fid])
        if fid in ABSENT_IDS:
            assert scores[fid] == 0.0
