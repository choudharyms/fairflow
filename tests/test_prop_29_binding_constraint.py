# Feature: fairflow-irrigation-fairness, Property 29: The binding constraint is correctly identified
"""Property 29: for any capacity inputs and demands, the reported binding
constraint is ``demand_fully_met`` when total demand is at most Capacity, and
otherwise names a limit whose value equals Capacity (``available_water``,
``extraction_limit``, or ``delivery_capacity``, the last only when a
Delivery_Capacity is configured). The Explainer reports the same binding
constraint for every Farmer and names it in the explanation text.
**Validates: Requirements 10.2**
"""

from __future__ import annotations

import dataclasses
import math

from hypothesis import event, given
from hypothesis import strategies as st

from fairflow.allocator import (
    BINDING_AVAILABLE,
    BINDING_DELIVERY,
    BINDING_DEMAND_MET,
    BINDING_EXTRACTION,
    CapacityInputs,
    allocate,
)
from fairflow.explain import CONSTRAINT_LABELS, explain
from fairflow.ledger import AllocationLedger
from fairflow.scenarios import run_cycle
from fairflow.scheduler import delivery_capacity
from strategies import allocation_inputs, cycle_configs, farmer_lists, volumes

LIMIT_KEYS = (BINDING_AVAILABLE, BINDING_EXTRACTION, BINDING_DELIVERY)


def _limit_values(cap: CapacityInputs) -> dict[str, float]:
    values = {
        BINDING_AVAILABLE: float(cap.available_water),
        BINDING_EXTRACTION: float(cap.extraction_limit),
    }
    if cap.delivery_capacity is not None:
        values[BINDING_DELIVERY] = float(cap.delivery_capacity)
    return values


def _check_binding(binding: str, limits: dict[str, float], total_demand: float) -> None:
    """The oracle for Property 29, given the limit values and total demand."""
    capacity = min(limits.values())
    if total_demand <= capacity:
        assert binding == BINDING_DEMAND_MET, (
            f"total demand {total_demand} <= Capacity {capacity} but binding is {binding!r}"
        )
        return
    assert binding in LIMIT_KEYS, f"unknown binding constraint {binding!r}"
    assert binding in limits, (
        f"binding {binding!r} names a limit that is not configured: {limits}"
    )
    assert limits[binding] == capacity, (
        f"binding {binding!r} has value {limits[binding]}, but Capacity is {capacity}; limits {limits}"
    )


@st.composite
def tied_capacity_inputs(draw, total_demand: float):
    """CapacityInputs where two or more limits often share one value.

    The shared value is either an arbitrary volume or exactly the total demand,
    so ties also land on the demand-met boundary.
    """
    use_delivery = draw(st.booleans())
    keys = [BINDING_AVAILABLE, BINDING_EXTRACTION] + ([BINDING_DELIVERY] if use_delivery else [])
    shared = draw(st.one_of(volumes, st.just(float(total_demand))))
    tied = draw(st.sets(st.sampled_from(keys)))
    values = {k: shared if k in tied else draw(volumes) for k in keys}
    if len(tied) >= 2:
        event(f"tie: {'+'.join(sorted(tied))}")
    return CapacityInputs(
        available_water=values[BINDING_AVAILABLE],
        extraction_limit=values[BINDING_EXTRACTION],
        delivery_capacity=values.get(BINDING_DELIVERY),
    )


@given(inputs=allocation_inputs(min_size=0, max_size=15), data=st.data())
def test_allocator_reports_correct_binding_constraint(inputs, data):
    total_demand = math.fsum(i.demand for i in inputs)
    cap = data.draw(tied_capacity_inputs(total_demand), label="capacity inputs")
    result = allocate(inputs, cap)

    limits = _limit_values(cap)
    assert result.capacity == min(limits.values())
    event(f"binding: {result.binding_constraint}")
    _check_binding(result.binding_constraint, limits, total_demand)


@st.composite
def tied_cycle_configs(draw):
    """A Cycle_Config where Available_Water, Extraction_Limit, and the pump's
    Delivery_Capacity are often tied."""
    cfg = draw(cycle_configs(min_windows=0, max_windows=4))
    dc = delivery_capacity(cfg.pump_rate_m3_per_h, cfg.windows)
    mode = draw(st.sampled_from(["none", "aw=el", "aw=dc", "el=dc", "all"]))
    event(f"tie mode: {mode}")
    if mode == "aw=el":
        return dataclasses.replace(cfg, extraction_limit=cfg.available_water)
    if mode == "aw=dc":
        return dataclasses.replace(cfg, available_water=dc)
    if mode == "el=dc":
        return dataclasses.replace(cfg, extraction_limit=dc)
    if mode == "all":
        return dataclasses.replace(cfg, available_water=dc, extraction_limit=dc)
    return cfg


@given(farmers=farmer_lists(min_size=1, max_size=8), cfg=tied_cycle_configs())
def test_explainer_reports_binding_constraint_for_every_farmer(farmers, cfg):
    result = run_cycle(farmers, cfg, AllocationLedger(), "C1")
    binding = result.allocation.binding_constraint
    event(f"binding: {binding}")

    limits = {
        BINDING_AVAILABLE: float(cfg.available_water),
        BINDING_EXTRACTION: float(cfg.extraction_limit),
        BINDING_DELIVERY: delivery_capacity(cfg.pump_rate_m3_per_h, cfg.windows),
    }
    total_demand = math.fsum(d.demand for d in result.demands.values())
    assert result.allocation.capacity == min(limits.values())
    _check_binding(binding, limits, total_demand)

    explanations = explain(result, {}, 0)
    assert set(explanations) == {f.farmer_id for f in farmers}
    label = CONSTRAINT_LABELS[binding]
    for fid, e in explanations.items():
        assert e.binding_constraint == binding, (
            f"{fid}: explanation names {e.binding_constraint!r}, allocation says {binding!r}"
        )
        assert label in e.text, f"{fid}: label {label!r} missing from {e.text!r}"
