"""Example tests for the Farmer and settings parts of fairflow.web.store."""

from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path

import pytest

from fairflow.config import DEFAULT_CONFIG
from fairflow.errors import ValidationError
from fairflow.network import generate_network
from fairflow.web.store import DEFAULT_DAILY_SETTINGS, SchemaVersionError, Store
from fairflow.web.types import DailySettings, FarmerFields

FIELDS = FarmerFields(
    name="Asha",
    area_ha=1.5,
    crop="wheat",
    stage="mid_season",
    soil_moisture=0.3,
    position=0.8,
    conveyance_efficiency=0.75,
)


def dump(path: Path) -> dict[str, list[tuple]]:
    """Every row of every table, for before/after comparisons."""
    with sqlite3.connect(path) as conn:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        result = {t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall(), key=repr) for t in tables}
    conn.close()
    return result


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "test.db")


# ---- creation and schema version


def test_new_store_has_defaults(store: Store) -> None:
    assert store.list_farmers() == []
    assert store.get_config() == DEFAULT_CONFIG
    assert store.get_daily_settings() == DEFAULT_DAILY_SETTINGS
    assert store.get_daily_settings().daily_windows == ((360, 600), (1200, 1320))
    tables = dump(store.db_path)
    assert {"meta", "farmers", "settings", "cycles", "ledger_records", "users"} <= set(tables)
    assert tables["users"] == [] and tables["ledger_records"] == [] and tables["cycles"] == []


def test_creates_missing_parent_directory(tmp_path: Path) -> None:
    store = Store(tmp_path / "a" / "b" / "fairflow.db")
    assert store.db_path.exists()


def test_unsupported_schema_version_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    Store(path)
    with sqlite3.connect(path) as conn:
        conn.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
    conn.close()
    with pytest.raises(SchemaVersionError, match="'2'"):
        Store(path)


def test_foreign_database_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "other.db"
    with sqlite3.connect(path) as conn:
        conn.execute("CREATE TABLE something (x INTEGER)")
    conn.close()
    with pytest.raises(SchemaVersionError):
        Store(path)


def test_reopen_keeps_data(tmp_path: Path) -> None:
    path = tmp_path / "test.db"
    first = Store(path)
    farmer = first.add_farmer(FIELDS)
    daily = dataclasses.replace(DEFAULT_DAILY_SETTINGS, available_water=5000.0, daily_windows=((300, 480),))
    first.save_config(daily)
    second = Store(path)
    assert second.list_farmers() == [farmer]
    assert second.get_daily_settings() == daily


# ---- transactions


def test_transaction_rolls_back_on_error(store: Store) -> None:
    before = dump(store.db_path)
    with pytest.raises(RuntimeError):
        with store.transaction() as conn:
            conn.execute("DELETE FROM meta")
            raise RuntimeError("boom")
    assert dump(store.db_path) == before


def test_ledger_triggers_reject_update_and_delete(store: Store) -> None:
    with store.transaction() as conn:
        conn.execute(
            "INSERT INTO cycles (cycle_id, committed_at, committed_by, history_boost, config_json, farmers_json) "
            "VALUES ('C1', 'now', 'u', 2.0, '{}', '[]')"
        )
        conn.execute(
            "INSERT INTO ledger_records (cycle_id, revision, farmer_id, demand, essential, allocated, satisfaction) "
            "VALUES ('C1', 1, 'F01', 10, 5, 5, 0.5)"
        )
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with store.transaction() as conn:
            conn.execute("UPDATE ledger_records SET allocated = 0")
    with pytest.raises(sqlite3.IntegrityError, match="append-only"):
        with store.transaction() as conn:
            conn.execute("DELETE FROM ledger_records")


# ---- farmers


def test_add_and_get_farmer(store: Store) -> None:
    farmer = store.add_farmer(FIELDS)
    assert farmer.farmer_id == "F01"
    assert store.get_farmer("F01") == farmer
    assert store.get_farmer("F99") is None
    assert store.add_farmer(dataclasses.replace(FIELDS, name="Ravi")).farmer_id == "F02"
    assert [f.farmer_id for f in store.list_farmers()] == ["F01", "F02"]


def test_identifiers_are_not_reused_after_delete(store: Store) -> None:
    a = store.add_farmer(FIELDS)
    b = store.add_farmer(FIELDS)
    store.delete_farmer(b.farmer_id)
    store.delete_farmer(a.farmer_id)
    assert store.add_farmer(FIELDS).farmer_id == "F03"


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"area_ha": 0.0}, "area_ha"),
        ({"position": 1.5}, "position"),
        ({"soil_moisture": -0.1}, "soil_moisture"),
        ({"conveyance_efficiency": 0.0}, "conveyance_efficiency"),
        ({"crop": "rice"}, "crop"),
        ({"stage": "harvest"}, "stage"),
        ({"name": "  "}, "name"),
    ],
)
def test_invalid_add_and_edit_change_nothing(store: Store, change: dict, field: str) -> None:
    existing = store.add_farmer(FIELDS)
    before = dump(store.db_path)
    with pytest.raises(ValidationError) as add_err:
        store.add_farmer(dataclasses.replace(FIELDS, **change))
    assert add_err.value.field == field
    with pytest.raises(ValidationError) as edit_err:
        store.update_farmer(dataclasses.replace(existing, **change))
    assert edit_err.value.field == field
    assert dump(store.db_path) == before


