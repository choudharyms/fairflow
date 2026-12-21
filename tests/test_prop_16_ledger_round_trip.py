# Feature: fairflow-irrigation-fairness, Property 16: Ledger save and load round trip
"""Property 16: Ledger save and load round trip.

For any ledger, saving it to a file and loading the file gives a ledger with
equal records.

**Validates: Requirements 5.8**
"""

from __future__ import annotations

import sys
import tempfile
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from fairflow.allocator import FarmerAllocation
from fairflow.ledger import AllocationLedger

# Finite, non-negative floats including awkward values: zero (both signs),
# the smallest subnormal, values near the normal/subnormal boundary, and
# values near the largest finite double.
AWKWARD = (
    0.0,
    -0.0,
    5e-324,
    sys.float_info.min,
    sys.float_info.min / 3,
    1e-300,
    0.1,
    1 / 3,
    1e15 + 0.3,
    2.0**53 + 2,
    1e300,
    sys.float_info.max,
)
awkward_floats = st.one_of(
    st.sampled_from(AWKWARD),
    st.floats(min_value=0.0, max_value=sys.float_info.max, allow_nan=False, allow_infinity=False),
    st.floats(min_value=0.0, max_value=1e-300, allow_nan=False, allow_infinity=False),
)

# Identifiers: any non-empty text, including unicode and JSON-special characters.
identifiers = st.text(min_size=1, max_size=12)


@st.composite
def farmer_allocation(draw, fid: str) -> FarmerAllocation:
    demand = draw(st.one_of(st.just(0.0), awkward_floats))
    essential = demand * draw(st.floats(min_value=0.0, max_value=1.0))
    total = draw(st.one_of(st.just(0.0), st.just(demand), st.just(essential), awkward_floats))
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
def ledgers(draw) -> AllocationLedger:
    """A ledger built by appending revisions with unique (cycle_id, revision) pairs.

    May be empty (no appends) and may contain revisions with no Farmers.
    """
    cycle_ids = draw(st.lists(identifiers, min_size=1, max_size=4, unique=True))
    n = draw(st.integers(0, 6))
    ledger = AllocationLedger()
    latest: dict[str, int] = {}
    for _ in range(n):
        cycle_id = draw(st.sampled_from(cycle_ids))
        # Revisions increase per cycle; gaps are allowed, duplicates are not.
        revision = latest.get(cycle_id, 0) + draw(st.integers(1, 3))
        latest[cycle_id] = revision
        fids = draw(st.lists(identifiers, max_size=6, unique=True))
        allocations = [draw(farmer_allocation(fid)) for fid in fids]
        ledger.append_revision(cycle_id, revision, allocations)
    return ledger


@given(ledger=ledgers(), window=st.integers(1, 8), extra_id=identifiers)
def test_save_then_load_gives_equal_records(ledger, window, extra_id):
    original = ledger.records()
    farmer_ids = sorted({r.farmer_id for r in original} | {extra_id})

    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "ledger.json"
        ledger.save(path)
        loaded = AllocationLedger.load(path)

    assert loaded.records() == original
    # Exact float identity, not just ==, so -0.0 and subnormals survive bit for bit.
    for a, b in zip(loaded.records(), original):
        for field in ("demand", "essential", "allocated", "satisfaction"):
            assert repr(getattr(a, field)) == repr(getattr(b, field))
    assert loaded.cycle_ids() == ledger.cycle_ids()
    assert loaded.under_service_scores(farmer_ids, window) == ledger.under_service_scores(
        farmer_ids, window
    )
    # Saving must not change the source ledger.
    assert ledger.records() == original
