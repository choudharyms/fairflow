"""Tests for the core data models, error types, and shared strategies."""

import dataclasses

import pytest
from hypothesis import given, settings

from fairflow.errors import ComparisonError, FairFlowError, LedgerFormatError, ValidationError
from fairflow.models import EPS, CycleConfig, Demand, Farmer, PowerWindow
from strategies import cycle_configs, power_windows


def test_eps_value():
    assert EPS == 1e-6


def test_validation_error_names_field():
    err = ValidationError("area_ha", "must be greater than 0")
    assert err.field == "area_ha"
    assert err.message == "must be greater than 0"
    assert "area_ha" in str(err)
    assert isinstance(err, FairFlowError)


@pytest.mark.parametrize("cls", [LedgerFormatError, ComparisonError])
def test_errors_derive_from_base(cls):
    assert issubclass(cls, FairFlowError)


def test_models_are_frozen():
    farmer = Farmer("F01", "Asha", 1.0, "wheat", "initial", 0.3, 0.5, 0.9)
    window = PowerWindow(360.0, 600.0)
    cfg = CycleConfig(14.0, 5.0, 9000.0, 7500.0, 90.0, (window,))
    demand = Demand(100.0, 50.0, 1.0)
    for obj, field in [(farmer, "area_ha"), (window, "start"), (cfg, "cycle_days"), (demand, "demand")]:
        with pytest.raises(dataclasses.FrozenInstanceError):
            setattr(obj, field, 0)


def test_hypothesis_profile_is_loaded():
    current = settings()
    assert current.max_examples >= 100
    assert current.deadline is None
    assert current.print_blob is True


@given(power_windows())
def test_power_window_strategy_yields_sorted_disjoint_windows(windows):
    for w in windows:
        assert w.end > w.start
    for a, b in zip(windows, windows[1:]):
        assert a.end < b.start


@given(cycle_configs())
def test_cycle_config_strategy_is_valid(cfg):
    assert cfg.cycle_days > 0
    assert cfg.et0_mm_per_day >= 0
    assert min(cfg.available_water, cfg.extraction_limit, cfg.pump_rate_m3_per_h) >= 0
    horizon = cfg.cycle_days * 24 * 60
    assert all(0 <= w.start < w.end <= horizon for w in cfg.windows)
