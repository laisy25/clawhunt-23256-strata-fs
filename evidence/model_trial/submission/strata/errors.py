"""Exception hierarchy for the STRATA snapshot store."""

from __future__ import annotations


class StrataError(Exception):
    """Base class for every error raised by the STRATA package."""


class SnapshotError(StrataError):
    """Raised when a snapshot cannot be taken from the requested source."""


class RestoreError(StrataError):
    """Raised when a snapshot cannot be restored to the requested target."""


class CorruptStoreError(StrataError):
    """Raised when a store file, manifest or object is missing or inconsistent."""
