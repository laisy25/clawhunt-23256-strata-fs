"""Private in-memory caches that accelerate repeated store operations.

Nothing in this module is part of the public API and no cache is required for
correctness.  :class:`ManifestCache` is keyed by the on-disk stat signature of
a manifest, so an externally rewritten manifest always misses the cache.
:class:`SourceIndex` only stores a hint under the optional ``index/`` directory;
every hint is re-validated against the real manifest before it is trusted, so a
missing, stale or corrupt index never changes observable behaviour.
"""

from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path
from typing import Any

from .manifest import is_sha256_hex

CACHE_LIMIT = 8
INDEX_VERSION = 1
INDEX_FILE = "sources.json"

Signature = tuple[int, int, int, int]


def _stat_signature(path: Path) -> Signature | None:
    """Return a change-sensitive signature for ``path`` or ``None`` if absent."""
    try:
        info = os.stat(path)
    except OSError:
        return None
    return (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)


class ManifestCache:
    """Small bounded cache of validated manifests keyed by stat signature."""

    def __init__(self, limit: int = CACHE_LIMIT) -> None:
        self._limit = limit
        self._items: dict[str, tuple[Signature, dict[str, Any]]] = {}

    def get(self, path: Path) -> dict[str, Any] | None:
        """Return the cached manifest for ``path`` when the file is unchanged."""
        key = str(path)
        item = self._items.get(key)
        if item is None:
            return None
        signature = _stat_signature(path)
        if signature is None or signature != item[0]:
            self._items.pop(key, None)
            return None
        return item[1]

    def put(self, path: Path, manifest: dict[str, Any]) -> None:
        """Remember a validated manifest, evicting the oldest entry if needed."""
        signature = _stat_signature(path)
        if signature is None:
            return
        key = str(path)
        self._items.pop(key, None)
        self._items[key] = (signature, manifest)
        while len(self._items) > self._limit:
            self._items.pop(next(iter(self._items)))

    def discard(self, path: Path) -> None:
        """Forget any cached manifest for ``path``."""
        self._items.pop(str(path), None)


class SourceIndex:
    """Best-effort hint mapping resolved source paths to their latest snapshot.

    The hint lives in ``<root>/index/sources.json``.  Deleting the directory or
    corrupting the file is harmless: callers fall back to scanning the real
    manifests in ``snapshots/``.
    """

    def __init__(self, root: Path) -> None:
        self._root = root
        self._path = root / INDEX_FILE

    def lookup(self, source: str) -> tuple[str, str] | None:
        """Return ``(created_at, snapshot_id)`` remembered for ``source``."""
        entry = self._read().get(source)
        if not isinstance(entry, dict):
            return None
        snapshot_id = entry.get("id")
        created_at = entry.get("created_at")
        if not is_sha256_hex(snapshot_id) or not isinstance(created_at, str):
            return None
        return (created_at, snapshot_id)

    def remember(self, source: str, snapshot_id: str, created_at: str) -> None:
        """Record ``snapshot_id`` as the latest snapshot of ``source``."""
        latest = self._read()
        latest[source] = {"id": snapshot_id, "created_at": created_at}
        self._write(latest)

    def forget(self, snapshot_id: str) -> None:
        """Drop every source mapping that points at ``snapshot_id``."""
        latest = self._read()
        kept = {
            key: value for key, value in latest.items() if value.get("id") != snapshot_id
        }
        if len(kept) != len(latest):
            self._write(kept)

    def _read(self) -> dict[str, dict[str, Any]]:
        try:
            payload = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        if not isinstance(payload, dict) or payload.get("version") != INDEX_VERSION:
            return {}
        latest = payload.get("latest")
        if not isinstance(latest, dict):
            return {}
        return {
            key: value
            for key, value in latest.items()
            if isinstance(key, str) and isinstance(value, dict)
        }

    def _write(self, latest: dict[str, dict[str, Any]]) -> None:
        text = json.dumps(
            {"version": INDEX_VERSION, "latest": latest},
            ensure_ascii=False,
            separators=(",", ":"),
        )
        try:
            self._root.mkdir(parents=True, exist_ok=True)
            handle, scratch = tempfile.mkstemp(dir=self._root, prefix="sources-", suffix=".tmp")
            try:
                with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(text)
                os.replace(scratch, self._path)
            except BaseException:
                Path(scratch).unlink(missing_ok=True)
                raise
        except OSError:
            return
