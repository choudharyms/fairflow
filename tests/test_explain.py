"""Example tests for the Explainer (explain.py)."""

from __future__ import annotations

import dataclasses

import pytest

from fairflow.allocator import BINDING_DEMAND_MET, BINDING_EXTRACTION
from fairflow.config import DEFAULT_CONFIG
from fairflow.errors import ComparisonError, ValidationError
from fairflow.explain import CONSTRAINT_LABELS, explain
from fairflow.ledger import AllocationLedger, LedgerRecord
from fairflow.models import EPS
from fairflow.network import generate_network
from fairflow.scenarios import plan_cycle, run_cycle


@pytest.fixture
def farmers():
    return generate_network(42, 12)


def _history_ledger(farmers, under_served: str = "F01", cycles: int = 3) -> AllocationLedger:
    """A ledger where one Farmer was poorly served in every past cycle."""
    records = []
    for c in range(cycles):
        for f in farmers:
            sat = 0.2 if f.farmer_id == under_served else 0.9
            records.append(
                LedgerRecord(f"H{c}", 1, f.farmer_id, 100.0, 50.0, 100.0 * sat, sat)
            )
    return AllocationLedger(records)


def test_one_explanation_per_farmer_matching_the_allocation(farmers):
    ledger = AllocationLedger()
    result = run_cycle(farmers, None, ledger, "C1")
    # Scores read after the cycle include it; the explanation must still report
    # the scores the allocation actually used (all 0 for an empty ledger).
    post_scores = ledger.under_service_scores([f.farmer_id for f in farmers])
    out = explain(result, post_scores, cycles_considered=0)

    assert list(out) == sorted(f.farmer_id for f in farmers)
    by_farmer = result.allocation.by_farmer()
    totals = result.totals()
    for fid, e in out.items():
        d = result.demands[fid]
        assert e.demand == d.demand
        assert e.essential == d.essential
        assert e.urgency == d.urgency
        assert e.priority == by_farmer[fid].priority
        assert e.allocated == totals[fid]
        assert e.essential_granted + e.extra_granted == pytest.approx(e.allocated, abs=EPS)
        assert 0 <= e.essential_granted <= e.essential + EPS
        assert e.binding_constraint == BINDING_EXTRACTION
        assert e.under_service == 0.0
        assert e.history_boost_pct == 0.0
        assert e.delta_vs_baseline is None


def test_text_names_demand_urgency_history_and_constraint(farmers):
    result = plan_cycle(farmers, None, AllocationLedger(), "C1")
    for e in explain(result, {}, 0).values():
        text = e.text.lower()
        assert "demand" in text
        assert "urgency" in text
        assert "history" in text
        assert "extraction_limit" in text
        assert "compared with the baseline" not in text


def test_history_increase_and_cycles_are_reported(farmers):
    ledger = _history_ledger(farmers)
    scores = ledger.under_service_scores([f.farmer_id for f in farmers])
    assert scores["F01"] > 0
    result = plan_cycle(farmers, None, ledger, "C1")
    out = explain(result, scores, cycles_considered=3)

    e = out["F01"]
    assert e.under_service == pytest.approx(scores["F01"])
    assert e.history_boost_pct == pytest.approx(result.history_boost * scores["F01"] * 100)
    assert e.cycles_considered == 3
    assert e.priority == pytest.approx(e.urgency * (1 + result.history_boost * e.under_service))
    assert "last 3 cycles" in e.text
    assert f"{e.history_boost_pct:.1f}%" in e.text
    assert "No history adjustment" in out["F02"].text


def test_demand_fully_met_is_reported(farmers):
    cfg = dataclasses.replace(DEFAULT_CONFIG, available_water=1e7, extraction_limit=1e7, pump_rate_m3_per_h=1e5)
    result = plan_cycle(farmers, cfg, AllocationLedger(), "C1")
    for e in explain(result, {}, 0).values():
        assert e.binding_constraint == BINDING_DEMAND_MET
        assert e.allocated == pytest.approx(e.demand, abs=EPS)
        assert CONSTRAINT_LABELS[BINDING_DEMAND_MET] in e.text


def test_delta_vs_baseline_for_a_scenario(farmers):
    baseline = plan_cycle(farmers, None, AllocationLedger(), "C1")
    cfg = dataclasses.replace(DEFAULT_CONFIG, extraction_limit=DEFAULT_CONFIG.extraction_limit / 2)
    scenario = plan_cycle(farmers, cfg, AllocationLedger(), "C1")
    out = explain(scenario, {}, 0, baseline=baseline)

    base, after = baseline.totals(), scenario.totals()
    for fid, e in out.items():
        assert e.delta_vs_baseline == pytest.approx(after[fid] - base[fid])
        assert "Compared with the baseline" in e.text
    assert any("fell by" in e.text for e in out.values())

    same = explain(baseline, {}, 0, baseline=baseline)
    assert all("unchanged" in e.text and e.delta_vs_baseline == 0 for e in same.values())


def test_outage_explanation_uses_final_volumes(farmers):
    from fairflow.scenarios import Outage, apply_outage

    ledger = AllocationLedger()
    baseline = run_cycle(farmers, None, ledger, "C1")
    first = min(s.start for s in baseline.schedule.slots)
    after = apply_outage(baseline, Outage(first + 30, first + 2000), ledger)
    out = explain(after, {}, 1, baseline=baseline)

    for fid, e in out.items():
        assert e.allocated == pytest.approx(after.totals()[fid])
        assert e.essential_granted + e.extra_granted == pytest.approx(e.allocated, abs=EPS)
        assert e.delta_vs_baseline == pytest.approx(after.totals()[fid] - baseline.totals()[fid])
        assert "Compared with the baseline" in e.text


def test_identical_inputs_give_identical_explanations(farmers):
    ledger = _history_ledger(farmers)
    scores = ledger.under_service_scores([f.farmer_id for f in farmers])
    result = plan_cycle(farmers, None, ledger, "C1")
    assert explain(result, scores, 3) == explain(result, dict(reversed(scores.items())), 3)


def test_baseline_with_different_farmers_is_rejected(farmers):
    result = plan_cycle(farmers, None, AllocationLedger(), "C1")
    other = plan_cycle(generate_network(42, 11), None, AllocationLedger(), "C1")
    with pytest.raises(ComparisonError):
        explain(result, {}, 0, baseline=other)


def test_negative_cycles_considered_is_rejected(farmers):
    result = plan_cycle(farmers, None, AllocationLedger(), "C1")
    with pytest.raises(ValidationError) as exc:
        explain(result, {}, -1)
    assert exc.value.field == "cycles_considered"
