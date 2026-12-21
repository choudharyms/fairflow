# Feature: fairflow-irrigation-fairness, Property 34: Committed cycles rebuild exactly and history is stable
"""Property 34: Committed cycles rebuild exactly and history is stable.

For any sequence of committed cycles with Farmer adds, edits, and deletes
between them, the ledger rows of earlier cycles never change, and rebuilding
each committed cycle gives allocations equal to its stored ledger records
within ``EPS``.

Every example commits up to four cycles and then re-plans each of them, so
this test runs ``max_examples=100``, the minimum of Req 12.5, instead of the
profile's 200.

**Validates: Requirements 14.7, 15.5, 15.6, 15.7**
"""

from __future__ import annotations

import dataclasses
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from fairflow.config import MINUTES_PER_DAY
from fairflow.errors import ValidationError
from fairflow.models import EPS
from fairflow.web.services import commit_cycle, rebuild_cycle
from fairflow.web.store import MAX_DAILY_WINDOWS, Store, cycle_id_for
from fairflow.web.types import DailySettings, FarmerFields
from strategies import farmers

names = st.text(alphabet=st.characters(exclude_categories=("Cs",)), min_size=1, max_size=30).map(str.strip).filter(bool)


@st.composite
def farmer_fields(draw) -> FarmerFields:
    """Valid FarmerFields derived from a generated valid Farmer."""
    farmer = draw(farmers())
    return FarmerFields(
        name=draw(names),
        area_ha=farmer.area_ha,
        crop=farmer.crop,
        stage=farmer.stage,
        soil_moisture=farmer.soil_moisture,
        position=farmer.position,
        conveyance_efficiency=farmer.conveyance_efficiency,
    )


@st.composite
def daily_settings(draw) -> DailySettings:
    """Valid Settings-page values: up to four non-overlapping daily windows."""
    n = draw(st.integers(0, MAX_DAILY_WINDOWS))
    points = sorted(draw(st.lists(st.integers(0, MINUTES_PER_DAY), min_size=2 * n, max_size=2 * n, unique=True)))
    windows = tuple((points[2 * i], points[2 * i + 1]) for i in range(n))
    return DailySettings(
        cycle_days=draw(st.floats(min_value=0.5, max_value=14.0, allow_nan=False)),
        et0_mm_per_day=draw(st.floats(min_value=0.0, max_value=12.0, allow_nan=False)),
        available_water=draw(st.floats(min_value=0.0, max_value=1e5, allow_nan=False)),
        extraction_limit=draw(st.floats(min_value=0.0, max_value=1e5, allow_nan=False)),
        pump_rate_m3_per_h=draw(st.floats(min_value=0.0, max_value=500.0, allow_nan=False)),
        daily_windows=windows,
    )


# One step: an optional Farmer change, an optional settings change, then a commit.
farmer_changes = st.one_of(
    st.none(),
    st.tuples(st.just("add"), farmer_fields()),
    st.tuples(st.just("edit"), st.integers(0, 20), farmer_fields()),
    st.tuples(st.just("delete"), st.integers(0, 20)),
)
steps = st.lists(
    st.tuples(farmer_changes, st.one_of(st.none(), daily_settings())),
    min_size=1,
    max_size=4,
)
initial_farmers = st.one_of(
    st.tuples(st.just("fields"), st.lists(farmer_fields(), min_size=1, max_size=4)),
    st.tuples(st.just("demo"), st.integers(0, 10_000)),
)


def _apply_change(store: Store, change) -> None:
    if change is None:
        return
    current = store.list_farmers()
    if change[0] == "add":
        store.add_farmer(change[1])
    elif change[0] == "edit" and current:
        target = current[change[1] % len(current)]
        fields = change[2]
        store.update_farmer(
            dataclasses.replace(target, **{k: getattr(fields, k) for k in FarmerFields.__dataclass_fields__})
        )
    elif change[0] == "delete" and current:
        store.delete_farmer(current[change[1] % len(current)].farmer_id)


def _ledger_rows(store: Store, cycle_ids: list[str]) -> dict[str, tuple]:
    return {cid: store.ledger_records(cid) for cid in cycle_ids}


@settings(max_examples=100)
@given(initial=initial_farmers, plan=steps)
def test_committed_cycles_rebuild_exactly_and_history_is_stable(initial, plan) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        store = Store(Path(tmp) / "fairflow.db")
        if initial[0] == "fields":
            for fields in initial[1]:
                store.add_farmer(fields)
        else:
            store.load_demo_network(seed=initial[1], count=10)

        committed: list[str] = []
        farmers_at_commit: dict[str, list] = {}
        previous: dict[str, tuple] = {}

        for change, new_settings in plan:
            _apply_change(store, change)
            if new_settings is not None:
                store.save_config(new_settings)

            farmers_now = store.list_farmers()
            if not farmers_now:
                # Committing with no Farmers is rejected and stores nothing (Req 14.11).
                with pytest.raises(ValidationError) as excinfo:
                    commit_cycle(store, "tester")
                assert excinfo.value.field == "farmers"
                assert [c.cycle_id for c in store.list_cycles()] == committed
                continue

            result = commit_cycle(store, "tester")
            committed.append(result.cycle_id)
            farmers_at_commit[result.cycle_id] = farmers_now

            # Identifiers are C1..Cn in commit order (Req 15.6).
            assert committed == [cycle_id_for(i) for i in range(1, len(committed) + 1)]
            assert [c.cycle_id for c in store.list_cycles()] == committed

            # Ledger rows of earlier cycles are unchanged (Req 14.7, 15.5).
            rows = _ledger_rows(store, committed)
            for cid, old_rows in previous.items():
                assert rows[cid] == old_rows
            # The new cycle has one revision-1 row per Farmer in its snapshot.
            new_rows = rows[result.cycle_id]
            assert sorted(r.farmer_id for r in new_rows) == [f.farmer_id for f in farmers_now]
            assert all(r.revision == 1 for r in new_rows)
            previous = rows

        # Rebuilding every committed cycle reproduces its stored records (Req 15.6, 15.7).
        for cid in committed:
            snapshot = store.get_cycle(cid)
            assert snapshot is not None
            assert list(snapshot.farmers) == farmers_at_commit[cid]
            rebuilt = rebuild_cycle(store, cid).allocation.by_farmer()
            stored = {r.farmer_id: r for r in store.ledger_records(cid) if r.revision == 1}
            assert set(rebuilt) == set(stored)
            for fid, record in stored.items():
                assert abs(rebuilt[fid].total - record.allocated) <= EPS
