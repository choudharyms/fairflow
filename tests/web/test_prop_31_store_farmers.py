# Feature: fairflow-irrigation-fairness, Property 31: Stored Farmers round trip
"""Property 31: Stored Farmers round trip.

For any valid Farmer fields, adding them to the Data_Store and reading the
Farmer back gives equal fields under a new identifier, and editing a stored
Farmer with any other valid fields replaces every field except the
identifier. Closing and reopening the Data_Store gives the same Farmers.

**Validates: Requirements 14.1, 14.2, 15.3**
"""

from __future__ import annotations

import dataclasses
import tempfile
from pathlib import Path

from hypothesis import given
from hypothesis import strategies as st

from fairflow.web.store import Store
from fairflow.web.types import FarmerFields
from strategies import farmers

# Names as the Farmer form produces them: stripped, non-blank, at most 100
# characters. Surrogates cannot be encoded as UTF-8, so they are excluded.
names = (
    st.text(alphabet=st.characters(exclude_categories=("Cs",)), min_size=1, max_size=100)
    .map(str.strip)
    .filter(bool)
)


@st.composite
def farmer_fields(draw) -> FarmerFields:
    """Valid FarmerFields derived from a generated valid Farmer."""
    farmer = draw(farmers())
    return FarmerFields(
        name=draw(names),
        area_ha=farmer.area_ha,
        crop=farmer.crop,
        stage=farmer.stage,
        soil_moisture=farmer.soil_moisture,
        position=farmer.position,
        conveyance_efficiency=farmer.conveyance_efficiency,
    )


def fields_of(farmer) -> FarmerFields:
    return FarmerFields(
        name=farmer.name,
        area_ha=farmer.area_ha,
        crop=farmer.crop,
        stage=farmer.stage,
        soil_moisture=farmer.soil_moisture,
        position=farmer.position,
        conveyance_efficiency=farmer.conveyance_efficiency,
    )


@given(
    added=st.lists(farmer_fields(), min_size=1, max_size=3),
    edit_index=st.integers(min_value=0, max_value=2),
    edit=farmer_fields(),
)
def test_stored_farmers_round_trip(added: list[FarmerFields], edit_index: int, edit: FarmerFields) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        db_path = Path(tmp) / "fairflow.db"
        store = Store(db_path)

        # Add: each Farmer gets a new identifier and reads back with equal fields.
        stored = []
        for fields in added:
            farmer = store.add_farmer(fields)
            assert farmer.farmer_id not in {f.farmer_id for f in stored}
            assert fields_of(farmer) == fields
            read_back = store.get_farmer(farmer.farmer_id)
            assert read_back == farmer
            stored.append(farmer)
        assert store.list_farmers() == sorted(stored, key=lambda f: f.farmer_id)

        # Edit: every field except the identifier is replaced; others are untouched.
        target = stored[edit_index % len(stored)]
        edited = dataclasses.replace(
            target,
            **{k: getattr(edit, k) for k in FarmerFields.__dataclass_fields__},
        )
        store.update_farmer(edited)
        after_edit = store.get_farmer(target.farmer_id)
        assert after_edit is not None
        assert after_edit.farmer_id == target.farmer_id
        assert fields_of(after_edit) == edit
        expected = sorted(
            (edited if f.farmer_id == target.farmer_id else f for f in stored),
            key=lambda f: f.farmer_id,
        )
        assert store.list_farmers() == expected

        # Reopen: a new Store on the same file gives the same Farmers.
        del store
        reopened = Store(db_path)
        assert reopened.list_farmers() == expected
