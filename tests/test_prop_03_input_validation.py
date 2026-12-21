# Feature: fairflow-irrigation-fairness, Property 3: Invalid inputs are rejected without side effects
"""Property 3: Invalid inputs are rejected without side effects.

For any invalid input of a validated type (network count below 10, Farmer with
a bad field, unknown crop or stage, duplicate identifier, non-positive cycle
length, negative ET0, negative allocation volume, malformed or overlapping
Power_Window, shortage percentage outside 0 to 100, negative Cycle_Config
value), the operation raises a ``ValidationError`` that names the offending
field, and the state passed in is unchanged.

**Validates: Requirements 1.2, 2.2, 2.3, 2.4, 2.5, 3.7, 4.12, 6.10, 8.7, 13.2**
"""

from __future__ import annotations

import copy
import dataclasses
import math

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fairflow.allocator import CapacityInputs, allocate
from fairflow.catalog import CATALOGUE, STAGES
from fairflow.config import validate_config
from fairflow.demand import compute_demands
from fairflow.errors import ValidationError
from fairflow.ledger import AllocationLedger
from fairflow.models import PowerWindow
from fairflow.network import generate_network
from fairflow.registry import FarmRegistry
from fairflow.scenarios import Shortage, apply_shortage, run_cycle
from fairflow.scheduler import schedule, validate_windows
from strategies import (
    allocation_inputs,
    capacity_inputs,
    cycle_configs,
    farmer_lists,
    farmers,
    power_windows,
)

# Strictly negative finite values. A bound below zero keeps -0.0 out, which is not negative.
negatives = st.floats(max_value=-1e-9, min_value=-1e9, allow_nan=False, allow_infinity=False)
non_positives = st.floats(max_value=0.0, min_value=-1e9, allow_nan=False, allow_infinity=False)
above_one = st.floats(min_value=1.0 + 1e-9, max_value=1e9, allow_nan=False, allow_infinity=False)
outside_unit = st.one_of(negatives, above_one)
known_names = set(CATALOGUE) | set(STAGES)
unknown_names = st.text(min_size=0, max_size=12).filter(lambda s: s not in known_names)


def _raises_field(field: str, fn, *args, **kwargs) -> None:
    with pytest.raises(ValidationError) as info:
        fn(*args, **kwargs)
    assert info.value.field == field, f"expected field {field!r}, got {info.value.field!r}"


# --------------------------------------------------------------------------- network count


@given(seed=st.integers(), count=st.one_of(st.sampled_from([0, -1, 9]), st.integers(max_value=9)))
def test_network_count_below_ten_is_rejected(seed, count):
    _raises_field("count", generate_network, seed, count)


# --------------------------------------------------------------------------- Farmers


BAD_FARMER_FIELDS: dict[str, st.SearchStrategy] = {
    "area_ha": st.one_of(non_positives, st.just(math.nan)),
    "position": outside_unit,
    "soil_moisture": outside_unit,
    "conveyance_efficiency": st.one_of(non_positives, above_one),
    "crop": unknown_names,
    "stage": unknown_names,
}


@st.composite
def bad_farmers(draw):
    """A Farmer with exactly one invalid field, returned with that field's name."""
    field = draw(st.sampled_from(sorted(BAD_FARMER_FIELDS)))
    base = draw(farmers(farmer_id_value="F50"))
    return field, dataclasses.replace(base, **{field: draw(BAD_FARMER_FIELDS[field])})


def _registry_with(existing):
    registry = FarmRegistry()
    for farmer in existing:
        registry.add(farmer)
    return registry


@given(existing=farmer_lists(min_size=0, max_size=3), case=bad_farmers())
def test_farmer_with_bad_field_is_rejected(existing, case):
    field, bad = case
    registry = _registry_with(existing)
    before = registry.all()

    _raises_field(field, registry.add, bad)

    assert registry.all() == before


@given(existing=farmer_lists(min_size=1, max_size=3), data=st.data())
def test_duplicate_farmer_identifier_is_rejected(existing, data):
    registry = _registry_with(existing)
    before = registry.all()
    target = data.draw(st.sampled_from(existing))
    duplicate = data.draw(farmers(farmer_id_value=target.farmer_id))

    _raises_field("farmer_id", registry.add, duplicate)

    assert registry.all() == before
    assert registry.get(target.farmer_id) == target


# --------------------------------------------------------------------------- Cycle_Config


BAD_CONFIG_FIELDS: dict[str, st.SearchStrategy] = {
    "cycle_days": non_positives,
    "et0_mm_per_day": negatives,
    "available_water": negatives,
    "extraction_limit": negatives,
    "pump_rate_m3_per_h": negatives,
}


