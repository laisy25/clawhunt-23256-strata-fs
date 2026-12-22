"""Manifest encoding, validation and canonical snapshot ids.

A snapshot manifest is a JSON object with the top-level keys ``version``,
``id``, ``label``, ``created_at``, ``source`` (optional), ``dirs`` and
``entries``.  The *canonical document* consists of ``version``, ``dirs`` and
``entries`` only; its SHA-256 hex digest is the snapshot id, so labels,
timestamps and serialisation details never influence the id.

The canonical encoding is byte-for-byte identical to::

    json.dumps(document, sort_keys=True, separators=(",", ":"), ensure_ascii=False)

but it is assembled directly from the canonical fields, which avoids building
throw-away dictionaries for every entry on the hot snapshot path.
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


def canonical_document(
    dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]
) -> dict[str, Any]:
    """Build the canonical tree document that determines the snapshot id."""
    return {
        "version": MANIFEST_VERSION,
        "dirs": list(dirs),
        "entries": [canonical_entry(entry) for entry in entries],
    }


def _json_string(value: str) -> str:
    """Encode one string exactly like ``json.dumps(value, ensure_ascii=False)``."""
    if value.isascii() and value.isprintable() and '"' not in value and "\\" not in value:
        return f'"{value}"'
    return json.dumps(value, ensure_ascii=False)


def _entry_text(entry: Mapping[str, Any]) -> str:
    """Render one canonical entry using the sorted-key JSON encoding."""
    kind = entry.get("kind")
    if kind == "file":
        try:
            blob = entry["blob"]
            mode = entry["mode"]
            mtime_ns = entry["mtime_ns"]
            path = entry["path"]
            size = entry["size"]
        except KeyError as exc:
            raise CorruptStoreError(f"entry is missing required key {exc.args[0]!r}") from exc
        return (
            '{"blob":%s,"kind":"file","mode":%d,"mtime_ns":%d,"path":%s,"size":%d}'
            % (_json_string(blob), mode, mtime_ns, _json_string(path), size)
        )
    if kind == "symlink":
        try:
            path = entry["path"]
            target = entry["target"]
        except KeyError as exc:
            raise CorruptStoreError(f"entry is missing required key {exc.args[0]!r}") from exc
        return '{"kind":"symlink","path":%s,"target":%s}' % (
            _json_string(path),
            _json_string(target),
        )
    raise CorruptStoreError(f"unknown entry kind: {kind!r}")


def _canonical_text(dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> str:
    """Render the canonical document in the exact id-determining byte order."""
    return (
        '{"dirs":['
        + ",".join(_json_string(directory) for directory in dirs)
        + '],"entries":['
        + ",".join(_entry_text(entry) for entry in entries)
        + '],"version":1}'
    )


def canonical_bytes(dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> bytes:
    """Serialise the canonical tree document exactly as the id is derived."""
    return _canonical_text(dirs, entries).encode("utf-8")


def manifest_digest(dirs: Sequence[str], entries: Sequence[Mapping[str, Any]]) -> str:
    """Return the SHA-256 hex digest of the canonical tree document."""
    return hashlib.sha256(_canonical_text(dirs, entries).encode("utf-8")).hexdigest()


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


def _validate_dirs(dirs: Any) -> list[str]:
    if not isinstance(dirs, list):
        raise CorruptStoreError("dirs and entries must be lists")
    previous: str | None = None
    for index, directory in enumerate(dirs):
        if not is_safe_relative_path(directory):
            raise CorruptStoreError(f"dirs[{index}]: unsafe or missing path {directory!r}")
        if previous is not None and directory <= previous:
            raise CorruptStoreError("dirs must be sorted and unique")
        previous = directory
    return dirs


def _validate_entries(entries: Any) -> list[str]:
    if not isinstance(entries, list):
        raise CorruptStoreError("dirs and entries must be lists")
    paths: list[str] = []
    previous: str | None = None
    for index, entry in enumerate(entries):
        path = _validate_entry(entry, index)
        if previous is not None and path <= previous:
            raise CorruptStoreError("entries must be sorted by path and unique")
        previous = path
        paths.append(path)
    return paths


def _validate_tree(dirs: Any, entries: Any) -> tuple[list[str], list[Any]]:
    validated_dirs = _validate_dirs(dirs)
    paths = _validate_entries(entries)
    leaves = set(paths)
    for directory in validated_dirs:
        if directory in leaves:
            raise CorruptStoreError(f"path is both a directory and a leaf: {directory!r}")
    return validated_dirs, entries


def validate_manifest(manifest: Any, expected_name: str | None = None) -> dict[str, Any]:
    """Validate a decoded manifest and return it as a plain dictionary."""
    if not isinstance(manifest, Mapping):
        raise CorruptStoreError("manifest must be a JSON object")
    if manifest.get("version") != MANIFEST_VERSION:
        raise CorruptStoreError(f"unsupported manifest version: {manifest.get('version')!r}")
    snapshot_id = manifest.get("id")
    if not is_sha256_hex(snapshot_id):
        raise CorruptStoreError("manifest id must be a SHA-256 hex digest")
    if expected_name is not None and expected_name != f"{snapshot_id}.json":
        raise CorruptStoreError(f"manifest {expected_name} does not match its id {snapshot_id}")
    if not isinstance(manifest.get("label"), str):
        raise CorruptStoreError("label must be a string")
    created_at = manifest.get("created_at")
    if not isinstance(created_at, str) or not created_at:
        raise CorruptStoreError("created_at must be a non-empty string")
    if "source" in manifest and not isinstance(manifest["source"], str):
        raise CorruptStoreError("source must be a string when present")
    dirs, entries = _validate_tree(manifest.get("dirs"), manifest.get("entries"))
    digest = manifest_digest(dirs, entries)
    if digest != snapshot_id:
        raise CorruptStoreError(
            f"manifest content hashes to {digest}, not to its recorded id {snapshot_id}"
        )
    return dict(manifest)


def load_manifest(path: Path) -> dict[str, Any]:
    """Read, decode and validate one snapshot manifest file."""
    try:
        raw = path.read_bytes()
    except OSError as exc:
        raise CorruptStoreError(f"cannot read manifest {path.name}: {exc}") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise CorruptStoreError(f"manifest {path.name} is not valid UTF-8: {exc}") from exc
    try:
        decoded = json.loads(text)
    except ValueError as exc:
        raise CorruptStoreError(f"manifest {path.name} is not valid JSON: {exc}") from exc
    return validate_manifest(decoded, expected_name=path.name)


def dumps_manifest(manifest: Mapping[str, Any]) -> str:
    """Serialise a manifest for storage as compact UTF-8 JSON."""
    return json.dumps(dict(manifest), ensure_ascii=False, separators=(",", ":")) + "\n"
