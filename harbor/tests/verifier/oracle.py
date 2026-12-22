"""Independent oracle for the STRATA specification contract.

The oracle walks real directories and derives canonical manifests, snapshot
ids, diffs, restored-tree comparisons and expected deduplication counters
without importing ``strata``.  The hidden verifier compares the candidate's
observable results against this oracle.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path
from typing import Any, Mapping, Sequence

FILE_KEYS = ("path", "kind", "mode", "size", "mtime_ns", "blob")
SYMLINK_KEYS = ("path", "kind", "target")


def sha256_bytes(data: bytes) -> str:
    """Return the lower-case SHA-256 hex digest of ``data``."""
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    """Return the lower-case SHA-256 hex digest of a file's content."""
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def canonical_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical subset of one manifest entry."""
    keys = FILE_KEYS if entry["kind"] == "file" else SYMLINK_KEYS
    return {key: entry[key] for key in keys}


def canonical_payload(dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> bytes:
    """Return the exact bytes hashed to derive a snapshot id."""
    document = {
        "version": 1,
        "dirs": list(dirs),
        "entries": [canonical_entry(entry) for entry in entries],
    }
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def snapshot_id(dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> str:
    """Return the content-derived snapshot id for a canonical tree."""
    return hashlib.sha256(canonical_payload(dirs, entries)).hexdigest()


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
                        "blob": sha256_file(full),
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


def tree_maps(dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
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
    result: dict[str, list[str]] = {
        "added": [],
        "removed": [],
        "modified": [],
        "type_changed": [],
    }
    for path in sorted(set(left) | set(right)):
        if path not in left:
            result["added"].append(path)
        elif path not in right:
            result["removed"].append(path)
        elif left[path][0] != right[path][0]:
            result["type_changed"].append(path)
        elif left[path][0] == "file":
            if left[path][1] != right[path][1] or left[path][2] != right[path][2]:
                result["modified"].append(path)
        elif left[path][1] != right[path][1]:
            result["modified"].append(path)
    return result


def compare_tree(
    root: str | os.PathLike[str], dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]
) -> tuple[bool, str]:
    """Check that a restored tree matches the recorded dirs and entries."""
    expected = tree_maps(list(dirs), list(entries))
    try:
        actual_state = scan_state(root)
    except OSError as exc:
        return False, f"cannot scan restored tree: {exc}"
    actual = tree_maps(actual_state["dirs"], actual_state["entries"])
    if actual["dirs"] != expected["dirs"]:
        missing = sorted(expected["dirs"] - actual["dirs"])[:4]
        extra = sorted(actual["dirs"] - expected["dirs"])[:4]
        return False, f"directory mismatch: missing={missing} extra={extra}"
    for path in sorted(set(expected["leaves"]) | set(actual["leaves"])):
        if path not in actual["leaves"]:
            return False, f"missing leaf: {path}"
        if path not in expected["leaves"]:
            return False, f"unexpected leaf: {path}"
        if actual["leaves"][path] != expected["leaves"][path]:
            return False, (
                f"leaf mismatch at {path}: expected {expected['leaves'][path]!r} "
                f"got {actual['leaves'][path]!r}"
            )
    return True, f"{len(actual['leaves'])} leaves and {len(actual['dirs'])} dirs match"


# ---------------------------------------------------------------------------
# filesystem helpers shared by the hidden cases
# ---------------------------------------------------------------------------


def write_bytes(path: Path, data: bytes) -> None:
    """Create or replace a file, creating parent directories."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def bump_mtime(path: Path, delta_ns: int = 2_000_000) -> int:
    """Advance a file's mtime_ns deterministically and return the new value."""
    info = os.stat(path)
    stamp = info.st_mtime_ns + delta_ns
    os.utime(path, ns=(stamp, stamp))
    return stamp


def rewrite_bytes(path: Path, data: bytes) -> int:
    """Rewrite a file and guarantee that mtime_ns changes (normal-write model)."""
    before = os.stat(path).st_mtime_ns if path.exists() else 0
    write_bytes(path, data)
    after = os.stat(path).st_mtime_ns
    if after == before:
        after = bump_mtime(path)
    return after


def try_symlink(target: str, link: Path) -> bool:
    """Create a symlink when the platform allows it; report whether it worked."""
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, link)
        return True
    except OSError:
        return False


def remove_tree(root: Path) -> None:
    """Remove a tree, clearing read-only bits on Windows first."""
    if not root.exists():
        return
    if os.name != "posix":
        for current, _dirs, files in os.walk(root):
            for name in files:
                try:
                    os.chmod(os.path.join(current, name), 0o666)
                except OSError:
                    pass
    shutil.rmtree(root, ignore_errors=True)


# ---------------------------------------------------------------------------
# store inspection helpers
# ---------------------------------------------------------------------------


def read_manifest(store_root: str | os.PathLike[str], sid: str) -> dict[str, Any]:
    """Read a raw snapshot manifest JSON file."""
    path = Path(store_root) / "snapshots" / f"{sid}.json"
    return json.loads(path.read_text(encoding="utf-8"))


def object_names(store_root: str | os.PathLike[str]) -> list[str]:
    """List the regular files currently present under ``objects/``."""
    objects = Path(store_root) / "objects"
    return sorted(item.name for item in objects.iterdir() if item.is_file())


def objects_are_content_addressed(store_root: str | os.PathLike[str]) -> tuple[bool, str]:
    """Check that every object file's content hashes to its file name."""
    objects = Path(store_root) / "objects"
    for item in sorted(objects.iterdir()):
        if not item.is_file():
            continue
        if not (len(item.name) == 64 and set(item.name) <= set("0123456789abcdef")):
            return False, f"unexpected object file name: {item.name!r}"
        digest = sha256_file(item)
        if digest != item.name:
            return False, f"object {item.name} hashes to {digest}"
    return True, "all objects are content-addressed"


def unique_file_contents(
    dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]
) -> dict[str, int]:
    """Map content hash to content size for the file entries of one tree."""
    return {entry["blob"]: entry["size"] for entry in entries if entry["kind"] == "file"}


def manifest_like(
    sid: str, label: str, created_at: str, source: str, state: dict[str, Any]
) -> dict:
    """Build a full snapshot document (useful for tampering/fixture tests)."""
    return {
        "version": 1,
        "id": sid,
        "label": label,
        "created_at": created_at,
        "source": source,
        "dirs": state["dirs"],
        "entries": state["entries"],
    }
