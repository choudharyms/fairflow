# Feature: fairflow-irrigation-fairness, Property 33: Rejected writes leave the Data_Store unchanged
"""Property 33: for any stored state and any invalid Farmer fields, invalid
settings, or edit of a missing Farmer, the write raises a ``ValidationError``
naming the field, and a dump of every table equals the dump taken before the
call.

**Validates: Requirements 11.11, 13.6, 14.3, 15.4**
"""

from __future__ import annotations

import dataclasses
import math
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path
from typing import Any, Callable

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fairflow.catalog import CATALOGUE, STAGES
from fairflow.errors import ValidationError
from fairflow.models import Farmer
from fairflow.web.store import MAX_DAILY_WINDOWS, Store, farmer_id_for
from fairflow.web.types import DailySettings, FarmerFields

MINUTES_PER_DAY = 1440
DEMO_COUNT = 10
NAN = float("nan")
INF = float("inf")

# --------------------------------------------------------------------------- valid values

valid_farmer_fields = st.builds(
    FarmerFields,
    name=st.text(alphabet="abcdefghijklmnopqrstuvwxyz ", min_size=1, max_size=12).filter(str.strip),
    area_ha=st.floats(0.01, 100.0),
    crop=st.sampled_from(sorted(CATALOGUE)),
    stage=st.sampled_from(STAGES),
    soil_moisture=st.floats(0.0, 1.0),
    position=st.floats(0.0, 1.0),
    conveyance_efficiency=st.floats(0.01, 1.0),
)


@st.composite
def valid_daily_windows(draw: st.DrawFn) -> tuple[tuple[int, int], ...]:
    """Up to four sorted, non-overlapping whole-minute windows."""
    count = draw(st.integers(0, MAX_DAILY_WINDOWS))
    points = sorted(draw(st.sets(st.integers(0, MINUTES_PER_DAY), min_size=2 * count, max_size=2 * count)))
    return tuple((points[i], points[i + 1]) for i in range(0, len(points), 2))


valid_settings = st.builds(
    DailySettings,
    cycle_days=st.floats(0.5, 30.0),
    et0_mm_per_day=st.floats(0.0, 15.0),
    available_water=st.floats(0.0, 1e5),
    extraction_limit=st.floats(0.0, 1e5),
    pump_rate_m3_per_h=st.floats(0.0, 500.0),
    daily_windows=valid_daily_windows(),
)

# --------------------------------------------------------------------------- invalid values

bad_area = st.floats(max_value=0.0) | st.sampled_from([NAN, INF])
bad_unit_interval = (
    st.floats(max_value=-1e-9) | st.floats(min_value=1.0 + 1e-9) | st.just(NAN)
)
bad_efficiency = st.floats(max_value=0.0) | st.floats(min_value=1.0 + 1e-9) | st.just(NAN)
bad_crop = st.text(max_size=10).filter(lambda s: s not in CATALOGUE)
bad_stage = st.text(max_size=12).filter(lambda s: s not in STAGES)
blank_name = st.text(alphabet=" \t\n\r", max_size=5)

BAD_FARMER_VALUES: dict[str, st.SearchStrategy[Any]] = {
    "name": blank_name,
    "area_ha": bad_area,
    "crop": bad_crop,
    "stage": bad_stage,
    "soil_moisture": bad_unit_interval,
    "position": bad_unit_interval,
    "conveyance_efficiency": bad_efficiency,
}


@st.composite
def invalid_farmer_fields(draw: st.DrawFn) -> tuple[FarmerFields, str]:
    """Valid FarmerFields with exactly one field replaced by an invalid value."""
    base = draw(valid_farmer_fields)
    field = draw(st.sampled_from(sorted(BAD_FARMER_VALUES)))
    value = draw(BAD_FARMER_VALUES[field])
    return dataclasses.replace(base, **{field: value}), field


bad_nonnegative = st.floats(max_value=-1e-9) | st.sampled_from([NAN, INF, -INF])
bad_positive = st.floats(max_value=0.0) | st.sampled_from([NAN, INF, -INF])


@st.composite
def overlapping_windows(draw: st.DrawFn) -> tuple[tuple[int, int], ...]:
    a = draw(st.integers(0, MINUTES_PER_DAY - 1))
    b = draw(st.integers(a + 1, MINUTES_PER_DAY))
    c = draw(st.integers(a, b - 1))
    d = draw(st.integers(c + 1, MINUTES_PER_DAY))
    return tuple(draw(st.permutations([(a, b), (c, d)])))


@st.composite
def reversed_or_out_of_day_window(draw: st.DrawFn) -> tuple[tuple[int, int], ...]:
    kind = draw(st.sampled_from(["reversed", "negative_start", "past_midnight"]))
    if kind == "reversed":
        end = draw(st.integers(0, MINUTES_PER_DAY))
        start = draw(st.integers(end, MINUTES_PER_DAY))  # start >= end
    elif kind == "negative_start":
        start = draw(st.integers(-MINUTES_PER_DAY, -1))
        end = draw(st.integers(0, MINUTES_PER_DAY))
    else:
        start = draw(st.integers(0, MINUTES_PER_DAY - 1))
        end = draw(st.integers(MINUTES_PER_DAY + 1, 2 * MINUTES_PER_DAY))
    return ((start, end),)