def test_update_farmer_replaces_fields(store: Store) -> None:
    farmer = store.add_farmer(FIELDS)
    edited = dataclasses.replace(farmer, name="Asha K", area_ha=2.0, crop="maize", stage="late", position=0.1)
    store.update_farmer(edited)
    assert store.get_farmer(farmer.farmer_id) == edited


def test_update_and_delete_missing_farmer(store: Store) -> None:
    store.add_farmer(FIELDS)
    before = dump(store.db_path)
    ghost = dataclasses.replace(store.list_farmers()[0], farmer_id="F42")
    with pytest.raises(ValidationError) as err:
        store.update_farmer(ghost)
    assert err.value.field == "farmer_id"
    with pytest.raises(ValidationError) as err:
        store.delete_farmer("F42")
    assert err.value.field == "farmer_id"
    assert dump(store.db_path) == before


def test_delete_farmer(store: Store) -> None:
    a = store.add_farmer(FIELDS)
    b = store.add_farmer(FIELDS)
    store.delete_farmer(a.farmer_id)
    assert store.list_farmers() == [b]


# ---- demo network


def test_load_demo_network_into_empty_store(store: Store) -> None:
    loaded = store.load_demo_network(seed=42, count=12)
    generated = generate_network(42, 12)
    assert [f.farmer_id for f in loaded] == [f"F{i:02d}" for i in range(1, 13)]
    assert store.list_farmers() == loaded
    for new, gen in zip(loaded, generated):
        assert new.name == f"Farmer {new.farmer_id[1:]}"
        assert dataclasses.replace(new, farmer_id=gen.farmer_id, name=gen.name) == gen


def test_load_demo_network_uses_fresh_identifiers(store: Store) -> None:
    farmer = store.add_farmer(FIELDS)
    store.delete_farmer(farmer.farmer_id)
    loaded = store.load_demo_network(seed=1, count=10)
    assert loaded[0].farmer_id == "F02"
    assert loaded[-1].farmer_id == "F11"


def test_load_demo_network_rejected_when_farmers_stored(store: Store) -> None:
    store.add_farmer(FIELDS)
    before = dump(store.db_path)
    with pytest.raises(ValidationError) as err:
        store.load_demo_network(seed=42, count=12)
    assert err.value.field == "farmers"
    assert dump(store.db_path) == before


def test_load_demo_network_rejects_small_count(store: Store) -> None:
    before = dump(store.db_path)
    with pytest.raises(ValidationError) as err:
        store.load_demo_network(seed=42, count=5)
    assert err.value.field == "count"
    assert dump(store.db_path) == before


# ---- settings


def test_save_config_expands_daily_windows(store: Store) -> None:
    daily = DailySettings(
        cycle_days=2.0,
        et0_mm_per_day=5.0,
        available_water=4000.0,
        extraction_limit=3000.0,
        pump_rate_m3_per_h=60.0,
        daily_windows=((1200, 1320), (360, 600)),
    )
    cfg = store.save_config(daily)
    assert [(w.start, w.end) for w in cfg.windows] == [(360, 600), (1200, 1320), (1800, 2040), (2640, 2760)]
    assert store.get_config() == cfg
    assert store.get_daily_settings().daily_windows == ((360, 600), (1200, 1320))
    assert store.get_config().available_water == 4000.0


@pytest.mark.parametrize(
    ("change", "field"),
    [
        ({"cycle_days": 0.0}, "cycle_days"),
        ({"et0_mm_per_day": -1.0}, "et0_mm_per_day"),
        ({"available_water": -1.0}, "available_water"),
        ({"extraction_limit": -5.0}, "extraction_limit"),
        ({"pump_rate_m3_per_h": -0.1}, "pump_rate_m3_per_h"),
        ({"daily_windows": ((600, 360),)}, "daily_windows"),
        ({"daily_windows": ((360, 600), (500, 700))}, "daily_windows"),
        ({"daily_windows": ((0, 1441),)}, "daily_windows"),
        ({"daily_windows": ((0, 60), (100, 160), (200, 260), (300, 360), (400, 460))}, "daily_windows"),
    ],
)
def test_invalid_settings_keep_stored_config(store: Store, change: dict, field: str) -> None:
    before = dump(store.db_path)
    with pytest.raises(ValidationError) as err:
        store.save_config(dataclasses.replace(DEFAULT_DAILY_SETTINGS, **change))
    assert err.value.field == field
    assert dump(store.db_path) == before
    assert store.get_config() == DEFAULT_CONFIG


def test_full_day_window_is_valid(store: Store) -> None:
    cfg = store.save_config(dataclasses.replace(DEFAULT_DAILY_SETTINGS, cycle_days=2.0, daily_windows=((0, 1440),)))
    assert [(w.start, w.end) for w in cfg.windows] == [(0, 1440), (1440, 2880)]


def test_no_power_windows_is_valid(store: Store) -> None:
    cfg = store.save_config(dataclasses.replace(DEFAULT_DAILY_SETTINGS, daily_windows=()))
    assert cfg.windows == ()
    assert store.get_daily_settings().daily_windows == ()
