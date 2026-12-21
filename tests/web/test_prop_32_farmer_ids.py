# Feature: fairflow-irrigation-fairness, Property 32: Farmer identifiers are never reused
"""Property 32: every identifier the Data_Store assigns differs from every
identifier it assigned before, including deleted ones.

**Validates: Requirements 14.6**
"""

from __future__ import annotations

import re
import tempfile
from pathlib import Path

import pytest
from hypothesis import given
from hypothesis import strategies as st

from fairflow.errors import ValidationError
from fairflow.web.store import Store
from fairflow.web.types import FarmerFields

FIELDS = FarmerFields(
    name="Asha",
    area_ha=1.5,
    crop="wheat",
    stage="mid_season",
    soil_moisture=0.3,
    position=0.8,
    conveyance_efficiency=0.75,
)
ID_PATTERN = re.compile(r"F\d{2,}")
DEMO_COUNT = 10

operations = st.lists(
    st.one_of(
        st.just(("add",)),
        st.integers(0, 20).map(lambda i: ("delete", i)),
        st.just(("reopen",)),
        st.just(("demo",)),
    ),
    max_size=15,
)


@given(ops=operations)
def test_farmer_ids_are_never_reused(ops: list[tuple]) -> None:
    with tempfile.TemporaryDirectory() as tmp:
        path = Path(tmp) / "store.db"
        store = Store(path)
        assigned: list[str] = []

        for op in ops:
            if op[0] == "add":
                assigned.append(store.add_farmer(FIELDS).farmer_id)
            elif op[0] == "delete":
                current = store.list_farmers()
                if current:
                    store.delete_farmer(current[op[1] % len(current)].farmer_id)
            elif op[0] == "reopen":
                store = Store(path)
            else:  # demo
                if store.list_farmers():
                    with pytest.raises(ValidationError):
                        store.load_demo_network(seed=1, count=DEMO_COUNT)
                else:
                    assigned.extend(f.farmer_id for f in store.load_demo_network(seed=1, count=DEMO_COUNT))

        assert len(assigned) == len(set(assigned)), f"identifier reused: {assigned}"
        for farmer_id in assigned:
            assert ID_PATTERN.fullmatch(farmer_id), farmer_id
        # Identifiers come from a counter, so they are F01, F02, ... in order.
        assert assigned == [f"F{n:02d}" for n in range(1, len(assigned) + 1)]
        # Every stored farmer carries an identifier the store assigned in this run.
        assert {f.farmer_id for f in store.list_farmers()} <= set(assigned)
