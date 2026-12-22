"""Executable reference helpers for the STRATA specification contract.

These helpers walk real directories and compute canonical manifests, snapshot
ids, diffs and tree states directly from the filesystem; they never import
``strata``.  Use them to cross-check an optimised implementation against the
contract in ``docs/SPEC.md``.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
from pathlib import Path
from typing import Any, Mapping

FILE_KEYS = ("path", "kind", "mode", "size", "mtime_ns", "blob")
SYMLINK_KEYS = ("path", "kind", "target")


def canonical_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical subset of one manifest entry."""
    keys = FILE_KEYS if entry["kind"] == "file" else SYMLINK_KEYS
    return {key: entry[key] for key in keys}


def canonical_payload(dirs: list[str], entries: list[Mapping[str, Any]]) -> bytes:
    """Return the exact bytes hashed to derive a snapshot id."""
    document = {
        "version": 1,
        "dirs": list(dirs),
        "entries": [canonical_entry(entry) for entry in entries],
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def snapshot_id(dirs: list[str], entries: list[Mapping[str, Any]]) -> str:
    """Return the content-derived snapshot id for a canonical tree."""
    return hashlib.sha256(canonical_payload(dirs, entries)).hexdigest()


def _hash_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def scan_tree(root: str | os.PathLike[str]) -> tuple[list[str], list[dict[str, Any]]]:
    """Walk ``root`` and return ``(dirs, entries)`` exactly as the spec defines."""
    base = Path(root)
    dirs: list[str] = []
    entries: list[dict[str, Any]] = []

    def walk(directory: Path, prefix: str) -> None:
        for name in sorted(os.listdir(directory)):
            full = directory / name
            relative = f"{prefix}/{name}" if prefix else name
            info = os.lstat(full)
            if stat.S_ISLNK(info.st_mode):
                entries.append({"path": relative, "kind": "symlink", "target": os.readlink(full)})
            elif stat.S_ISDIR(info.st_mode):
                dirs.append(relative)
                walk(full, relative)
            elif stat.S_ISREG(info.st_mode):
                entries.append(
                    {
                        "path": relative,
                        "kind": "file",
                        "mode": stat.S_IMODE(info.st_mode),
                        "size": info.st_size,
                        "mtime_ns": info.st_mtime_ns,
                        "blob": _hash_file(full),
                    }
                )
            else:
                raise ValueError(f"unsupported file type: {relative}")

    walk(base, "")
    dirs.sort()
    entries.sort(key=lambda entry: entry["path"])
    return dirs, entries


def scan_state(root: str | os.PathLike[str]) -> dict[str, Any]:
    """Return ``dirs``, ``entries`` and the derived ``id`` for a real tree."""
    dirs, entries = scan_tree(root)
    return {"dirs": dirs, "entries": entries, "id": snapshot_id(dirs, entries)}


def tree_maps(dirs: list[str], entries: list[Mapping[str, Any]]) -> dict[str, Any]:
    """Return comparable sets: directory set and leaf-state mapping."""
    leaves: dict[str, tuple[Any, ...]] = {}
    for entry in entries:
        if entry["kind"] == "file":
            leaves[entry["path"]] = (
                "file",
                entry["blob"],
                entry["mode"],
                entry["size"],
                entry["mtime_ns"],
            )
        else:
            leaves[entry["path"]] = ("symlink", entry["target"])
    return {"dirs": set(dirs), "leaves": leaves}


def diff_maps(before: Mapping[str, Any], after: Mapping[str, Any]) -> dict[str, list[str]]:
    """Compute the spec diff from two ``tree_maps`` results."""
    left = before["leaves"]
    right = after["leaves"]
    added: list[str] = []
    removed: list[str] = []
    modified: list[str] = []
    type_changed: list[str] = []
    for path in sorted(set(left) | set(right)):
        if path not in left:
            added.append(path)
            continue
        if path not in right:
            removed.append(path)
            continue
        if left[path][0] != right[path][0]:
            type_changed.append(path)
            continue
        if left[path][0] == "file":
            changed = left[path][1] != right[path][1] or left[path][2] != right[path][2]
        else:
            changed = left[path][1] != right[path][1]
        if changed:
            modified.append(path)
    return {
        "added": added,
        "removed": removed,
        "modified": modified,
        "type_changed": type_changed,
    }


def compare_tree(
    root: str | os.PathLike[str], dirs: list[str], entries: list[Mapping[str, Any]]
) -> tuple[bool, str]:
    """Check that a restored tree matches the recorded dirs and entries."""
    expected = tree_maps(list(dirs), list(entries))
    try:
        actual_state = scan_state(root)
    except OSError as exc:
        return False, f"cannot scan restored tree: {exc}"
    actual = tree_maps(actual_state["dirs"], actual_state["entries"])
    if actual["dirs"] != expected["dirs"]:
        missing = sorted(expected["dirs"] - actual["dirs"])[:3]
        extra = sorted(actual["dirs"] - expected["dirs"])[:3]
        return False, f"directory mismatch: missing={missing} extra={extra}"
    for path in sorted(set(expected["leaves"]) | set(actual["leaves"])):
        if path not in actual["leaves"]:
            return False, f"missing leaf: {path}"
        if path not in expected["leaves"]:
            return False, f"unexpected leaf: {path}"
        if actual["leaves"][path] != expected["leaves"][path]:
            return False, (
                f"leaf mismatch at {path}: expected {expected['leaves'][path]} "
                f"got {actual['leaves'][path]}"
            )
    return True, f"{len(actual['leaves'])} leaves and {len(actual['dirs'])} dirs match"
