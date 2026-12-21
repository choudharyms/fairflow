"""Allocation_Ledger: append-only history of allocation records.

Every completed allocation (and every Outage revision) appends one
``LedgerRecord`` per Farmer. Records are never modified or removed. The ledger
feeds the Under_Service_Score back into the Allocation_Engine of later cycles.

Under_Service_Score (Req 5.4, 5.5): take the latest revision of each of the
last ``window`` cycles, in the order the cycles were first appended. For each
Farmer with records in those revisions compute the mean Satisfaction_Ratio.
``network_mean`` is the mean of those per-Farmer means, and
``score = clamp(network_mean - mean_sat, 0, 1)``. Farmers without records score 0.

Ledger files are JSON: ``{"version": 1, "records": [{...}, ...]}``.
"""
from __future__ import annotations

import json
import math
import os
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Protocol, Sequence

from fairflow.errors import LedgerFormatError, ValidationError

LEDGER_FORMAT_VERSION = 1
DEFAULT_WINDOW = 5

_RECORD_FIELDS = (
    "cycle_id",
    "revision",
    "farmer_id",
    "demand",
    "essential",
    "allocated",
    "satisfaction",
)
_FLOAT_FIELDS = ("demand", "essential", "allocated", "satisfaction")


class AllocationLike(Protocol):
    """Anything with the fields the ledger records, such as ``FarmerAllocation``."""

    farmer_id: str
    demand: float
    essential: float
    total: float


@dataclass(frozen=True)
class LedgerRecord:
    cycle_id: str
    revision: int
    farmer_id: str
    demand: float
    essential: float
    allocated: float
    satisfaction: float


def satisfaction_ratio(allocated: float, demand: float) -> float:
    """Allocated over demand, clamped to 0..1, and 1 when demand is zero (Req 5.3)."""
    if demand <= 0:
        return 1.0
    return min(1.0, max(0.0, allocated / demand))


def _clamp01(value: float) -> float:
    return min(1.0, max(0.0, value))


def _check_volume(field: str, value: Any) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) or value < 0:
        raise ValidationError(field, f"must be a finite number >= 0, got {value!r}")
    return float(value)


