"""Tests for Cycle_Config validation and the default Cycle_Config (Req 3.7, 13.1, 13.2)."""

import dataclasses

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fairflow.config import (
    DEFAULT_CONFIG,
    MINUTES_PER_DAY,
    daily_windows,
    default_config,
    resolve_config,
    validate_config,
)
from fairflow.errors import ValidationError
from fairflow.models import CycleConfig, PowerWindow
from strategies import cycle_configs


def test_default_config_values():
    cfg = default_config()
    assert cfg.cycle_days == 14
    assert cfg.et0_mm_per_day == 6.0
    assert cfg.available_water == 9000.0
    assert cfg.extraction_limit == 7500.0
    assert cfg.pump_rate_m3_per_h == 90.0
    assert cfg == DEFAULT_CONFIG
    assert validate_config(cfg) is cfg


def test_default_windows_cover_84_hours_and_two_per_day():
    windows = DEFAULT_CONFIG.windows
    assert len(windows) == 28
    total_hours = sum(w.end - w.start for w in windows) / 60
    assert total_hours == pytest.approx(84.0)
    # Delivery_Capacity is above the Extraction_Limit, so the limit binds by default.
    assert total_hours * DEFAULT_CONFIG.pump_rate_m3_per_h == pytest.approx(7560.0)
    assert windows[0] == PowerWindow(360.0, 600.0)
    assert windows[1] == PowerWindow(1200.0, 1320.0)
    assert windows[2] == PowerWindow(MINUTES_PER_DAY + 360.0, MINUTES_PER_DAY + 600.0)


def test_daily_windows_are_sorted_disjoint_and_inside_cycle():
    windows = daily_windows(3)
    assert all(w.end > w.start for w in windows)
    assert all(a.end < b.start for a, b in zip(windows, windows[1:]))
    assert windows[-1].end <= 3 * MINUTES_PER_DAY


def test_daily_windows_clip_partial_last_day():
    # 1.25 days ends at 30:00; the second day's 06:00 window starts at 30:00 and is dropped.
    windows = daily_windows(1.25)
    assert windows == (PowerWindow(360.0, 600.0), PowerWindow(1200.0, 1320.0))
    # 1.3 days ends at 31:12; the second day's 06:00 window is clipped.
    clipped = daily_windows(1.3)
    assert clipped[-1] == PowerWindow(MINUTES_PER_DAY + 360.0, 1.3 * MINUTES_PER_DAY)


def test_daily_windows_rejects_bad_daily_pair():
    with pytest.raises(ValidationError) as exc:
        daily_windows(14, daily=((600.0, 360.0),))
    assert exc.value.field == "windows"


def test_resolve_config_uses_default_when_missing():
    assert resolve_config(None) == DEFAULT_CONFIG
    custom = dataclasses.replace(DEFAULT_CONFIG, available_water=100.0)
    assert resolve_config(custom) is custom


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("available_water", -1.0),
        ("extraction_limit", -0.5),
        ("pump_rate_m3_per_h", -10.0),
        ("cycle_days", 0.0),
        ("cycle_days", -3.0),
        ("et0_mm_per_day", -0.1),
        ("available_water", float("nan")),
    ],
)
def test_invalid_field_is_named(field, value):
    cfg = dataclasses.replace(DEFAULT_CONFIG, **{field: value})
    with pytest.raises(ValidationError) as exc:
        validate_config(cfg)
    assert exc.value.field == field
    with pytest.raises(ValidationError):
        resolve_config(cfg)


def test_zero_values_are_valid():
    cfg = CycleConfig(1.0, 0.0, 0.0, 0.0, 0.0, ())
    assert validate_config(cfg) is cfg


@given(cycle_configs())
def test_valid_generated_configs_pass(cfg):
    assert validate_config(cfg) is cfg


@given(
    st.sampled_from(["available_water", "extraction_limit", "pump_rate_m3_per_h", "et0_mm_per_day"]),
    st.floats(max_value=-1e-9, min_value=-1e9, allow_nan=False),
)
def test_negative_values_rejected_with_field_name(field, value):
    cfg = dataclasses.replace(DEFAULT_CONFIG, **{field: value})
    with pytest.raises(ValidationError) as exc:
        validate_config(cfg)
    assert exc.value.field == field
