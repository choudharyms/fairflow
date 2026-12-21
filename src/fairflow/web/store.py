"""Data_Store: the SQLite database of the Web_App (Req 15).

The store keeps Farmers, the Cycle_Config, committed cycles, the
Allocation_Ledger, and user accounts in one SQLite file.

Rules:

* Every write validates its input with the library before it opens a
  transaction, and runs inside ``transaction()`` (``BEGIN IMMEDIATE`` ...
  ``COMMIT``, ``ROLLBACK`` on any error), so a failed write leaves the database
  unchanged (Req 15.4).
* All SQL uses ``?`` placeholders. Table and column names are constants in
  this module and never come from user input (Req 15.9).
* Farmer identifiers are ``F{n:02d}`` where ``n`` comes from
  ``meta.next_farmer_number``. The counter is incremented in the same
  transaction and never decreases, so a deleted identifier is never reused
  (Req 14.6).
* A new file gets the version-1 schema and the default Cycle_Config (Req 15.2).
  An existing file with any other ``schema_version`` raises
  ``SchemaVersionError`` (Req 15.8).
* When the parent directory of ``db_path`` does not exist it is created.

Connections: the store opens a new short-lived connection for every method
call and closes it afterwards. A ``Store`` holds no open connection, so one
instance may be shared between threads (for example the request handlers of
the Web_App) or created per request.
"""

from __future__ import annotations

import dataclasses
import json
import math
import sqlite3
from collections.abc import Iterator, Sequence
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from fairflow.config import (
    DEFAULT_AVAILABLE_WATER,
    DEFAULT_CYCLE_DAYS,
    DEFAULT_DAILY_WINDOWS,
    DEFAULT_ET0_MM_PER_DAY,
    DEFAULT_EXTRACTION_LIMIT,
    DEFAULT_PUMP_RATE_M3_PER_H,
    MINUTES_PER_DAY,
    daily_windows,
    validate_config,
)
from fairflow.errors import FairFlowError, ValidationError
from fairflow.ledger import AllocationLedger, LedgerRecord
from fairflow.models import CycleConfig, Farmer, PowerWindow
from fairflow.network import generate_network
from fairflow.registry import validate_farmer
from fairflow.scheduler import validate_windows
from fairflow.web.types import CycleSnapshot, CycleSummary, DailySettings, FarmerFields

SCHEMA_VERSION = "1"
MAX_DAILY_WINDOWS = 4
"""The Settings page accepts at most four Power_Windows per day."""


class SchemaVersionError(FairFlowError):
    """The Data_Store file has a schema version this Web_App does not support."""


# --------------------------------------------------------------------------- schema

_SCHEMA: tuple[str, ...] = (
    "CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)",
    """CREATE TABLE farmers (
        farmer_id TEXT PRIMARY KEY, name TEXT NOT NULL, area_ha REAL NOT NULL,
        crop TEXT NOT NULL, stage TEXT NOT NULL, soil_moisture REAL NOT NULL,
        position REAL NOT NULL, conveyance_efficiency REAL NOT NULL)""",
    """CREATE TABLE settings (
        id INTEGER PRIMARY KEY CHECK (id = 1), cycle_days REAL NOT NULL,
        et0_mm_per_day REAL NOT NULL, available_water REAL NOT NULL,
        extraction_limit REAL NOT NULL, pump_rate_m3_per_h REAL NOT NULL,
        daily_windows TEXT NOT NULL)""",
    """CREATE TABLE cycles (
        seq INTEGER PRIMARY KEY AUTOINCREMENT, cycle_id TEXT NOT NULL UNIQUE,
        committed_at TEXT NOT NULL, committed_by TEXT NOT NULL,
        history_boost REAL NOT NULL, config_json TEXT NOT NULL, farmers_json TEXT NOT NULL)""",
    """CREATE TABLE ledger_records (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        cycle_id TEXT NOT NULL REFERENCES cycles(cycle_id), revision INTEGER NOT NULL,
        farmer_id TEXT NOT NULL, demand REAL NOT NULL, essential REAL NOT NULL,
        allocated REAL NOT NULL, satisfaction REAL NOT NULL,
        UNIQUE (cycle_id, revision, farmer_id))""",
    """CREATE TRIGGER ledger_no_update BEFORE UPDATE ON ledger_records
        BEGIN SELECT RAISE(ABORT, 'ledger records are append-only'); END""",
    """CREATE TRIGGER ledger_no_delete BEFORE DELETE ON ledger_records
        BEGIN SELECT RAISE(ABORT, 'ledger records are append-only'); END""",
    """CREATE TABLE users (
        username TEXT PRIMARY KEY, password_hash TEXT NOT NULL, created_at TEXT NOT NULL)""",
)

