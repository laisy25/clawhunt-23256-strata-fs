"""Directory tree scanning for STRATA snapshots.

``scan_tree`` is the only part of the package that touches the *source* tree.
It returns directory paths (relative, POSIX style, sorted) and leaf entries for
regular files and symbolic links.  Symbolic links are recorded verbatim and are
never followed, so symlink cycles cannot make a scan diverge.

The walk is iterative and uses ``os.scandir`` so that each directory entry is
inspected once; ordering is established by sorting the collected paths at the
end instead of sorting every directory listing.
"""

from __future__ import annotations

import os
import stat
from typing import Any

from .errors import SnapshotError


def _unsupported_name(name: str) -> bool:
    return "\\" in name or name in (".", "..")


def _readlink(path: str) -> str:
    try:
        return os.readlink(path)
    except OSError as exc:
        raise SnapshotError(f"cannot read symlink {path!r}: {exc}") from exc


def scan_tree(source: str | os.PathLike[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """Return ``(dirs, entries)`` for every supported item below ``source``.

    File entries carry a placeholder ``blob`` value; the store fills in the
    SHA-256 digest of the content before it derives the snapshot id.
    """
    root = os.fspath(source)
    dirs: list[str] = []
    entries: list[dict[str, Any]] = []
    pending: list[tuple[str, str]] = [("", root)]
    while pending:
        prefix, directory = pending.pop()
        _scan_directory(directory, prefix, dirs, entries, pending)
    dirs.sort()
    entries.sort(key=lambda entry: entry["path"])
    return dirs, entries


def _scan_directory(
    directory: str,
    prefix: str,
    dirs: list[str],
    entries: list[dict[str, Any]],
    pending: list[tuple[str, str]],
) -> None:
    """Scan one directory, appending its items and descending via ``pending``."""
    try:
        with os.scandir(directory) as iterator:
            for item in iterator:
                _visit(item, prefix, dirs, entries, pending)
    except OSError as exc:
        raise SnapshotError(f"cannot list {directory!r}: {exc}") from exc


def _visit(
    item: os.DirEntry[str],
    prefix: str,
    dirs: list[str],
    entries: list[dict[str, Any]],
    pending: list[tuple[str, str]],
) -> None:
    """Classify one directory entry and record it on the scan results."""
    name = item.name
    if _unsupported_name(name):
        raise SnapshotError(f"unsupported file name: {name!r}")
    relative = f"{prefix}/{name}" if prefix else name
    full = item.path
    try:
        info = item.stat(follow_symlinks=False)
    except OSError as exc:
        raise SnapshotError(f"cannot stat {full!r}: {exc}") from exc
    mode = info.st_mode
    if stat.S_ISLNK(mode):
        entries.append({"path": relative, "kind": "symlink", "target": _readlink(full)})
    elif stat.S_ISDIR(mode):
        dirs.append(relative)
        pending.append((relative, full))
    elif stat.S_ISREG(mode):
        entries.append(
            {
                "path": relative,
                "kind": "file",
                "mode": stat.S_IMODE(mode),
                "size": info.st_size,
                "mtime_ns": info.st_mtime_ns,
                "blob": "",
            }
        )
    else:
        raise SnapshotError(f"unsupported file type: {relative}")