@st.composite
def too_many_windows(draw: st.DrawFn) -> tuple[tuple[int, int], ...]:
    count = draw(st.integers(MAX_DAILY_WINDOWS + 1, MAX_DAILY_WINDOWS + 3))
    points = sorted(draw(st.sets(st.integers(0, MINUTES_PER_DAY), min_size=2 * count, max_size=2 * count)))
    return tuple((points[i], points[i + 1]) for i in range(0, len(points), 2))


@st.composite
def nan_window(draw: st.DrawFn) -> tuple[tuple[Any, Any], ...]:
    if draw(st.booleans()):
        return ((NAN, 600),)
    return ((360, NAN),)


BAD_SETTINGS_VALUES: dict[str, st.SearchStrategy[Any]] = {
    "cycle_days": bad_positive,
    "et0_mm_per_day": bad_nonnegative,
    "available_water": bad_nonnegative,
    "extraction_limit": bad_nonnegative,
    "pump_rate_m3_per_h": bad_nonnegative,
    "daily_windows": st.one_of(
        overlapping_windows(), reversed_or_out_of_day_window(), too_many_windows(), nan_window()
    ),
}


@st.composite
def invalid_settings(draw: st.DrawFn) -> tuple[DailySettings, str]:
    """Valid DailySettings with exactly one value replaced by an invalid one."""
    base = draw(valid_settings)
    field = draw(st.sampled_from(sorted(BAD_SETTINGS_VALUES)))
    value = draw(BAD_SETTINGS_VALUES[field])
    return dataclasses.replace(base, **{field: value}), field


# --------------------------------------------------------------------------- scenarios

Operation = tuple[str, Callable[[Store], object], str]


@st.composite
def scenarios(draw: st.DrawFn) -> tuple[list[FarmerFields], DailySettings | None, Operation]:
    """A stored state (0-3 farmers, optional saved settings) and one invalid write."""
    farmers = draw(st.lists(valid_farmer_fields, max_size=3))
    saved = draw(st.none() | valid_settings)
    stored_ids = [farmer_id_for(n) for n in range(1, len(farmers) + 1)]
    missing_id = draw(
        st.integers(len(farmers) + 1, 999).map(farmer_id_for)
        | st.sampled_from(["F00", "", "X1", "f01"])
    )

    kinds = ["add_invalid", "update_invalid", "update_missing", "delete_missing", "settings_invalid"]
    if farmers:
        kinds.append("demo_when_stored")
    kind = draw(st.sampled_from(kinds))

    if kind == "add_invalid":
        fields, field = draw(invalid_farmer_fields())
        op: Operation = (kind, lambda s: s.add_farmer(fields), field)
    elif kind == "update_invalid":
        fields, field = draw(invalid_farmer_fields())
        target = draw(st.sampled_from(stored_ids)) if stored_ids else "F01"
        farmer = Farmer(farmer_id=target, **dataclasses.asdict(fields))
        op = (kind, lambda s: s.update_farmer(farmer), field)
    elif kind == "update_missing":
        fields = draw(valid_farmer_fields)
        farmer = Farmer(farmer_id=missing_id, **dataclasses.asdict(fields))
        op = (kind, lambda s: s.update_farmer(farmer), "farmer_id")
    elif kind == "delete_missing":
        op = (kind, lambda s: s.delete_farmer(missing_id), "farmer_id")
    elif kind == "settings_invalid":
        daily, field = draw(invalid_settings())
        op = (kind, lambda s: s.save_config(daily), field)
    else:  # demo_when_stored
        seed = draw(st.integers(0, 2**31 - 1))
        op = (kind, lambda s: s.load_demo_network(seed=seed, count=DEMO_COUNT), "farmers")
    return farmers, saved, op


# --------------------------------------------------------------------------- dump


def _norm(value: object) -> object:
    # NaN != NaN; map it to a marker so equal dumps compare equal.
    if isinstance(value, float) and math.isnan(value):
        return ("nan",)
    return value


def dump(path: Path) -> list[tuple[str, list[tuple[object, ...]]]]:
    """Every row of every table, plus the schema itself, read with raw sqlite3."""
    with closing(sqlite3.connect(path)) as conn:
        schema = conn.execute(
            "SELECT type, name, tbl_name, sql FROM sqlite_master ORDER BY type, name"
        ).fetchall()
        tables = [
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY name")
        ]
        result: list[tuple[str, list[tuple[object, ...]]]] = [("sqlite_master", schema)]
        for name in tables:
            quoted = '"' + name.replace('"', '""') + '"'
            rows = conn.execute(f"SELECT * FROM {quoted} ORDER BY rowid").fetchall()
            result.append((name, [tuple(_norm(v) for v in row) for row in rows]))
    return result


# --------------------------------------------------------------------------- property


@given(scenario=scenarios())
def test_rejected_writes_leave_store_unchanged(
    scenario: tuple[list[FarmerFields], DailySettings | None, Operation],
) -> None:
    farmers, saved, (kind, write, expected_field) = scenario
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "store.db"
        store = Store(path)
        for fields in farmers:
            store.add_farmer(fields)
        if saved is not None:
            store.save_config(saved)

        before = dump(path)
        with pytest.raises(ValidationError) as info:
            write(store)
        after = dump(path)

        assert info.value.field == expected_field, (kind, info.value)
        assert after == before, kind
