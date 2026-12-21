"""Extra example tests for the Data_Store (task 17.6).

Covers new-file defaults, unsupported schema versions, the append-only ledger
triggers seen from a raw connection, identifier allocation after deletes,
loading the demo network, rollback when a write fails partway, reopening the
same file, and user account persistence.
"""

from __future__ import annotations

import dataclasses
import sqlite3
from pathlib import Path

import pytest

import fairflow.web.store as store_module
from fairflow.config import DEFAULT_CONFIG
from fairflow.errors import ValidationError
from fairflow.ledger import LedgerRecord
from fairflow.scenarios import run_cycle
from fairflow.web.store import SchemaVersionError, Store
from fairflow.web.types import CycleSnapshot, FarmerFields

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
    conn = sqlite3.connect(path)
    try:
        tables = [r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table' ORDER BY name")]
        return {t: sorted(conn.execute(f"SELECT * FROM {t}").fetchall(), key=repr) for t in tables}
    finally:
        conn.close()


def meta(path: Path) -> dict[str, str]:
    conn = sqlite3.connect(path)
    try:
        return dict(conn.execute("SELECT key, value FROM meta").fetchall())
    finally:
        conn.close()


def commit(store: Store, user: str = "asha") -> tuple[CycleSnapshot, list[LedgerRecord]]:
    """Plan the next cycle on the stored data and store it."""
    farmers, config, ledger = store.list_farmers(), store.get_config(), store.ledger()
    cycle_id = store.next_cycle_id()
    before = len(ledger.records())
    run_cycle(farmers, config, ledger, cycle_id)
    records = list(ledger.records()[before:])
    return store.insert_cycle(cycle_id, user, 2.0, config, farmers, records), records


@pytest.fixture
def store(tmp_path: Path) -> Store:
    return Store(tmp_path / "test.db")


# ---- Req 15.2: a new file gets the version-1 schema and the defaults


def test_new_file_has_version_one_counter_and_default_config(tmp_path: Path) -> None:
    path = tmp_path / "new.db"
    assert not path.exists()
    store = Store(path)
    assert path.exists()
    assert meta(path) == {"schema_version": "1", "next_farmer_number": "1"}
    assert store.get_config() == DEFAULT_CONFIG
    assert store.list_farmers() == []
    assert store.list_cycles() == []
    assert store.ledger().records() == ()
    assert store.next_cycle_id() == "C1"
    tables = dump(path)
    assert tables["users"] == []
    assert tables["cycles"] == []
    assert tables["ledger_records"] == []


# ---- Req 15.8: an unsupported schema version is refused and the file is untouched


def test_schema_version_two_raises_and_leaves_file_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "v2.db"
    Store(path).add_farmer(FIELDS)
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("UPDATE meta SET value = '2' WHERE key = 'schema_version'")
    conn.close()
    before = dump(path)
    with pytest.raises(SchemaVersionError, match="'2'"):
        Store(path)
    assert dump(path) == before
    assert meta(path) == {"schema_version": "2", "next_farmer_number": "2"}


def test_missing_schema_version_row_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "noversion.db"
    Store(path)
    conn = sqlite3.connect(path)
    with conn:
        conn.execute("DELETE FROM meta WHERE key = 'schema_version'")
    conn.close()
    before = dump(path)
    with pytest.raises(SchemaVersionError):
        Store(path)
    assert dump(path) == before


# ---- Req 15.5: triggers reject UPDATE and DELETE from any connection


def test_triggers_reject_update_and_delete_from_raw_connection(store: Store) -> None:
    store.load_demo_network(seed=42, count=10)
    _, records = commit(store)
    before = dump(store.db_path)
    conn = sqlite3.connect(store.db_path)
    try:
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("UPDATE ledger_records SET allocated = 0")
        with pytest.raises(sqlite3.IntegrityError, match="append-only"):
            conn.execute("DELETE FROM ledger_records WHERE farmer_id = 'F01'")
        conn.rollback()
    finally:
        conn.close()
    assert dump(store.db_path) == before
    assert store.ledger_records("C1") == tuple(records)


def test_ledger_insert_still_allowed(store: Store) -> None:
    """The triggers block only UPDATE and DELETE; appending stays possible."""
    store.load_demo_network(seed=42, count=10)
    commit(store)
    commit(store)
    assert len(store.ledger().records()) == 20


# ---- Req 14.6: identifiers are never reused


def test_ids_after_deletes_continue_from_counter(store: Store) -> None:
    ids = [store.add_farmer(FIELDS).farmer_id for _ in range(3)]
    assert ids == ["F01", "F02", "F03"]
    store.delete_farmer("F03")  # deleting the highest identifier
    assert store.add_farmer(FIELDS).farmer_id == "F04"
    for farmer in store.list_farmers():
        store.delete_farmer(farmer.farmer_id)
    assert store.list_farmers() == []
    assert store.add_farmer(FIELDS).farmer_id == "F05"
    assert meta(store.db_path)["next_farmer_number"] == "6"


def test_ids_not_reused_after_reopen(tmp_path: Path) -> None:
    path = tmp_path / "ids.db"
    first = Store(path)
    first.add_farmer(FIELDS)
    first.add_farmer(FIELDS)
    first.delete_farmer("F02")
    assert Store(path).add_farmer(FIELDS).farmer_id == "F03"


# ---- Req 14.9, 14.10: demo network into an empty and a non-empty store


def test_demo_network_into_empty_store(store: Store) -> None:
    loaded = store.load_demo_network(seed=42, count=12)
    assert len(loaded) == 12
    assert store.list_farmers() == loaded
    assert meta(store.db_path)["next_farmer_number"] == "13"


def test_demo_network_into_non_empty_store_is_rejected(store: Store) -> None:
    existing = store.add_farmer(FIELDS)
    before = dump(store.db_path)
    with pytest.raises(ValidationError) as err:
        store.load_demo_network(seed=42, count=12)
    assert err.value.field == "farmers"
    assert dump(store.db_path) == before
    assert store.list_farmers() == [existing]
    assert store.add_farmer(FIELDS).farmer_id == "F02"


# ---- Req 15.4: a write that fails partway leaves the file exactly as before


def test_exception_inside_transaction_after_insert_rolls_back(store: Store) -> None:
    store.add_farmer(FIELDS)
    before = dump(store.db_path)
    with pytest.raises(RuntimeError, match="injected"):
        with store.transaction() as conn:
            conn.execute(
                "INSERT INTO farmers VALUES ('F99', 'X', 1.0, 'wheat', 'late', 0.2, 0.5, 0.8)"
            )
            conn.execute("UPDATE meta SET value = '100' WHERE key = 'next_farmer_number'")
            raise RuntimeError("injected")
    assert dump(store.db_path) == before


def test_demo_load_failing_partway_rolls_back(store: Store, monkeypatch: pytest.MonkeyPatch) -> None:
    """Fail on the fourth Farmer, after three inserts and counter increments."""
    before = dump(store.db_path)
    real = store_module._validate_stored_farmer
    calls = {"n": 0}

    def fail_on_fourth(farmer):  # type: ignore[no-untyped-def]
        calls["n"] += 1
        if calls["n"] == 4:
            raise RuntimeError("injected failure")
        real(farmer)

    monkeypatch.setattr(store_module, "_validate_stored_farmer", fail_on_fourth)
    with pytest.raises(RuntimeError, match="injected failure"):
        store.load_demo_network(seed=42, count=12)
    assert calls["n"] == 4
    monkeypatch.undo()
    assert dump(store.db_path) == before
    assert store.load_demo_network(seed=42, count=12)[0].farmer_id == "F01"


def test_add_farmer_failing_after_counter_increment_rolls_back(
    store: Store, monkeypatch: pytest.MonkeyPatch
) -> None:
    store.add_farmer(FIELDS)
    before = dump(store.db_path)

    def broken_values(farmer):  # type: ignore[no-untyped-def]
        raise RuntimeError("injected failure")

    monkeypatch.setattr(store_module, "_farmer_values", broken_values)
    with pytest.raises(RuntimeError, match="injected failure"):
        store.add_farmer(FIELDS)
    monkeypatch.undo()
    assert dump(store.db_path) == before
    assert store.add_farmer(FIELDS).farmer_id == "F02"


def test_duplicate_user_leaves_store_unchanged(store: Store) -> None:
    store.add_user("asha", "hash-1")
    before = dump(store.db_path)
    with pytest.raises(ValidationError) as err:
        store.add_user("asha", "hash-2")
    assert err.value.field == "username"
    assert dump(store.db_path) == before
    assert store.get_password_hash("asha") == "hash-1"


# ---- users


def test_add_user_and_get_password_hash(store: Store) -> None:
    assert store.get_password_hash("asha") is None
    store.add_user("asha", "pbkdf2_sha256$1$salt$hash")
    store.add_user("ravi", "other-hash")
    assert store.get_password_hash("asha") == "pbkdf2_sha256$1$salt$hash"
    assert store.get_password_hash("ravi") == "other-hash"
    assert store.get_password_hash("ASHA") is None


@pytest.mark.parametrize(("username", "password_hash", "field"), [("", "h", "username"), ("u", "", "password")])
def test_add_user_rejects_empty_values(store: Store, username: str, password_hash: str, field: str) -> None:
    before = dump(store.db_path)
    with pytest.raises(ValidationError) as err:
        store.add_user(username, password_hash)
    assert err.value.field == field
    assert dump(store.db_path) == before


# ---- Req 15.3: reopening the same file gives back everything


def test_reopen_gives_same_farmers_config_users_cycles_and_ledger(tmp_path: Path) -> None:
    path = tmp_path / "reopen.db"
    first = Store(path)
    first.load_demo_network(seed=7, count=10)
    first.delete_farmer("F04")
    first.update_farmer(dataclasses.replace(first.get_farmer("F02"), name="Renamed"))
    daily = dataclasses.replace(
        first.get_daily_settings(), available_water=4321.0, daily_windows=((300, 480), (1000, 1100))
    )
    first.save_config(daily)
    first.add_user("asha", "hash-a")
    c1, r1 = commit(first, user="asha")
    c2, r2 = commit(first, user="asha")

    farmers, config, summaries = first.list_farmers(), first.get_config(), first.list_cycles()
    second = Store(path)
    assert second.list_farmers() == farmers
    assert second.get_daily_settings() == daily
    assert second.get_config() == config
    assert second.get_password_hash("asha") == "hash-a"
    assert second.list_cycles() == summaries
    assert second.get_cycle("C1") == c1
    assert second.get_cycle("C2") == c2
    assert second.ledger().records() == tuple(r1 + r2)
    assert second.next_cycle_id() == "C3"
    assert second.add_farmer(FIELDS).farmer_id == "F11"
