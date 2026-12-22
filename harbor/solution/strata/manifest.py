"""Manifest encoding, validation and canonical snapshot ids.

A snapshot manifest is a JSON object with the top-level keys ``version``,
``id``, ``label``, ``created_at``, ``source`` (optional), ``dirs`` and
``entries``.  The *canonical document* consists of ``version``, ``dirs`` and
``entries`` only; its SHA-256 hex digest is the snapshot id, so labels,
timestamps and serialisation details never influence the id.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any, Mapping, Sequence

from .errors import CorruptStoreError

MANIFEST_VERSION = 1
FILE_KEYS = ("path", "kind", "mode", "size", "mtime_ns", "blob")
SYMLINK_KEYS = ("path", "kind", "target")
HEX_DIGITS = frozenset("0123456789abcdef")


def is_sha256_hex(value: Any) -> bool:
    """Return ``True`` when ``value`` is a lower-case 64 character hex digest."""
    return isinstance(value, str) and len(value) == 64 and set(value) <= HEX_DIGITS


def is_safe_relative_path(value: Any) -> bool:
    """Return ``True`` when ``value`` is a normalised relative POSIX path."""
    if not isinstance(value, str) or not value:
        return False
    if value.startswith("/") or value.endswith("/") or "\\" in value:
        return False
    return all(part not in ("", ".", "..") for part in value.split("/"))


def canonical_entry(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Return the canonical subset of a manifest entry (private keys dropped)."""
    kind = entry.get("kind")
    if kind == "file":
        keys = FILE_KEYS
    elif kind == "symlink":
        keys = SYMLINK_KEYS
    else:
        raise CorruptStoreError(f"unknown entry kind: {kind!r}")
    try:
        return {key: entry[key] for key in keys}
    except KeyError as exc:
        raise CorruptStoreError(f"entry is missing required key {exc.args[0]!r}") from exc


def canonical_document(dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Build the canonical tree document that determines the snapshot id."""
    return {
        "version": MANIFEST_VERSION,
        "dirs": list(dirs),
        "entries": [canonical_entry(entry) for entry in entries],
    }


def canonical_bytes(dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> bytes:
    """Serialise the canonical tree document exactly as the id is derived."""
    document = canonical_document(dirs, entries)
    return json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode(
        "utf-8"
    )


def manifest_digest(dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> str:
    """Return the SHA-256 hex digest of the canonical tree document."""
    return hashlib.sha256(canonical_bytes(dirs, entries)).hexdigest()


def _require_int(value: Any, label: str, low: int, high: int | None = None) -> None:
    if not isinstance(value, int) or isinstance(value, bool):
        raise CorruptStoreError(f"{label} must be an integer")
    if value < low or (high is not None and value > high):
        raise CorruptStoreError(f"{label} is out of range")


def _validate_file_entry(entry: Mapping[str, Any], label: str) -> None:
    if not is_sha256_hex(entry.get("blob")):
        raise CorruptStoreError(f"{label}: blob must be a SHA-256 hex digest")
    _require_int(entry.get("size"), f"{label}: size", 0)
    _require_int(entry.get("mtime_ns"), f"{label}: mtime_ns", 0)
    _require_int(entry.get("mode"), f"{label}: mode", 0, 0o777)


def _validate_symlink_entry(entry: Mapping[str, Any], label: str) -> None:
    if not isinstance(entry.get("target"), str):
        raise CorruptStoreError(f"{label}: target must be a string")


def _validate_entry(entry: Any, index: int) -> str:
    label = f"entries[{index}]"
    if not isinstance(entry, Mapping):
        raise CorruptStoreError(f"{label} must be an object")
    path = entry.get("path")
    if not is_safe_relative_path(path):
        raise CorruptStoreError(f"{label}: unsafe or missing path {path!r}")
    kind = entry.get("kind")
    if kind == "file":
        _validate_file_entry(entry, label)
    elif kind == "symlink":
        _validate_symlink_entry(entry, label)
    else:
        raise CorruptStoreError(f"{label}: unknown kind {kind!r}")
    return path


def _validate_tree(manifest: Mapping[str, Any]) -> None:
    dirs = manifest.get("dirs")
    entries = manifest.get("entries")
    if not isinstance(dirs, list) or not isinstance(entries, list):
        raise CorruptStoreError("dirs and entries must be lists")
    for index, directory in enumerate(dirs):
        if not is_safe_relative_path(directory):
            raise CorruptStoreError(f"dirs[{index}]: unsafe or missing path {directory!r}")
    if dirs != sorted(set(dirs)):
        raise CorruptStoreError("dirs must be sorted and unique")
    paths = [_validate_entry(entry, index) for index, entry in enumerate(entries)]
    if paths != sorted(set(paths)):
        raise CorruptStoreError("entries must be sorted by path and unique")
    leaves = set(paths)
    for directory in dirs:
        if directory in leaves:
            raise CorruptStoreError(f"path is both a directory and a leaf: {directory!r}")


def validate_manifest(manifest: Any, expected_name: str | None = None) -> dict[str, Any]:
    """Validate a decoded manifest and return it as a plain dictionary."""
    if not isinstance(manifest, Mapping):
        raise CorruptStoreError("manifest must be a JSON object")
    if manifest.get("version") != MANIFEST_VERSION:
        raise CorruptStoreError(f"unsupported manifest version: {manifest.get('version')!r}")
    if not is_sha256_hex(manifest.get("id")):
        raise CorruptStoreError("manifest id must be a SHA-256 hex digest")
    if expected_name is not None and expected_name != f"{manifest['id']}.json":
        raise CorruptStoreError(f"manifest {expected_name} does not match its id {manifest['id']}")
    if not isinstance(manifest.get("label"), str):
        raise CorruptStoreError("label must be a string")
    if not isinstance(manifest.get("created_at"), str) or not manifest["created_at"]:
        raise CorruptStoreError("created_at must be a non-empty string")
    if "source" in manifest and not isinstance(manifest["source"], str):
        raise CorruptStoreError("source must be a string when present")
    _validate_tree(manifest)
    digest = manifest_digest(manifest["dirs"], manifest["entries"])
    if digest != manifest["id"]:
        raise CorruptStoreError(
            f"manifest content hashes to {digest}, not to its recorded id {manifest['id']}"
        )
    return dict(manifest)


def load_manifest(path: Path) -> dict[str, Any]:
    """Read, decode and validate one snapshot manifest file."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CorruptStoreError(f"cannot read manifest {path.name}: {exc}") from exc
    try:
        decoded = json.loads(text)
    except ValueError as exc:
        raise CorruptStoreError(f"manifest {path.name} is not valid JSON: {exc}") from exc
    return validate_manifest(decoded, expected_name=path.name)


def dumps_manifest(manifest: Mapping[str, Any]) -> str:
    """Serialise a manifest compactly; only the canonical document affects the id."""
    return json.dumps(dict(manifest), ensure_ascii=False, separators=(",", ":")) + "\n"
