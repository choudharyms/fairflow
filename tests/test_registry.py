"""Example tests for the Farm_Registry (Req 2.1-2.7)."""

import dataclasses

import pytest
from hypothesis import given

from fairflow.catalog import STAGES
from fairflow.errors import ValidationError
from fairflow.models import Farmer
from fairflow.registry import FarmRegistry, validate_farmer
from strategies import farmers


def make_farmer(**overrides) -> Farmer:
    base = Farmer(
        farmer_id="F01",
        name="Asha",
        area_ha=1.5,
        crop="wheat",
        stage="initial",
        soil_moisture=0.3,
        position=0.5,
        conveyance_efficiency=0.8,
    )
    return dataclasses.replace(base, **overrides)


def test_add_get_and_all_store_every_field():
    reg = FarmRegistry()
    b = make_farmer(farmer_id="F02", name="Bala")
    a = make_farmer()
    reg.add(b)
    reg.add(a)
    assert reg.get("F01") == a
    assert reg.get("F01").name == "Asha"
    assert [f.farmer_id for f in reg.all()] == ["F01", "F02"]


def test_boundary_values_are_valid():
    validate_farmer(make_farmer(position=0.0, soil_moisture=0.0, conveyance_efficiency=1.0))
    validate_farmer(make_farmer(position=1.0, soil_moisture=1.0, conveyance_efficiency=1e-9))


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("area_ha", 0.0),
        ("area_ha", -1.0),
        ("area_ha", float("nan")),
        ("position", -0.01),
        ("position", 1.01),
        ("soil_moisture", -0.1),
        ("soil_moisture", 1.5),
        ("conveyance_efficiency", 0.0),
        ("conveyance_efficiency", 1.01),
        ("conveyance_efficiency", float("nan")),
    ],
)
def test_invalid_numeric_field_is_named_and_registry_unchanged(field, value):
    reg = FarmRegistry()
    with pytest.raises(ValidationError) as exc:
        reg.add(make_farmer(**{field: value}))
    assert exc.value.field == field
    assert reg.all() == []


@pytest.mark.parametrize(("field", "value"), [("crop", "rice"), ("stage", "harvest")])
def test_unknown_crop_or_stage_names_the_value(field, value):
    with pytest.raises(ValidationError) as exc:
        validate_farmer(make_farmer(**{field: value}))
    assert exc.value.field == field
    assert value in str(exc.value)


def test_duplicate_identifier_rejected_and_existing_unchanged():
    reg = FarmRegistry()
    original = make_farmer()
    reg.add(original)
    with pytest.raises(ValidationError) as exc:
        reg.add(make_farmer(name="Impostor", area_ha=9.0))
    assert exc.value.field == "farmer_id"
    assert reg.get("F01") == original
    assert len(reg.all()) == 1


def test_get_unknown_farmer_raises():
    with pytest.raises(ValidationError) as exc:
        FarmRegistry().get("F99")
    assert exc.value.field == "farmer_id"


def test_advance_stage_moves_to_next_stage_only():
    reg = FarmRegistry()
    original = make_farmer(stage="development")
    reg.add(original)
    updated = reg.advance_stage("F01")
    assert updated == dataclasses.replace(original, stage="mid_season")
    assert reg.get("F01") == updated


def test_advance_through_all_stages_then_error_at_final():
    reg = FarmRegistry()
    reg.add(make_farmer())
    for expected in STAGES[1:]:
        assert reg.advance_stage("F01").stage == expected
    final = reg.get("F01")
    with pytest.raises(ValidationError) as exc:
        reg.advance_stage("F01")
    assert exc.value.field == "stage"
    assert reg.get("F01") == final


@given(farmers())
def test_generated_valid_farmers_are_accepted(farmer):
    reg = FarmRegistry()
    reg.add(farmer)
    assert reg.get(farmer.farmer_id) == farmer