_FARMER_COLUMNS = (
    "farmer_id",
    "name",
    "area_ha",
    "crop",
    "stage",
    "soil_moisture",
    "position",
    "conveyance_efficiency",
)
_FARMER_SELECT = f"SELECT {', '.join(_FARMER_COLUMNS)} FROM farmers"
_FARMER_INSERT = (
    f"INSERT INTO farmers ({', '.join(_FARMER_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _FARMER_COLUMNS)})"
)
_FARMER_UPDATE = (
    "UPDATE farmers SET "
    + ", ".join(f"{c} = ?" for c in _FARMER_COLUMNS[1:])
    + " WHERE farmer_id = ?"
)

_SETTINGS_COLUMNS = (
    "cycle_days",
    "et0_mm_per_day",
    "available_water",
    "extraction_limit",
    "pump_rate_m3_per_h",
    "daily_windows",
)
_SETTINGS_SELECT = f"SELECT {', '.join(_SETTINGS_COLUMNS)} FROM settings WHERE id = 1"
_SETTINGS_UPSERT = (
    f"INSERT OR REPLACE INTO settings (id, {', '.join(_SETTINGS_COLUMNS)}) "
    f"VALUES (1, {', '.join('?' for _ in _SETTINGS_COLUMNS)})"
)

_META_GET = "SELECT value FROM meta WHERE key = ?"
_META_SET = "INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)"
_KEY_SCHEMA_VERSION = "schema_version"
_KEY_NEXT_FARMER = "next_farmer_number"


# --------------------------------------------------------------------------- helpers


def farmer_id_for(number: int) -> str:
    """Return the identifier for counter value ``number``, e.g. ``F07``."""
    return f"F{number:02d}"


def _farmer_from_row(row: Sequence[object]) -> Farmer:
    return Farmer(
        farmer_id=str(row[0]),
        name=str(row[1]),
        area_ha=float(row[2]),
        crop=str(row[3]),
        stage=str(row[4]),
        soil_moisture=float(row[5]),
        position=float(row[6]),
        conveyance_efficiency=float(row[7]),
    )


def _farmer_values(farmer: Farmer) -> tuple[object, ...]:
    return (
        farmer.farmer_id,
        farmer.name,
        float(farmer.area_ha),
        farmer.crop,
        farmer.stage,
        float(farmer.soil_moisture),
        float(farmer.position),
        float(farmer.conveyance_efficiency),
    )


def _validate_stored_farmer(farmer: Farmer) -> None:
    """Library validation plus a non-empty name, which the Data_Store requires."""
    if not isinstance(farmer.name, str) or not farmer.name.strip():
        raise ValidationError("name", "name must not be empty")
    validate_farmer(farmer)


def _farmer_from_fields(farmer_id: str, fields: FarmerFields) -> Farmer:
    return Farmer(
        farmer_id=farmer_id,
        name=fields.name,
        area_ha=fields.area_ha,
        crop=fields.crop,
        stage=fields.stage,
        soil_moisture=fields.soil_moisture,
        position=fields.position,
        conveyance_efficiency=fields.conveyance_efficiency,
    )