class AllocationLedger:
    """Append-only store of ``LedgerRecord`` values."""

    def __init__(self, records: Sequence[LedgerRecord] = ()) -> None:
        self._records: list[LedgerRecord] = list(records)

    # ------------------------------------------------------------------ writing

    def append_revision(
        self, cycle_id: str, revision: int, allocations: Sequence[AllocationLike]
    ) -> None:
        """Append one record per Farmer for ``(cycle_id, revision)``.

        All inputs are validated before anything is appended, so a failed call
        leaves the ledger unchanged. A ``(cycle_id, revision)`` pair may only be
        appended once.
        """
        if not isinstance(cycle_id, str) or not cycle_id:
            raise ValidationError("cycle_id", f"must be a non-empty string, got {cycle_id!r}")
        if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
            raise ValidationError("revision", f"must be an integer >= 1, got {revision!r}")
        if any(r.cycle_id == cycle_id and r.revision == revision for r in self._records):
            raise ValidationError(
                "revision", f"revision {revision} of cycle {cycle_id!r} is already recorded"
            )

        new_records: list[LedgerRecord] = []
        seen: set[str] = set()
        for a in allocations:
            if a.farmer_id in seen:
                raise ValidationError("farmer_id", f"duplicate farmer identifier {a.farmer_id!r}")
            seen.add(a.farmer_id)
            demand = _check_volume("demand", a.demand)
            essential = _check_volume("essential", a.essential)
            allocated = _check_volume("allocated", a.total)
            new_records.append(
                LedgerRecord(
                    cycle_id=cycle_id,
                    revision=revision,
                    farmer_id=a.farmer_id,
                    demand=demand,
                    essential=essential,
                    allocated=allocated,
                    satisfaction=satisfaction_ratio(allocated, demand),
                )
            )
        new_records.sort(key=lambda r: r.farmer_id)
        self._records.extend(new_records)

    # ------------------------------------------------------------------ reading

    def records(self) -> tuple[LedgerRecord, ...]:
        """All records in insertion order, as an immutable tuple."""
        return tuple(self._records)

    def cycle_ids(self) -> tuple[str, ...]:
        """Distinct cycle identifiers in the order they were first appended."""
        return tuple(dict.fromkeys(r.cycle_id for r in self._records))

    def _latest_revisions(self, window: int) -> list[list[LedgerRecord]]:
        """Records of the latest revision of each of the last ``window`` cycles."""
        recent = self.cycle_ids()[-window:]
        latest: dict[str, int] = {}
        for r in self._records:
            if r.cycle_id in recent and r.revision > latest.get(r.cycle_id, 0):
                latest[r.cycle_id] = r.revision
        return [
            [r for r in self._records if r.cycle_id == cid and r.revision == latest[cid]]
            for cid in recent
        ]

    def under_service_scores(
        self, farmer_ids: Sequence[str], window: int = DEFAULT_WINDOW
    ) -> dict[str, float]:
        """Under_Service_Score in 0..1 for each requested Farmer (Req 5.4, 5.5)."""
        if isinstance(window, bool) or not isinstance(window, int) or window < 1:
            raise ValidationError("window", f"must be an integer >= 1, got {window!r}")

        sats: dict[str, list[float]] = {}
        for cycle_records in self._latest_revisions(window):
            for r in cycle_records:
                sats.setdefault(r.farmer_id, []).append(r.satisfaction)

        if not sats:
            return {fid: 0.0 for fid in farmer_ids}

        mean_sat = {fid: math.fsum(v) / len(v) for fid, v in sats.items()}
        network_mean = math.fsum(mean_sat.values()) / len(mean_sat)
        return {
            fid: _clamp01(network_mean - mean_sat[fid]) if fid in mean_sat else 0.0
            for fid in farmer_ids
        }

    def fork(self) -> "AllocationLedger":
        """An independent copy, used for what-if scenarios."""
        return AllocationLedger(self._records)

    # ------------------------------------------------------------------ persistence

    def save(self, path: Path | str) -> None:
        """Write the ledger as JSON. The file is replaced atomically."""
        path = Path(path)
        payload = {
            "version": LEDGER_FORMAT_VERSION,
            "records": [asdict(r) for r in self._records],
        }
        fd, tmp = tempfile.mkstemp(dir=path.parent or Path("."), prefix=path.name, suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(payload, fh, indent=1)
            os.replace(tmp, path)
        except BaseException:
            if os.path.exists(tmp):
                os.remove(tmp)
            raise

    @classmethod
    def load(cls, path: Path | str) -> "AllocationLedger":
        """Read a ledger file. Raises ``LedgerFormatError`` if it is unreadable,
        corrupt, truncated, or has an unsupported version."""
        try:
            text = Path(path).read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError) as exc:
            raise LedgerFormatError(f"cannot read ledger file {path}: {exc}") from exc
        try:
            payload = json.loads(text)
        except json.JSONDecodeError as exc:
            raise LedgerFormatError(f"ledger file {path} is not valid JSON: {exc}") from exc

        if not isinstance(payload, dict):
            raise LedgerFormatError("ledger file must contain a JSON object")
        version = payload.get("version")
        if isinstance(version, bool) or version != LEDGER_FORMAT_VERSION:
            raise LedgerFormatError(f"unsupported ledger version {version!r}")
        raw_records = payload.get("records")
        if not isinstance(raw_records, list):
            raise LedgerFormatError("ledger 'records' must be a list")

        return cls([_parse_record(i, raw) for i, raw in enumerate(raw_records)])


def _parse_record(index: int, raw: Any) -> LedgerRecord:
    if not isinstance(raw, dict) or set(raw) != set(_RECORD_FIELDS):
        raise LedgerFormatError(f"record {index} must have exactly the fields {_RECORD_FIELDS}")
    for key in ("cycle_id", "farmer_id"):
        if not isinstance(raw[key], str):
            raise LedgerFormatError(f"record {index}: {key} must be a string")
    revision = raw["revision"]
    if isinstance(revision, bool) or not isinstance(revision, int) or revision < 1:
        raise LedgerFormatError(f"record {index}: revision must be an integer >= 1")
    values: dict[str, float] = {}
    for key in _FLOAT_FIELDS:
        v = raw[key]
        if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or v < 0:
            raise LedgerFormatError(f"record {index}: {key} must be a finite number >= 0")
        values[key] = float(v)
    if values["satisfaction"] > 1:
        raise LedgerFormatError(f"record {index}: satisfaction must be at most 1")
    return LedgerRecord(
        cycle_id=raw["cycle_id"],
        revision=revision,
        farmer_id=raw["farmer_id"],
        **values,
    )
