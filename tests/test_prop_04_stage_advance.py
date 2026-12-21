# Feature: fairflow-irrigation-fairness, Property 4: Advancing a stage changes only the stage
"""Property 4: advancing a Growth_Stage changes only the stage.

**Validates: Requirements 2.6**
"""

from __future__ import annotations

import dataclasses

from hypothesis import given
from hypothesis import strategies as st

from fairflow.catalog import STAGES
from fairflow.registry import FarmRegistry
from strategies import farmers

# Any valid Farmer, with its stage replaced by a non-final stage.
non_final_farmers = st.builds(
    lambda farmer, stage: dataclasses.replace(farmer, stage=stage),
    farmers(),
    st.sampled_from(STAGES[:-1]),
)


@given(farmer=non_final_farmers)
def test_advance_stage_changes_only_the_stage(farmer):
    registry = FarmRegistry()
    registry.add(farmer)

    advanced = registry.advance_stage(farmer.farmer_id)

    assert advanced.stage == STAGES[STAGES.index(farmer.stage) + 1]
    assert dataclasses.replace(advanced, stage=farmer.stage) == farmer
    assert registry.get(farmer.farmer_id) == advanced
