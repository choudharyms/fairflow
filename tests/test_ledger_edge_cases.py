"""Example tests for Allocation_Ledger edge cases (task 6.5, Req 5.5, 5.9)."""
from __future__ import annotations

import json

import pytest

from fairflow.allocator import FarmerAllocation
from fairflow.errors import FairFlowError, LedgerFormatError
from fairflow.ledger import AllocationLedger


def fa(fid: str, demand: float, total: float) -> FarmerAllocation:
    essential = demand / 2
    t1 = min(total, essential)
    return FarmerAllocation(fid, demand, essential, 1.0, t1, total - t1, total)


@pytest.fixture
def ledger() -> AllocationLedger:
    led = AllocationLedger()
    led.append_revision("c1", 1, [fa("F01", 100, 40), fa("F02", 100, 90)])
    led.append_revision("c2", 1, [fa("F01", 100, 30), fa("F02", 100, 80)])
    return led


# ---------------------------------------------------------------- Req 5.5


def test_farmer_without_records_scores_zero(ledger):
    scores = ledger.under_service_scores(["F01", "F02", "F99"])
    assert scores["F99"] == 0.0
    # The Farmers with records are unaffected by the unknown Farmer.
    assert scores["F01"] > 0.0
    assert scores["F02"] == 0.0


def test_farmer_without_records_does_not_change_network_mean(ledger):
    with_unknown = ledger.under_service_scores(["F01", "F02", "F99"])
    without = ledger.under_service_scores(["F01", "F02"])
    assert with_unknown["F01"] == without["F01"]
    assert with_unknown["F02"] == without["F02"]


# ---------------------------------------------------------------- Req 5.9


def _valid_payload(ledger: AllocationLedger, tmp_path) -> str:
    path = tmp_path / "valid.json"
    ledger.save(path)
    return path.read_text(encoding="utf-8")


BAD_CONTENTS = {
    "corrupt": "this is not json {{{",
    "empty": "",
    "wrong_version": json.dumps({"version": 2, "records": []}),
    "missing_version": json.dumps({"records": []}),
    "bool_version": json.dumps({"version": True, "records": []}),
    "top_level_list": json.dumps([{"version": 1, "records": []}]),
    "missing_records": json.dumps({"version": 1}),
    "records_not_list": json.dumps({"version": 1, "records": {"a": 1}}),
    "record_missing_field": json.dumps(
        {"version": 1, "records": [{"cycle_id": "c1", "revision": 1, "farmer_id": "F01"}]}
    ),
}


@pytest.mark.parametrize("name", sorted(BAD_CONTENTS))
def test_bad_file_raises_and_leaves_ledger_unchanged(name, ledger, tmp_path):
    path = tmp_path / f"{name}.json"
    path.write_text(BAD_CONTENTS[name], encoding="utf-8")
    before = ledger.records()

    with pytest.raises(LedgerFormatError):
        AllocationLedger.load(path)

    assert ledger.records() == before
    assert ledger.under_service_scores(["F01", "F02"]) == AllocationLedger(
        before
    ).under_service_scores(["F01", "F02"])


def test_truncated_file_raises_and_leaves_ledger_unchanged(ledger, tmp_path):
    text = _valid_payload(ledger, tmp_path)
    before = ledger.records()
    for cut in (1, len(text) // 2, len(text) - 2):
        path = tmp_path / f"truncated_{cut}.json"
        path.write_text(text[:cut], encoding="utf-8")
        with pytest.raises(LedgerFormatError):
            AllocationLedger.load(path)
    assert ledger.records() == before


def test_unsupported_version_from_saved_file(ledger, tmp_path):
    payload = json.loads(_valid_payload(ledger, tmp_path))
    payload["version"] = 99
    path = tmp_path / "v99.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    before = ledger.records()

    with pytest.raises(LedgerFormatError, match="version"):
        AllocationLedger.load(path)
    assert ledger.records() == before


def test_failed_load_does_not_modify_the_file_or_a_good_saved_ledger(ledger, tmp_path):
    good = tmp_path / "good.json"
    ledger.save(good)
    good_text = good.read_text(encoding="utf-8")
    bad = tmp_path / "bad.json"
    bad.write_text("{", encoding="utf-8")

    with pytest.raises(LedgerFormatError):
        AllocationLedger.load(bad)

    assert bad.read_text(encoding="utf-8") == "{"
    assert good.read_text(encoding="utf-8") == good_text
    assert AllocationLedger.load(good).records() == ledger.records()


def test_missing_file_raises_ledger_format_error(tmp_path):
    with pytest.raises(LedgerFormatError):
        AllocationLedger.load(tmp_path / "does_not_exist.json")


def test_ledger_format_error_is_a_fairflow_error():
    assert issubclass(LedgerFormatError, FairFlowError)
