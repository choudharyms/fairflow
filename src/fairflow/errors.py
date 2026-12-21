"""Error types raised by FairFlow components."""

from __future__ import annotations


class FairFlowError(Exception):
    """Base class for all FairFlow errors."""


class ValidationError(FairFlowError, ValueError):
    """An input failed validation. ``field`` names the offending field or value."""

    def __init__(self, field: str, message: str) -> None:
        self.field = field
        self.message = message
        super().__init__(f"{field}: {message}")


class LedgerFormatError(FairFlowError):
    """A ledger file is corrupt, truncated, or has an unsupported version."""


class ComparisonError(FairFlowError):
    """Two results cannot be compared, for example because their Farmer sets differ."""