def _whole_minute(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValidationError("daily_windows", f"window times must be numbers of minutes, got {value!r}")
    if value != int(value):
        raise ValidationError("daily_windows", f"window times must be whole minutes, got {value!r}")
    return int(value)


def normalize_daily_windows(windows: object) -> tuple[tuple[int, int], ...]:
    """Check daily (start, end) minute pairs and return them sorted as integers.

    Raises ``ValidationError("daily_windows")`` unless there are at most
    ``MAX_DAILY_WINDOWS`` pairs, each with ``0 <= start < end <= 1440``, and no
    two pairs overlap.
    """
    try:
        pairs = [tuple(pair) for pair in windows]  # type: ignore[union-attr]
    except TypeError:
        raise ValidationError("daily_windows", "power windows must be a list of (start, end) pairs") from None
    if len(pairs) > MAX_DAILY_WINDOWS:
        raise ValidationError("daily_windows", f"at most {MAX_DAILY_WINDOWS} power windows per day are allowed")
    result: list[tuple[int, int]] = []
    for pair in pairs:
        if len(pair) != 2:
            raise ValidationError("daily_windows", "each power window needs a start and an end time")
        start, end = _whole_minute(pair[0]), _whole_minute(pair[1])
        if not 0 <= start < end <= MINUTES_PER_DAY:
            raise ValidationError(
                "daily_windows",
                "each power window must end after it starts, within one day (00:00 to 24:00)",
            )
        result.append((start, end))
    result.sort()
    for (_, prev_end), (next_start, _) in zip(result, result[1:]):
        if next_start < prev_end:
            raise ValidationError("daily_windows", "power windows must not overlap")
    return tuple(result)


def config_from_daily(daily: DailySettings) -> CycleConfig:
    """Validate ``daily`` and expand it into a ``CycleConfig``.

    Errors name the ``DailySettings`` attribute that is invalid.
    """
    windows = normalize_daily_windows(daily.daily_windows)
    cfg = CycleConfig(
        cycle_days=daily.cycle_days,
        et0_mm_per_day=daily.et0_mm_per_day,
        available_water=daily.available_water,
        extraction_limit=daily.extraction_limit,
        pump_rate_m3_per_h=daily.pump_rate_m3_per_h,
        windows=(),
    )
    validate_config(cfg)
    try:
        expanded = daily_windows(float(daily.cycle_days), windows)
        validate_windows(expanded)
    except ValidationError as exc:
        field = "daily_windows" if exc.field == "windows" else exc.field
        raise ValidationError(field, exc.message) from None
    return CycleConfig(
        cycle_days=float(daily.cycle_days),
        et0_mm_per_day=float(daily.et0_mm_per_day),
        available_water=float(daily.available_water),
        extraction_limit=float(daily.extraction_limit),
        pump_rate_m3_per_h=float(daily.pump_rate_m3_per_h),
        windows=expanded,
    )


DEFAULT_DAILY_SETTINGS = DailySettings(
    cycle_days=DEFAULT_CYCLE_DAYS,
    et0_mm_per_day=DEFAULT_ET0_MM_PER_DAY,
    available_water=DEFAULT_AVAILABLE_WATER,
    extraction_limit=DEFAULT_EXTRACTION_LIMIT,
    pump_rate_m3_per_h=DEFAULT_PUMP_RATE_M3_PER_H,
    daily_windows=normalize_daily_windows(DEFAULT_DAILY_WINDOWS),
)


def _settings_values(daily: DailySettings, windows: tuple[tuple[int, int], ...]) -> tuple[object, ...]:
    return (
        float(daily.cycle_days),
        float(daily.et0_mm_per_day),
        float(daily.available_water),
        float(daily.extraction_limit),
        float(daily.pump_rate_m3_per_h),
        json.dumps([list(w) for w in windows]),
    )


# --------------------------------------------------------------------------- store


# --------------------------------------------------------------------------- cycles and ledger

_CYCLE_COLUMNS = (
    "cycle_id",
    "seq",
    "committed_at",
    "committed_by",
    "history_boost",
    "config_json",
    "farmers_json",
)
_CYCLE_SELECT = f"SELECT {', '.join(_CYCLE_COLUMNS)} FROM cycles"
_CYCLE_INSERT = (
    "INSERT INTO cycles (cycle_id, committed_at, committed_by, history_boost, config_json, farmers_json) "
    "VALUES (?, ?, ?, ?, ?, ?)"
)
_CYCLE_SEQ = "SELECT seq FROM cycles WHERE cycle_id = ?"
_NEXT_SEQ = "SELECT COALESCE(MAX(seq), 0) + 1 FROM cycles"
_CYCLE_SUMMARIES = (
    "SELECT c.cycle_id, c.seq, c.committed_at, c.committed_by, "
    "COUNT(l.id), COALESCE(SUM(l.demand), 0.0), COALESCE(SUM(l.allocated), 0.0) "
    "FROM cycles AS c LEFT JOIN ledger_records AS l "
    "ON l.cycle_id = c.cycle_id AND l.revision = 1 "
    "GROUP BY c.seq ORDER BY c.seq"
)

_LEDGER_COLUMNS = (
    "cycle_id",
    "revision",
    "farmer_id",
    "demand",
    "essential",
    "allocated",
    "satisfaction",
)
_LEDGER_SELECT = (
    f"SELECT {', '.join('l.' + c for c in _LEDGER_COLUMNS)} "
    "FROM ledger_records AS l JOIN cycles AS c ON c.cycle_id = l.cycle_id"
)
_LEDGER_INSERT = (
    f"INSERT INTO ledger_records ({', '.join(_LEDGER_COLUMNS)}) "
    f"VALUES ({', '.join('?' for _ in _LEDGER_COLUMNS)})"
)


def cycle_id_for(seq: int) -> str:
    """Return the identifier of the cycle with sequence number ``seq``, e.g. ``C3``."""
    return f"C{seq}"


def _config_to_json(cfg: CycleConfig) -> str:
    """Serialize the full Cycle_Config, including the expanded windows.

    ``json`` writes floats with ``repr``, so loading gives back equal floats.
    """
    return json.dumps(
        {
            "cycle_days": float(cfg.cycle_days),
            "et0_mm_per_day": float(cfg.et0_mm_per_day),
            "available_water": float(cfg.available_water),
            "extraction_limit": float(cfg.extraction_limit),
            "pump_rate_m3_per_h": float(cfg.pump_rate_m3_per_h),
            "windows": [[float(w.start), float(w.end)] for w in cfg.windows],
        },
        allow_nan=False,
    )


def _config_from_json(text: str) -> CycleConfig:
    data = json.loads(text)
    return CycleConfig(
        cycle_days=float(data["cycle_days"]),
        et0_mm_per_day=float(data["et0_mm_per_day"]),
        available_water=float(data["available_water"]),
        extraction_limit=float(data["extraction_limit"]),
        pump_rate_m3_per_h=float(data["pump_rate_m3_per_h"]),
        windows=tuple(PowerWindow(float(s), float(e)) for s, e in data["windows"]),
    )


def _farmers_to_json(farmers: Sequence[Farmer]) -> str:
    ordered = sorted(farmers, key=lambda f: f.farmer_id)
    return json.dumps([dataclasses.asdict(f) for f in ordered], allow_nan=False)


def _farmers_from_json(text: str) -> tuple[Farmer, ...]:
    return tuple(
        Farmer(
            farmer_id=str(d["farmer_id"]),
            name=str(d["name"]),
            area_ha=float(d["area_ha"]),
            crop=str(d["crop"]),
            stage=str(d["stage"]),
            soil_moisture=float(d["soil_moisture"]),
            position=float(d["position"]),
            conveyance_efficiency=float(d["conveyance_efficiency"]),
        )
        for d in json.loads(text)
    )


def _snapshot_from_row(row: Sequence[object]) -> CycleSnapshot:
    return CycleSnapshot(
        cycle_id=str(row[0]),
        seq=int(row[1]),  # type: ignore[arg-type]
        committed_at=str(row[2]),
        committed_by=str(row[3]),
        history_boost=float(row[4]),  # type: ignore[arg-type]
        config=_config_from_json(str(row[5])),
        farmers=_farmers_from_json(str(row[6])),
    )


def _record_from_row(row: Sequence[object]) -> LedgerRecord:
    return LedgerRecord(
        cycle_id=str(row[0]),
        revision=int(row[1]),  # type: ignore[arg-type]
        farmer_id=str(row[2]),
        demand=float(row[3]),  # type: ignore[arg-type]
        essential=float(row[4]),  # type: ignore[arg-type]
        allocated=float(row[5]),  # type: ignore[arg-type]
        satisfaction=float(row[6]),  # type: ignore[arg-type]
    )


def _record_values(record: LedgerRecord) -> tuple[object, ...]:
    return (
        record.cycle_id,
        int(record.revision),
        record.farmer_id,
        float(record.demand),
        float(record.essential),
        float(record.allocated),
        float(record.satisfaction),
    )


def _finite_nonnegative(value: object) -> bool:
    return (
        not isinstance(value, bool)
        and isinstance(value, (int, float))
        and math.isfinite(value)
        and value >= 0
    )


def _validate_cycle_inputs(
    cycle_id: str,
    committed_by: str,
    history_boost: float,
    config: CycleConfig,
    farmers: Sequence[Farmer],
    records: Sequence[LedgerRecord],
) -> None:
    """Check a cycle before it is stored. Raises ``ValidationError`` naming the field."""
    if not isinstance(cycle_id, str) or not cycle_id:
        raise ValidationError("cycle_id", "cycle identifier must not be empty")
    if not isinstance(committed_by, str) or not committed_by:
        raise ValidationError("committed_by", "the committing user must be named")
    if not _finite_nonnegative(history_boost):
        raise ValidationError("history_boost", f"must be a finite number >= 0, got {history_boost!r}")
    validate_config(config)
    validate_windows(config.windows)
    if not farmers:
        raise ValidationError("farmers", "a cycle needs at least one farmer")
    farmer_ids = [f.farmer_id for f in farmers]
    if len(set(farmer_ids)) != len(farmer_ids):
        raise ValidationError("farmers", "farmer identifiers in a cycle must be unique")
    for farmer in farmers:
        validate_farmer(farmer)
    record_ids: list[str] = []
    for record in records:
        if record.cycle_id != cycle_id:
            raise ValidationError(
                "records", f"record for cycle {record.cycle_id!r} cannot be stored with cycle {cycle_id!r}"
            )
        if record.revision != 1:
            raise ValidationError("records", "a committed cycle stores revision 1 only")
        for name in ("demand", "essential", "allocated", "satisfaction"):
            if not _finite_nonnegative(getattr(record, name)):
                raise ValidationError("records", f"{name} must be a finite number >= 0")
        if record.satisfaction > 1:
            raise ValidationError("records", "satisfaction must be at most 1")
        record_ids.append(record.farmer_id)
    if sorted(record_ids) != sorted(farmer_ids):
        raise ValidationError("records", "the cycle needs exactly one ledger record per farmer")


class Store:
    """Typed access to the SQLite Data_Store at ``db_path``."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._initialize()

    # ---- connections and transactions

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path, isolation_level=None, timeout=10.0)
        conn.execute("PRAGMA foreign_keys = ON")
        return conn

    @contextmanager
    def _read(self) -> Iterator[sqlite3.Connection]:
        with closing(self._connect()) as conn:
            yield conn

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Yield a connection inside ``BEGIN IMMEDIATE``; commit on success, roll back on error."""
        with closing(self._connect()) as conn:
            conn.execute("BEGIN IMMEDIATE")
            try:
                yield conn
            except BaseException:
                conn.execute("ROLLBACK")
                raise
            conn.execute("COMMIT")

    def _initialize(self) -> None:
        with self.transaction() as conn:
            tables = {
                row[0]
                for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
            }
            if not tables:
                for statement in _SCHEMA:
                    conn.execute(statement)
                conn.execute(_META_SET, (_KEY_SCHEMA_VERSION, SCHEMA_VERSION))
                conn.execute(_META_SET, (_KEY_NEXT_FARMER, "1"))
                conn.execute(
                    _SETTINGS_UPSERT,
                    _settings_values(DEFAULT_DAILY_SETTINGS, DEFAULT_DAILY_SETTINGS.daily_windows),
                )
                return
            if "meta" not in tables:
                raise SchemaVersionError(
                    f"{self.db_path} is not a FairFlow Data_Store (no schema_version found)"
                )
            row = conn.execute(_META_GET, (_KEY_SCHEMA_VERSION,)).fetchone()
            version = None if row is None else row[0]
            if version != SCHEMA_VERSION:
                raise SchemaVersionError(
                    f"unsupported Data_Store schema version {version!r} in {self.db_path}; "
                    f"this FairFlow supports version {SCHEMA_VERSION!r}"
                )

    @staticmethod
    def _take_farmer_id(conn: sqlite3.Connection) -> str:
        row = conn.execute(_META_GET, (_KEY_NEXT_FARMER,)).fetchone()
        number = int(row[0])
        conn.execute(_META_SET, (_KEY_NEXT_FARMER, str(number + 1)))
        return farmer_id_for(number)

    # ---- farmers

    def list_farmers(self) -> list[Farmer]:
        """Return all stored Farmers sorted by identifier."""
        with self._read() as conn:
            rows = conn.execute(f"{_FARMER_SELECT} ORDER BY farmer_id").fetchall()
        return [_farmer_from_row(r) for r in rows]

    def get_farmer(self, farmer_id: str) -> Farmer | None:
        with self._read() as conn:
            row = conn.execute(f"{_FARMER_SELECT} WHERE farmer_id = ?", (farmer_id,)).fetchone()
        return None if row is None else _farmer_from_row(row)

    def add_farmer(self, fields: FarmerFields) -> Farmer:
        """Validate ``fields``, store them under a new identifier, and return the Farmer."""
        _validate_stored_farmer(_farmer_from_fields("F00", fields))
        with self.transaction() as conn:
            farmer = _farmer_from_fields(self._take_farmer_id(conn), fields)
            conn.execute(_FARMER_INSERT, _farmer_values(farmer))
        return farmer

    def update_farmer(self, farmer: Farmer) -> None:
        """Replace every field of the stored Farmer with the same identifier."""
        _validate_stored_farmer(farmer)
        with self.transaction() as conn:
            values = _farmer_values(farmer)
            cursor = conn.execute(_FARMER_UPDATE, (*values[1:], farmer.farmer_id))
            if cursor.rowcount != 1:
                raise ValidationError("farmer_id", f"unknown farmer {farmer.farmer_id!r}")

    def delete_farmer(self, farmer_id: str) -> None:
        """Remove the Farmer row only. Ledger records and snapshots keep the identifier."""
        with self.transaction() as conn:
            cursor = conn.execute("DELETE FROM farmers WHERE farmer_id = ?", (farmer_id,))
            if cursor.rowcount != 1:
                raise ValidationError("farmer_id", f"unknown farmer {farmer_id!r}")

    def load_demo_network(self, seed: int, count: int) -> list[Farmer]:
        """Store a simulated Farmer_Network, only when no Farmers are stored.

        The generated Farmers get fresh identifiers from the counter, and each
        name is set to ``Farmer NN`` to match its new identifier ``FNN``. All
        other fields are kept. Raises ``ValidationError("farmers")`` when any
        Farmer is stored and ``ValidationError("count")`` for a count below 10.
        """
        generated = generate_network(seed, count)
        stored: list[Farmer] = []
        with self.transaction() as conn:
            if conn.execute("SELECT COUNT(*) FROM farmers").fetchone()[0] > 0:
                raise ValidationError(
                    "farmers", "a simulated network can only be loaded when no farmers are stored"
                )
            for farmer in generated:
                farmer_id = self._take_farmer_id(conn)
                new = Farmer(
                    farmer_id=farmer_id,
                    name=f"Farmer {farmer_id[1:]}",
                    area_ha=farmer.area_ha,
                    crop=farmer.crop,
                    stage=farmer.stage,
                    soil_moisture=farmer.soil_moisture,
                    position=farmer.position,
                    conveyance_efficiency=farmer.conveyance_efficiency,
                )
                _validate_stored_farmer(new)
                conn.execute(_FARMER_INSERT, _farmer_values(new))
                stored.append(new)
        return stored

    # ---- settings

    def get_daily_settings(self) -> DailySettings:
        """Return the stored Cycle_Config as entered on the Settings page."""
        with self._read() as conn:
            row = conn.execute(_SETTINGS_SELECT).fetchone()
        windows = tuple((int(s), int(e)) for s, e in json.loads(row[5]))
        return DailySettings(
            cycle_days=float(row[0]),
            et0_mm_per_day=float(row[1]),
            available_water=float(row[2]),
            extraction_limit=float(row[3]),
            pump_rate_m3_per_h=float(row[4]),
            daily_windows=windows,
        )

    def get_config(self) -> CycleConfig:
        """Return the stored Cycle_Config with daily windows repeated over the cycle."""
        return config_from_daily(self.get_daily_settings())

    def save_config(self, daily: DailySettings) -> CycleConfig:
        """Validate and store ``daily``; return the expanded Cycle_Config.

        On a ``ValidationError`` the stored settings are unchanged (Req 13.6).
        """
        cfg = config_from_daily(daily)
        windows = normalize_daily_windows(daily.daily_windows)
        with self.transaction() as conn:
            conn.execute(_SETTINGS_UPSERT, _settings_values(daily, windows))
        return cfg

    # ---- cycles and ledger
    # Committed cycles are never deleted, so ``MAX(seq) + 1`` is always the
    # ``seq`` that SQLite's AUTOINCREMENT gives the next row, and cycle
    # identifiers ``C1, C2, ...`` follow ``seq`` without gaps (Req 15.6).
    # Ledger rows are only inserted; triggers reject UPDATE and DELETE (Req 15.5).

    @staticmethod
    def _next_seq(conn: sqlite3.Connection) -> int:
        return int(conn.execute(_NEXT_SEQ).fetchone()[0])

    @staticmethod
    def _seq_of(conn: sqlite3.Connection, cycle_id: str) -> int:
        row = conn.execute(_CYCLE_SEQ, (cycle_id,)).fetchone()
        if row is None:
            raise ValidationError("cycle_id", f"unknown cycle {cycle_id!r}")
        return int(row[0])

    def next_cycle_id(self) -> str:
        """Return the identifier the next committed cycle gets: ``C1`` for an empty store."""
        with self._read() as conn:
            return cycle_id_for(self._next_seq(conn))

    def insert_cycle(
        self,
        cycle_id: str,
        committed_by: str,
        history_boost: float,
        config: CycleConfig,
        farmers: Sequence[Farmer],
        records: Sequence[LedgerRecord],
        committed_at: str | None = None,
    ) -> CycleSnapshot:
        """Store a committed cycle's snapshot and its revision-1 ledger records.

        Both are written in one transaction. ``cycle_id`` must equal
        ``next_cycle_id()`` at the time of the write, which keeps identifiers
        sequential and rejects a second commit of the same plan. There must be
        exactly one record per Farmer, each with this ``cycle_id`` and revision
        1. Any error raises ``ValidationError`` and stores nothing.
        ``committed_at`` defaults to the current UTC time in ISO-8601.
        """
        _validate_cycle_inputs(cycle_id, committed_by, history_boost, config, farmers, records)
        if committed_at is None:
            committed_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        config_json = _config_to_json(config)
        farmers_json = _farmers_to_json(farmers)
        ordered = sorted(records, key=lambda r: (r.revision, r.farmer_id))
        with self.transaction() as conn:
            expected = cycle_id_for(self._next_seq(conn))
            if cycle_id != expected:
                raise ValidationError(
                    "cycle_id", f"the next cycle must be {expected!r}, got {cycle_id!r}"
                )
            cursor = conn.execute(
                _CYCLE_INSERT,
                (cycle_id, committed_at, committed_by, float(history_boost), config_json, farmers_json),
            )
            seq = int(cursor.lastrowid)  # type: ignore[arg-type]
            conn.executemany(_LEDGER_INSERT, [_record_values(r) for r in ordered])
        return CycleSnapshot(
            cycle_id=cycle_id,
            seq=seq,
            committed_at=committed_at,
            committed_by=committed_by,
            history_boost=float(history_boost),
            config=_config_from_json(config_json),
            farmers=_farmers_from_json(farmers_json),
        )

    def list_cycles(self) -> list[CycleSummary]:
        """Return every committed cycle, oldest first, with revision-1 totals."""
        with self._read() as conn:
            rows = conn.execute(_CYCLE_SUMMARIES).fetchall()
        return [
            CycleSummary(
                cycle_id=str(r[0]),
                seq=int(r[1]),
                committed_at=str(r[2]),
                committed_by=str(r[3]),
                farmer_count=int(r[4]),
                total_demand=float(r[5]),
                total_allocated=float(r[6]),
            )
            for r in rows
        ]

    def get_cycle(self, cycle_id: str) -> CycleSnapshot | None:
        """Return the snapshot of a committed cycle, or None when it is unknown."""
        with self._read() as conn:
            row = conn.execute(f"{_CYCLE_SELECT} WHERE cycle_id = ?", (cycle_id,)).fetchone()
        return None if row is None else _snapshot_from_row(row)

    def ledger(
        self, before_cycle: str | None = None, through_cycle: str | None = None
    ) -> AllocationLedger:
        """Build an ``AllocationLedger`` from the stored records, ordered by insertion.

        ``before_cycle`` keeps only cycles committed before that cycle, which is
        the history its plan was computed from. ``through_cycle`` keeps cycles
        up to and including that cycle. Give at most one of them. An unknown
        cycle raises ``ValidationError("cycle_id")``.
        """
        if before_cycle is not None and through_cycle is not None:
            raise ValidationError("cycle_id", "give before_cycle or through_cycle, not both")
        with self._read() as conn:
            if before_cycle is not None:
                limit = self._seq_of(conn, before_cycle)
                rows = conn.execute(f"{_LEDGER_SELECT} WHERE c.seq < ? ORDER BY l.id", (limit,)).fetchall()
            elif through_cycle is not None:
                limit = self._seq_of(conn, through_cycle)
                rows = conn.execute(f"{_LEDGER_SELECT} WHERE c.seq <= ? ORDER BY l.id", (limit,)).fetchall()
            else:
                rows = conn.execute(f"{_LEDGER_SELECT} ORDER BY l.id").fetchall()
        return AllocationLedger([_record_from_row(r) for r in rows])

    def ledger_records(self, cycle_id: str) -> tuple[LedgerRecord, ...]:
        """Return the stored records of one cycle in insertion order (empty when unknown)."""
        with self._read() as conn:
            rows = conn.execute(f"{_LEDGER_SELECT} WHERE l.cycle_id = ? ORDER BY l.id", (cycle_id,)).fetchall()
        return tuple(_record_from_row(r) for r in rows)

    def farmer_records(self, farmer_id: str) -> tuple[LedgerRecord, ...]:
        """Return every stored record of one Farmer in insertion order.

        Records stay after the Farmer is deleted (Req 14.7).
        """
        with self._read() as conn:
            rows = conn.execute(f"{_LEDGER_SELECT} WHERE l.farmer_id = ? ORDER BY l.id", (farmer_id,)).fetchall()
        return tuple(_record_from_row(r) for r in rows)

    # --- users ---------------------------------------------------------------
    # Committee_Member accounts (Req 16.6, 16.11, 16.12). Only password hashes
    # are stored; the plain password never reaches this module.

    def add_user(self, username: str, password_hash: str) -> None:
        """Store a new account. Raises ``ValidationError("username")`` when it exists."""
        if not isinstance(username, str) or not username:
            raise ValidationError("username", "username must not be empty")
        if not isinstance(password_hash, str) or not password_hash:
            raise ValidationError("password", "password hash must not be empty")
        created_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        try:
            with self.transaction() as conn:
                conn.execute(
                    "INSERT INTO users (username, password_hash, created_at) VALUES (?, ?, ?)",
                    (username, password_hash, created_at),
                )
        except sqlite3.IntegrityError:
            raise ValidationError("username", f"user {username!r} already exists") from None

    def get_password_hash(self, username: str) -> str | None:
        """Return the stored password hash of ``username``, or None when unknown."""
        with self._read() as conn:
            row = conn.execute(
                "SELECT password_hash FROM users WHERE username = ?", (username,)
            ).fetchone()
        return None if row is None else str(row[0])

    # --- end users -----------------------------------------------------------
