"""STRATA: a small content-addressed snapshot store for directories.

Public API::

    from strata import SnapshotStore, StoreConfig

    store = SnapshotStore(StoreConfig("/path/to/store"))
    first = store.snapshot("/path/to/source", label="v1")
    report = store.diff(first, store.snapshot("/path/to/source", label="v2"))
    store.restore(first, "/path/to/restore")
    store.gc()
    assert store.verify()["ok"]
"""

from __future__ import annotations

from .config import StoreConfig
from .errors import CorruptStoreError, RestoreError, SnapshotError, StrataError
from .store import SnapshotStore

__all__ = [
    "CorruptStoreError",
    "RestoreError",
    "SnapshotError",
    "SnapshotStore",
    "StoreConfig",
    "StrataError",
]
