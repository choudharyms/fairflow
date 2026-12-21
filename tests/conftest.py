"""Shared pytest configuration.

Registers the FairFlow Hypothesis profile: at least 100 examples per property
(Req 12.5) and failure reproduction blobs (Req 12.6).
"""

from hypothesis import settings

settings.register_profile(
    "fairflow",
    max_examples=200,
    deadline=None,
    print_blob=True,
)
settings.load_profile("fairflow")
