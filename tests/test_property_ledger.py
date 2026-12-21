"""Property tests for the append-only allocation ledger."""
from __future__ import annotations

import math
import tempfile
from pathlib import Path

import pytest
from hypothesis import given, strategies as st

from fairflow.allocator import FarmerAllocation, allocate
from fairflow.ledger import AllocationLedger, satisfaction_ratio
from strategies import allocation_inputs, capacity_inputs


def _records_for_satisfaction(values: list[float]) -> list[FarmerAllocation]:
    allocations: list[FarmerAllocation] = []
    for index, satisfaction in enumerate(values):
        farmer_id = f"F{index:02d}"
        demand = 100.0
        essential = 50.0
        total = demand * satisfaction
        tier1 = min(total, essential)
        allocations.append(
            FarmerAllocation(
                farmer_id=farmer_id,
                demand=demand,
                essential=essential,
                priority=1.0,
                tier1=tier1,
                tier2=total - tier1,
                total=total,
            )
        )
    return allocations


@st.composite
def _ledger_history(draw):
    farmer_count = draw(st.integers(min_value=1, max_value=8))
    cycle_count = draw(st.integers(min_value=1, max_value=7))
    satisfaction = st.floats(min_value=0.0, max_value=1.0, allow_nan=False, allow_infinity=False)

    revisions: list[list[list[float]]] = []
    for _ in range(cycle_count):
        revision_count = draw(st.integers(min_value=1, max_value=2))
        cycle_revisions = [
            draw(st.lists(satisfaction, min_size=farmer_count, max_size=farmer_count))
            for _ in range(revision_count)
        ]
        revisions.append(cycle_revisions)

    window = draw(st.integers(min_value=1, max_value=cycle_count + 2))
    return revisions, window


@st.composite
def _committed_ledgers(draw):
    inputs = draw(allocation_inputs(min_size=1, max_size=8))
    capacities = draw(st.lists(capacity_inputs(), min_size=1, max_size=6))
    ledger = AllocationLedger()
    for index, cap in enumerate(capacities):
        result = allocate(inputs, cap)
        cycle_id = f"C{index // 2:02d}"
        revision = index % 2 + 1
        ledger.append_revision(cycle_id, revision, result.allocations)
    return ledger


# Feature: fairflow-irrigation-fairness, Property 14: The ledger is append-only and complete
@given(inputs=allocation_inputs(min_size=1, max_size=8), capacities=st.lists(capacity_inputs(), min_size=1, max_size=6))
def test_ledger_is_append_only_and_complete(inputs, capacities) -> None:
    ledger = AllocationLedger()

    for index, cap in enumerate(capacities):
        result = allocate(inputs, cap)
        cycle_id = f"C{index // 2:02d}"
        revision = index % 2 + 1
        before = ledger.records()

        ledger.append_revision(cycle_id, revision, result.allocations)
        after = ledger.records()
        added = after[len(before) :]

        assert after[: len(before)] == before
        assert len(added) == len(inputs)
        assert {record.farmer_id for record in added} == {item.farmer_id for item in inputs}
        for record in added:
            allocation = result.by_farmer()[record.farmer_id]
            assert record.cycle_id == cycle_id
            assert record.revision == revision
            assert record.demand == allocation.demand
            assert record.essential == allocation.essential
            assert record.allocated == allocation.total
            assert record.satisfaction == satisfaction_ratio(allocation.total, allocation.demand)


# Feature: fairflow-irrigation-fairness, Property 15: Under_Service_Score follows the reference definition
@given(case=_ledger_history())
def test_under_service_scores_match_the_reference_definition(case) -> None:
    revisions, window = case
    ledger = AllocationLedger()
    farmer_count = len(revisions[0][0])
    farmer_ids = [f"F{index:02d}" for index in range(farmer_count)]

    for cycle_index, cycle_revisions in enumerate(revisions):
        for revision, values in enumerate(cycle_revisions, start=1):
            ledger.append_revision(f"C{cycle_index:02d}", revision, _records_for_satisfaction(values))

    selected_cycles = list(range(max(0, len(revisions) - window), len(revisions)))
    latest_values = [revisions[index][-1] for index in selected_cycles]
    farmer_means = {
        farmer_index: math.fsum(values[farmer_index] for values in latest_values) / len(latest_values)
        for farmer_index in range(farmer_count)
    }
    network_mean = math.fsum(farmer_means.values()) / farmer_count
    expected = {
        farmer_id: min(1.0, max(0.0, network_mean - farmer_means[index]))
        for index, farmer_id in enumerate(farmer_ids)
    }

    scores = ledger.under_service_scores(farmer_ids + ["UNKNOWN"], window=window)

    assert scores["UNKNOWN"] == 0.0
    for farmer_id in farmer_ids:
        assert 0.0 <= scores[farmer_id] <= 1.0
        assert scores[farmer_id] == pytest.approx(expected[farmer_id], rel=0.0, abs=1e-12)

    for record in ledger.records():
        expected_satisfaction = record.allocated / record.demand if record.demand else 1.0
        assert record.satisfaction == pytest.approx(expected_satisfaction, rel=0.0, abs=1e-12)


# Feature: fairflow-irrigation-fairness, Property 16: Ledger save and load round trip
@given(ledger=_committed_ledgers())
def test_ledger_save_and_load_round_trip(ledger) -> None:
    with tempfile.TemporaryDirectory() as directory:
        path = Path(directory) / "ledger.json"

        ledger.save(path)
        loaded = AllocationLedger.load(path)

    assert loaded.records() == ledger.records()