@given(
    cfg=cycle_configs(max_windows=3),
    field=st.sampled_from(sorted(BAD_CONFIG_FIELDS)),
    data=st.data(),
    farmer_list=farmer_lists(min_size=0, max_size=4),
)
def test_invalid_cycle_config_is_rejected(cfg, field, data, farmer_list):
    bad = dataclasses.replace(cfg, **{field: data.draw(BAD_CONFIG_FIELDS[field])})
    snapshot = copy.deepcopy(bad)
    farmers_before = list(farmer_list)

    _raises_field(field, validate_config, bad)
    _raises_field(field, compute_demands, farmer_list, bad)

    assert bad == snapshot
    assert farmer_list == farmers_before


# --------------------------------------------------------------------------- allocation


BAD_INPUT_FIELDS: dict[str, st.SearchStrategy] = {
    "demand": negatives,
    "essential": negatives,
    "urgency": non_positives,
    "under_service": outside_unit,
}


@given(inputs=allocation_inputs(min_size=1, max_size=6), cap=capacity_inputs(), data=st.data())
def test_invalid_allocation_input_is_rejected(inputs, cap, data):
    field = data.draw(st.sampled_from(sorted(BAD_INPUT_FIELDS)), label="field")
    index = data.draw(st.integers(0, len(inputs) - 1), label="index")
    bad_inputs = list(inputs)
    bad_inputs[index] = dataclasses.replace(
        inputs[index], **{field: data.draw(BAD_INPUT_FIELDS[field], label="value")}
    )
    snapshot = list(bad_inputs)

    _raises_field(field, allocate, bad_inputs, cap)

    assert bad_inputs == snapshot


@given(inputs=allocation_inputs(min_size=0, max_size=6), cap=capacity_inputs(with_delivery=True), data=st.data())
def test_negative_capacity_limit_is_rejected(inputs, cap, data):
    field = data.draw(
        st.sampled_from(["available_water", "extraction_limit", "delivery_capacity"]), label="field"
    )
    bad_cap = dataclasses.replace(cap, **{field: data.draw(negatives, label="value")})
    snapshot = list(inputs)

    _raises_field(field, allocate, inputs, bad_cap)

    assert inputs == snapshot


# --------------------------------------------------------------------------- Power_Windows


@st.composite
def bad_window_lists(draw):
    """Valid windows plus one malformed window or one window overlapping another."""
    windows = draw(power_windows(min_size=0, max_size=4))
    if windows and draw(st.booleans()):
        # Overlap: a window that starts strictly inside an existing one.
        target = draw(st.sampled_from(windows))
        start = draw(st.floats(min_value=target.start, max_value=target.end, exclude_max=True))
        end = draw(st.floats(min_value=start, max_value=start + 1000.0, exclude_min=True))
        extra = PowerWindow(start, end)
    else:
        # Malformed: end at or before start.
        start = draw(st.floats(min_value=0.0, max_value=1e5))
        end = draw(st.floats(min_value=start - 1000.0, max_value=start))
        extra = PowerWindow(start, end)
    position = draw(st.integers(0, len(windows)))
    return windows[:position] + [extra] + windows[position:]


@given(
    windows=bad_window_lists(),
    allocs=st.dictionaries(
        st.sampled_from(["F00", "F01", "F02"]), st.floats(min_value=0.0, max_value=1e4)
    ),
    pump_rate=st.floats(min_value=0.0, max_value=500.0),
)
def test_malformed_or_overlapping_windows_are_rejected(windows, allocs, pump_rate):
    windows_before = list(windows)
    allocs_before = dict(allocs)
    priorities = {fid: 1.0 for fid in allocs}

    _raises_field("windows", validate_windows, windows)
    _raises_field("windows", schedule, allocs, priorities, pump_rate, windows)

    assert windows == windows_before
    assert allocs == allocs_before


# --------------------------------------------------------------------------- shortage


bad_percentages = st.one_of(
    st.floats(max_value=-1e-9, allow_nan=False, allow_infinity=False),
    st.floats(min_value=100.0, exclude_min=True, allow_nan=False, allow_infinity=False),
)
valid_percentages = st.floats(min_value=0.0, max_value=100.0)


@given(
    farmer_list=farmer_lists(min_size=1, max_size=4),
    cfg=cycle_configs(max_windows=3),
    prepopulate=st.booleans(),
    bad_side=st.sampled_from(["available", "extraction"]),
    bad_pct=bad_percentages,
    good_pct=valid_percentages,
)
def test_shortage_percentage_outside_range_is_rejected(
    farmer_list, cfg, prepopulate, bad_side, bad_pct, good_pct
):
    ledger = AllocationLedger()
    if prepopulate:
        run_cycle(farmer_list, cfg, ledger, "C0")
    records_before = ledger.records()
    cfg_before = copy.deepcopy(cfg)
    if bad_side == "available":
        shortage = Shortage(available_reduction_pct=bad_pct, extraction_reduction_pct=good_pct)
    else:
        shortage = Shortage(available_reduction_pct=good_pct, extraction_reduction_pct=bad_pct)

    _raises_field("percentage", apply_shortage, farmer_list, cfg, shortage, ledger, "C1")

    assert ledger.records() == records_before
    assert cfg == cfg_before
