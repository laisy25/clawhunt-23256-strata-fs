"""Directory tree scanning for STRATA snapshots.

``scan_tree`` is the only part of the package that touches the *source* tree.
It returns directory paths (relative, POSIX style, sorted) and leaf entries for
regular files and symbolic links.  Symbols links are recorded verbatim and are
never followed, so symlink cycles cannot make a scan diverge.
"""

from __future__ import annotations

import os
import stat
from typing import Any

from .errors import SnapshotError


def _unsupported_name(name: str) -> bool:
    return "\\" in name or name in (".", "..")


def scan_tree(source: str | os.PathLike[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """Return ``(dirs, entries)`` for every supported item below ``source``.

    File entries carry a placeholder ``blob`` value; the store fills in the
    SHA-256 digest of the content before it derives the snapshot id.
    """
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
        names = sorted(os.listdir(directory))
    except OSError as exc:
        raise SnapshotError(f"cannot list {directory!r}: {exc}") from exc
    for name in names:
        if _unsupported_name(name):
            raise SnapshotError(f"unsupported file name: {name!r}")
        relative = f"{prefix}/{name}" if prefix else name
        full = os.path.join(directory, name)
        try:
            info = os.lstat(full)
        except OSError as exc:
            raise SnapshotError(f"cannot stat {full!r}: {exc}") from exc
        if stat.S_ISLNK(info.st_mode):
            try:
                target = os.readlink(full)
            except OSError as exc:
                raise SnapshotError(f"cannot read symlink {full!r}: {exc}") from exc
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
