"""Example tests for fairflow.web.forms."""

from __future__ import annotations

import pytest

from fairflow.scenarios import Outage, Shortage
from fairflow.web.forms import (
    NOT_A_NUMBER,
    NOT_FINITE,
    REQUIRED,
    WINDOWS_KEY,
    farmer_form_values,
    parse_farmer_form,
    parse_outage_query,
    parse_settings_form,
    parse_shortage_query,
    settings_form_values,
)
from fairflow.web.store import DEFAULT_DAILY_SETTINGS
from fairflow.web.types import DailySettings, FarmerFields

FARMER_FORM = {
    "name": "  Asha  ",
    "area_ha": "1.5",
    "crop": "wheat",
    "stage": "mid_season",
    "soil_moisture": "0.3",
    "position": "0.8",
    "conveyance_efficiency": "0.75",
}

SETTINGS_FORM = {
    "cycle_days": "14",
    "et0_mm_per_day": "6",
    "available_water": "9000",
    "extraction_limit": "7500",
    "pump_rate_m3_per_h": "90",
    "window1_start": "06:00",
    "window1_end": "10:00",
    "window2_start": "20:00",
    "window2_end": "22:00",
}


# --------------------------------------------------------------------------- farmer


def test_valid_farmer_form() -> None:
    result = parse_farmer_form(FARMER_FORM)
    assert result.ok
    assert result.errors == {}
    assert result.value == FarmerFields("Asha", 1.5, "wheat", "mid_season", 0.3, 0.8, 0.75)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("area_ha", "0"),
        ("area_ha", "-2"),
        ("soil_moisture", "1.5"),
        ("soil_moisture", "-0.1"),
        ("position", "1.01"),
        ("position", "-1"),
        ("conveyance_efficiency", "0"),
        ("conveyance_efficiency", "1.2"),
        ("crop", "rice"),
        ("stage", "harvest"),
    ],
)
def test_invalid_farmer_field_is_reported_on_that_field(field: str, value: str) -> None:
    result = parse_farmer_form({**FARMER_FORM, field: value})
    assert not result.ok
    assert result.value is None
    assert list(result.errors) == [field]
    assert result.errors[field].endswith(".")
    assert result.raw[field] == value


def test_blank_and_long_name() -> None:
    assert parse_farmer_form({**FARMER_FORM, "name": "   "}).errors == {"name": REQUIRED}
    long = parse_farmer_form({**FARMER_FORM, "name": "x" * 101})
    assert "name" in long.errors
    assert parse_farmer_form({**FARMER_FORM, "name": "x" * 100}).ok


def test_all_parse_errors_reported_at_once_and_raw_kept() -> None:
    form = {**FARMER_FORM, "area_ha": "big", "position": "", "soil_moisture": "nan", "crop": ""}
    result = parse_farmer_form(form)
    assert result.value is None
    assert result.errors == {
        "area_ha": NOT_A_NUMBER,
        "position": REQUIRED,
        "soil_moisture": NOT_FINITE,
        "crop": REQUIRED,
    }
    assert result.raw["area_ha"] == "big"
    assert result.raw["name"] == "Asha"
    assert result.raw["stage"] == "mid_season"


def test_missing_fields_are_required() -> None:
    result = parse_farmer_form({})
    assert set(result.errors) == set(FARMER_FORM)
    assert all(message == REQUIRED for message in result.errors.values())


def test_farmer_form_values_round_trip() -> None:
    fields = parse_farmer_form(FARMER_FORM).value
    assert fields is not None
    assert parse_farmer_form(farmer_form_values(fields)).value == fields


# --------------------------------------------------------------------------- settings


def test_valid_settings_form() -> None:
    result = parse_settings_form(SETTINGS_FORM)
    assert result.ok
    assert result.value == DailySettings(14.0, 6.0, 9000.0, 7500.0, 90.0, ((360, 600), (1200, 1320)))


def test_settings_windows_sorted_and_24_00_allowed_as_end() -> None:
    form = {**SETTINGS_FORM, "window1_start": "22:30", "window1_end": "24:00", "window3_start": "6:15",
            "window3_end": "07:00"}
    result = parse_settings_form(form)
    assert result.ok
    assert result.value is not None
    assert result.value.daily_windows == ((375, 420), (1200, 1320), (1350, 1440))


def test_settings_with_no_windows_is_valid() -> None:
    form = {k: v for k, v in SETTINGS_FORM.items() if not k.startswith("window")}
    result = parse_settings_form(form)
    assert result.ok
    assert result.value is not None and result.value.daily_windows == ()


@pytest.mark.parametrize("text", ["6", "06-00", "25:00", "12:60", "ab:cd", "24:01"])
def test_bad_time_is_reported_on_its_field(text: str) -> None:
    result = parse_settings_form({**SETTINGS_FORM, "window2_end": text})
    assert list(result.errors) == ["window2_end"]
    assert result.raw["window2_end"] == text


def test_24_00_not_allowed_as_start() -> None:
    result = parse_settings_form({**SETTINGS_FORM, "window2_start": "24:00"})
    assert list(result.errors) == ["window2_start"]


