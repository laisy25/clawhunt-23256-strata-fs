"""Store configuration for the STRATA snapshot store."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class StoreConfig:
    """Immutable settings that locate a STRATA store on disk.

    Parameters
    ----------
    root:
        Directory that holds the store (``strata.json``, ``objects/``,
        ``snapshots/``, ``tmp/``).  It is created on demand when a store is
        opened; an optional private ``index/`` directory may also live there.
    """

    root: Path

    def __post_init__(self) -> None:
        if isinstance(self.root, str):
            if not self.root.strip():
                raise ValueError("root must not be empty")
        elif not isinstance(self.root, Path):
            raise TypeError("root must be a str or pathlib.Path")
        object.__setattr__(self, "root", Path(self.root))
