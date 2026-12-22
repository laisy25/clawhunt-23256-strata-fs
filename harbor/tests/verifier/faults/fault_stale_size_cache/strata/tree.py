"""Directory tree scanning for STRATA snapshots (reference implementation).

The reference scanner makes a single ``os.scandir`` pass over the source tree:
each entry is classified from one ``lstat``-equivalent ``DirEntry.stat`` call,
names are validated on the fly and sorting happens once at the end.
"""

from __future__ import annotations

import os
import stat
from typing import Any

from .errors import SnapshotError


def _unsupported_name(name: str) -> bool:
    return "\\" in name or name in (".", "..")


def scan_tree(source: str | os.PathLike[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """Return ``(dirs, entries)`` for every supported item below ``source``."""
    root = os.fspath(source)
    dirs: list[str] = []
    entries: list[dict[str, Any]] = []
    _walk(root, "", dirs, entries)
    dirs.sort()
    entries.sort(key=lambda entry: entry["path"])
    return dirs, entries


def _walk(root: str, prefix: str, dirs: list[str], entries: list[dict[str, Any]]) -> None:
    directory = root if not prefix else os.path.join(root, *prefix.split("/"))
    try:
        with os.scandir(directory) as iterator:
            items = list(iterator)
    except OSError as exc:
        raise SnapshotError(f"cannot list {directory!r}: {exc}") from exc
    for item in items:
        name = item.name
        if _unsupported_name(name):
            raise SnapshotError(f"unsupported file name: {name!r}")
        relative = f"{prefix}/{name}" if prefix else name
        try:
            info = item.stat(follow_symlinks=False)
        except OSError as exc:
            raise SnapshotError(f"cannot stat {item.path!r}: {exc}") from exc
        if stat.S_ISLNK(info.st_mode):
            try:
                target = os.readlink(item.path)
            except OSError as exc:
                raise SnapshotError(f"cannot read symlink {item.path!r}: {exc}") from exc
            entries.append({"path": relative, "kind": "symlink", "target": target})
        elif stat.S_ISDIR(info.st_mode):
            dirs.append(relative)
            _walk(root, relative, dirs, entries)
        elif stat.S_ISREG(info.st_mode):
            entries.append(
                {
                    "path": relative,
                    "kind": "file",
                    "mode": stat.S_IMODE(info.st_mode),
                    "size": info.st_size,
                    "mtime_ns": info.st_mtime_ns,
                    "blob": "",
                }
            )
        else:
            raise SnapshotError(f"unsupported file type: {relative}")