def test_half_empty_window_pair() -> None:
    result = parse_settings_form({**SETTINGS_FORM, "window3_start": "12:00"})
    assert result.errors == {"window3_end": REQUIRED}
    result = parse_settings_form({**SETTINGS_FORM, "window2_start": ""})
    assert result.errors == {"window2_start": REQUIRED}


def test_window_end_not_after_start() -> None:
    result = parse_settings_form({**SETTINGS_FORM, "window1_end": "06:00"})
    assert list(result.errors) == ["window1_end"]


def test_overlapping_windows_reported_under_windows_key() -> None:
    result = parse_settings_form({**SETTINGS_FORM, "window2_start": "09:00", "window2_end": "11:00"})
    assert result.value is None
    assert list(result.errors) == [WINDOWS_KEY]


def test_form_offers_at_most_four_windows() -> None:
    form = {**SETTINGS_FORM, "window3_start": "12:00", "window3_end": "13:00", "window4_start": "14:00",
            "window4_end": "15:00", "window5_start": "16:00", "window5_end": "17:00"}
    result = parse_settings_form(form)
    assert result.ok
    assert result.value is not None and len(result.value.daily_windows) == 4
    assert "window5_start" not in result.raw


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("cycle_days", "0"),
        ("et0_mm_per_day", "-1"),
        ("available_water", "-5"),
        ("extraction_limit", "-0.5"),
        ("pump_rate_m3_per_h", "-90"),
    ],
)
def test_invalid_settings_value_reported_on_that_field(field: str, value: str) -> None:
    result = parse_settings_form({**SETTINGS_FORM, field: value})
    assert list(result.errors) == [field]
    assert result.raw[field] == value


def test_settings_parse_errors_reported_together() -> None:
    result = parse_settings_form({**SETTINGS_FORM, "cycle_days": "", "pump_rate_m3_per_h": "fast",
                                  "window1_start": "6am"})
    assert set(result.errors) == {"cycle_days", "pump_rate_m3_per_h", "window1_start"}


def test_settings_form_values_round_trip() -> None:
    values = settings_form_values(DEFAULT_DAILY_SETTINGS)
    assert values["window1_start"] == "06:00" and values["window4_end"] == ""
    assert parse_settings_form(values).value == DEFAULT_DAILY_SETTINGS


# --------------------------------------------------------------------------- outage


def test_outage_not_submitted() -> None:
    result = parse_outage_query({"farmer": "F01"})
    assert result.value is None and result.errors == {} and not result.submitted


def test_outage_hours_to_minutes() -> None:
    result = parse_outage_query({"start": "7", "end": "8.5"})
    assert result.ok
    assert result.value == [Outage(420.0, 510.0)]


def test_second_outage_optional_and_parsed() -> None:
    assert parse_outage_query({"start": "1", "end": "2", "start2": "", "end2": ""}).value == [Outage(60.0, 120.0)]
    result = parse_outage_query({"start": "30", "end": "32", "start2": "1", "end2": "2"})
    assert result.value == [Outage(1800.0, 1920.0), Outage(60.0, 120.0)]


def test_second_outage_half_filled() -> None:
    result = parse_outage_query({"start": "1", "end": "2", "start2": "5"})
    assert result.errors == {"end2": REQUIRED}


@pytest.mark.parametrize(("start", "end"), [("8", "8"), ("8", "7")])
def test_outage_end_not_after_start(start: str, end: str) -> None:
    result = parse_outage_query({"start": start, "end": end})
    assert result.value is None
    assert list(result.errors) == ["end"]
    assert result.raw == {"start": start, "end": end, "start2": "", "end2": ""}


def test_outage_negative_start_and_bad_numbers() -> None:
    assert list(parse_outage_query({"start": "-1", "end": "2"}).errors) == ["start"]
    result = parse_outage_query({"start": "", "end": "x"})
    assert result.submitted
    assert result.errors == {"start": REQUIRED, "end": NOT_A_NUMBER}


# --------------------------------------------------------------------------- shortage


def test_shortage_not_submitted() -> None:
    result = parse_shortage_query({})
    assert result.value is None and result.errors == {} and not result.submitted


def test_shortage_valid_and_blank_means_zero() -> None:
    assert parse_shortage_query({"available_pct": "30", "extraction_pct": "12.5"}).value == Shortage(30.0, 12.5)
    assert parse_shortage_query({"available_pct": "", "extraction_pct": "40"}).value == Shortage(0.0, 40.0)
    assert parse_shortage_query({"available_pct": "0", "extraction_pct": "100"}).ok


@pytest.mark.parametrize(("field", "value"), [("available_pct", "-1"), ("extraction_pct", "100.5"),
                                              ("available_pct", "abc"), ("extraction_pct", "inf")])
def test_shortage_bounds(field: str, value: str) -> None:
    result = parse_shortage_query({"available_pct": "10", "extraction_pct": "10", field: value})
    assert result.value is None
    assert list(result.errors) == [field]
    assert result.raw[field] == value
