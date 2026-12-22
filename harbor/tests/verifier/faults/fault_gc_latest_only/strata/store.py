"""Content-addressed snapshot store (reference implementation).

Optimisations relative to the starter (all behaviour identical to ``SPEC.md``):

* ``snapshot``: one ``os.scandir`` pass, a stat cache from the newest snapshot
  of the *same* source (``size`` + ``mtime_ns`` + ``mode``), object existence
  from a single directory listing, streaming SHA-256, compact manifests;
* ``diff``: hash-map lookup instead of nested loops;
* ``gc``: the reachable-blob set is built once per run;
* ``restore``: directories are created once and files are copied in bulk;
* ``verify`` / ``stats``: one pass over manifests and objects.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import tempfile
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import manifest as manifest_mod
from . import tree as tree_mod
from .config import StoreConfig
from .errors import CorruptStoreError, RestoreError, SnapshotError

STORE_VERSION = 1
STORE_MARKER = "strata.json"
OBJECTS_DIR = "objects"
SNAPSHOTS_DIR = "snapshots"
TMP_DIR = "tmp"
HASH_CHUNK_BYTES = 1 << 20


def _now_utc() -> str:
    """Return the current UTC time as an ISO-8601 string with microseconds."""
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


class SnapshotStore:
    """A content-addressed snapshot store rooted at :attr:`root`.

    Parameters
    ----------
    config:
        A :class:`StoreConfig` or a filesystem path.  The store directories are
        created on demand; an existing store is validated against its marker.
    """

    def __init__(self, config: StoreConfig | str | os.PathLike[str]) -> None:
        if isinstance(config, StoreConfig):
            resolved = config
        else:
            resolved = StoreConfig(config)
        self._config = resolved
        self._root = resolved.root
        self._objects = self._root / OBJECTS_DIR
        self._snapshots = self._root / SNAPSHOTS_DIR
        self._tmp = self._root / TMP_DIR
        self._prepare()

    # -- public API ---------------------------------------------------------

    @property
    def root(self) -> Path:
        """Absolute or relative directory that holds this store."""
        return self._root

    def snapshot(self, source: str | os.PathLike[str], label: str = "") -> str:
        """Capture ``source`` and return the content-derived snapshot id.

        The source must be a directory that neither contains nor is contained
        in the store root.  Re-snapshotting an unchanged tree is a no-op that
        returns the existing snapshot id.
        """
        if not isinstance(label, str):
            raise SnapshotError("label must be a string")
        source_path = Path(source)
        self._reject_overlap(source_path, "source")
        if not source_path.is_dir():
            raise SnapshotError(f"source is not a directory: {source_path}")
        dirs, entries = tree_mod.scan_tree(source_path)
        cached = self._stat_cache(str(source_path.resolve()))
        objects = set(os.listdir(self._objects))
        for entry in entries:
            if entry["kind"] == "file":
                entry["blob"] = self._blob_for(source_path, entry, cached, objects)
        snapshot_id = manifest_mod.manifest_digest(dirs, entries)
        target = self._snapshots / f"{snapshot_id}.json"
        if target.exists():
            return snapshot_id
        document = {
            "version": manifest_mod.MANIFEST_VERSION,
            "id": snapshot_id,
            "label": label,
            "created_at": _now_utc(),
            "source": str(source_path.resolve()),
            "dirs": dirs,
            "entries": entries,
        }
        self._write_manifest(target, document)
        return snapshot_id

    def list_snapshots(self) -> list[dict[str, Any]]:
        """Return one summary per snapshot, oldest first."""
        summaries = [
            self._summary(self._load_snapshot(path))
            for path in sorted(self._snapshots.glob("*.json"))
        ]
        summaries.sort(key=lambda item: (item["created_at"], item["id"]))
        return summaries

    def diff(self, before: str, after: str) -> dict[str, list[str]]:
        """Classify leaf paths that differ between two snapshots.

        The result has the four sorted keys ``added``, ``removed``,
        ``modified`` and ``type_changed``.  A pure mtime change is not reported.
        """
        left = {entry["path"]: entry for entry in self._require_snapshot(before)["entries"]}
        right = {entry["path"]: entry for entry in self._require_snapshot(after)["entries"]}
        result: dict[str, list[str]] = {
            "added": [],
            "removed": [],
            "modified": [],
            "type_changed": [],
        }
        for path in sorted(set(left) | set(right)):
            bucket = self._diff_bucket(left.get(path), right.get(path))
            if bucket is not None:
                result[bucket].append(path)
        return result

    def restore(self, snapshot_id: str, target: str | os.PathLike[str]) -> dict[str, int]:
        """Materialise ``snapshot_id`` under ``target`` and return item counts.

        ``target`` must not exist or must be an empty directory.  Regular files
        keep their content, permission bits and modification time; symlinks are
        recreated verbatim; all recorded directories (including empty ones) are
        created.  The result reports ``files``, ``symlinks`` and ``dirs``.
        """
        manifest = self._require_snapshot(snapshot_id)
        target_path = Path(target)
        if self._overlaps_store(target_path):
            raise RestoreError("restore target must not overlap the store root")
        self._prepare_target(target_path)
        for relative in manifest["dirs"]:
            try:
                os.mkdir(target_path.joinpath(*relative.split("/")))
            except FileExistsError:
                continue
            except OSError as exc:
                raise RestoreError(f"cannot create directory {relative!r}: {exc}") from exc
        counts = {"files": 0, "symlinks": 0, "dirs": len(manifest["dirs"])}
        for entry in manifest["entries"]:
            destination = target_path.joinpath(*entry["path"].split("/"))
            if entry["kind"] == "file":
                self._copy_object(entry["blob"], destination, entry["path"])
                os.chmod(destination, entry["mode"])
                os.utime(destination, ns=(entry["mtime_ns"], entry["mtime_ns"]))
                counts["files"] += 1
            else:
                try:
                    os.symlink(entry["target"], destination)
                except OSError as exc:
                    raise RestoreError(f"cannot create symlink {entry['path']!r}: {exc}") from exc
                counts["symlinks"] += 1
        return counts

    def delete_snapshot(self, snapshot_id: str) -> bool:
        """Remove one snapshot manifest; objects stay until :meth:`gc` runs."""
        if not self._is_snapshot_id(snapshot_id):
            return False
        path = self._snapshots / f"{snapshot_id}.json"
        if not path.is_file():
            return False
        try:
            path.unlink()
        except OSError as exc:
            raise CorruptStoreError(f"cannot delete snapshot {snapshot_id}: {exc}") from exc
        return True

    def gc(self) -> dict[str, int]:
        """Delete objects and scratch files that no snapshot references.

        Returns ``removed_blobs``, ``freed_bytes`` and ``kept_blobs``.  The
        operation is idempotent and never touches a referenced object.
        """
        referenced = self._referenced_blobs()
        removed = 0
        freed = 0
        kept = 0
        for item in os.scandir(self._objects):
            if not item.is_file():
                continue
            if item.name in referenced:
                kept += 1
                continue
            freed += item.stat().st_size
            os.unlink(item.path)
            removed += 1
        self._clean_scratch()
        return {"removed_blobs": removed, "freed_bytes": freed, "kept_blobs": kept}

    def verify(self) -> dict[str, Any]:
        """Check every manifest and referenced object; never raise on corruption.

        Returns ``ok``, ``snapshots``, ``blobs`` and a list of ``problems``.
        Unreferenced objects are allowed (run :meth:`gc` to remove them).
        """
        problems: list[str] = []
        referenced: set[str] = set()
        snapshots = 0
        for path in sorted(self._snapshots.glob("*.json")):
            try:
                manifest = self._load_snapshot(path)
            except CorruptStoreError as exc:
                problems.append(str(exc))
                continue
            snapshots += 1
            for entry in manifest["entries"]:
                if entry["kind"] == "file":
                    referenced.add(entry["blob"])
        for blob in sorted(referenced):
            problem = self._check_object(blob)
            if problem is not None:
                problems.append(problem)
        blobs = sum(1 for item in os.scandir(self._objects) if item.is_file())
        return {"ok": not problems, "snapshots": snapshots, "blobs": blobs, "problems": problems}

    def stats(self) -> dict[str, int]:
        """Return store-wide counters used to reason about deduplication."""
        manifests = [self._load_snapshot(path) for path in sorted(self._snapshots.glob("*.json"))]
        logical_bytes = 0
        for manifest in manifests:
            for entry in manifest["entries"]:
                if entry["kind"] == "file":
                    logical_bytes += entry["size"]
        blobs = 0
        blob_bytes = 0
        for item in os.scandir(self._objects):
            if item.is_file():
                blobs += 1
                blob_bytes += item.stat().st_size
        metadata_bytes = sum(path.stat().st_size for path in sorted(self._snapshots.glob("*.json")))
        return {
            "snapshots": len(manifests),
            "blobs": blobs,
            "blob_bytes": blob_bytes,
            "logical_bytes": logical_bytes,
            "metadata_bytes": metadata_bytes,
        }

    # -- internals ----------------------------------------------------------

    def _prepare(self) -> None:
        if self._root.exists() and not self._root.is_dir():
            raise SnapshotError(f"store root is not a directory: {self._root}")
        try:
            self._objects.mkdir(parents=True, exist_ok=True)
            self._snapshots.mkdir(parents=True, exist_ok=True)
            self._tmp.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise SnapshotError(f"cannot prepare store at {self._root}: {exc}") from exc
        marker = self._root / STORE_MARKER
        if marker.exists():
            self._check_marker(marker)
            return
        try:
            self._write_json_atomic(marker, {"version": STORE_VERSION})
        except OSError as exc:
            raise SnapshotError(f"cannot write store marker: {exc}") from exc

    def _check_marker(self, marker: Path) -> None:
        try:
            payload = json.loads(marker.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            raise CorruptStoreError(f"cannot read store marker {marker}: {exc}") from exc
        if not isinstance(payload, dict) or payload.get("version") != STORE_VERSION:
            raise CorruptStoreError(f"unsupported store version: {payload!r}")

    def _overlaps_store(self, path: Path) -> bool:
        root = self._root.resolve()
        candidate = path.resolve()
        return candidate == root or candidate.is_relative_to(root) or root.is_relative_to(candidate)

    def _reject_overlap(self, path: Path, role: str) -> None:
        if self._overlaps_store(path):
            raise SnapshotError(f"{role} must not overlap the store root: {path}")

    @staticmethod
    def _is_snapshot_id(snapshot_id: Any) -> bool:
        return manifest_mod.is_sha256_hex(snapshot_id)

    def _require_snapshot(self, snapshot_id: str) -> dict[str, Any]:
        if not self._is_snapshot_id(snapshot_id):
            raise SnapshotError(f"not a snapshot id: {snapshot_id!r}")
        path = self._snapshots / f"{snapshot_id}.json"
        if not path.is_file():
            raise SnapshotError(f"unknown snapshot: {snapshot_id}")
        return self._load_snapshot(path)

    def _load_snapshot(self, path: Path) -> dict[str, Any]:
        manifest = manifest_mod.load_manifest(path)
        if path.name != f"{manifest['id']}.json":
            raise CorruptStoreError(f"manifest {path.name} does not match its id {manifest['id']}")
        return manifest

    @staticmethod
    def _summary(manifest: dict[str, Any]) -> dict[str, Any]:
        logical_bytes = sum(
            entry["size"] for entry in manifest["entries"] if entry["kind"] == "file"
        )
        return {
            "id": manifest["id"],
            "label": manifest["label"],
            "created_at": manifest["created_at"],
            "entries": len(manifest["entries"]),
            "dirs": len(manifest["dirs"]),
            "logical_bytes": logical_bytes,
        }

    @staticmethod
    def _entry_changed(left: dict[str, Any], right: dict[str, Any]) -> bool:
        if left["kind"] == "file":
            return left["blob"] != right["blob"] or left["mode"] != right["mode"]
        return left["target"] != right["target"]

    def _diff_bucket(self, left: dict[str, Any] | None, right: dict[str, Any] | None) -> str | None:
        if left is None:
            return "added"
        if right is None:
            return "removed"
        if left["kind"] != right["kind"]:
            return "type_changed"
        return "modified" if self._entry_changed(left, right) else None

    def _stat_cache(self, source_key: str) -> dict[str, dict[str, Any]]:
        """Map path to the file entry recorded by the newest snapshot of one source."""
        best: dict[str, Any] | None = None
        best_key: tuple[str, str] | None = None
        for path in sorted(self._snapshots.glob("*.json")):
            manifest = self._load_snapshot(path)
            if manifest.get("source") != source_key:
                continue
            key = (manifest["created_at"], manifest["id"])
            if best_key is None or key > best_key:
                best = manifest
                best_key = key
        if best is None:
            return {}
        return {entry["path"]: entry for entry in best["entries"] if entry["kind"] == "file"}

    def _blob_for(
        self,
        source_root: Path,
        entry: dict[str, Any],
        cached: dict[str, dict[str, Any]],
        objects: set[str],
    ) -> str:
        previous = cached.get(entry["path"])
        if previous is not None and self._cache_hit(previous, entry, objects):
            return previous["blob"]
        return self._store_object(source_root, entry["path"], objects)

    @staticmethod
    def _cache_hit(previous: dict[str, Any], entry: dict[str, Any], objects: set[str]) -> bool:
        return (
            previous["size"] == entry["size"]
            and previous["mtime_ns"] == entry["mtime_ns"]
            and previous["mode"] == entry["mode"]
            and previous["blob"] in objects
        )

    def _store_object(self, source_root: Path, relative: str, objects: set[str]) -> str:
        full = source_root.joinpath(*relative.split("/"))
        digest = self._hash_file(full, relative)
        if digest not in objects:
            self._write_object(full, digest, relative)
            objects.add(digest)
        return digest

    @staticmethod
    def _hash_file(full: Path, relative: str) -> str:
        hasher = hashlib.sha256()
        try:
            with full.open("rb") as handle:
                for chunk in iter(lambda: handle.read(HASH_CHUNK_BYTES), b""):
                    hasher.update(chunk)
        except OSError as exc:
            raise SnapshotError(f"cannot read {relative!r}: {exc}") from exc
        return hasher.hexdigest()

    def _write_object(self, full: Path, digest: str, relative: str) -> None:
        scratch = self._tmp / f"object-{uuid.uuid4().hex}.tmp"
        try:
            shutil.copyfile(full, scratch)
            os.replace(scratch, self._objects / digest)
        except OSError as exc:
            scratch.unlink(missing_ok=True)
            raise SnapshotError(f"cannot store object for {relative!r}: {exc}") from exc

    def _referenced_blobs(self) -> set[str]:
        """Fault: only the newest snapshot keeps its objects."""
        manifests = [
            self._load_snapshot(path) for path in sorted(self._snapshots.glob("*.json"))
        ]
        if not manifests:
            return set()
        newest = max(manifests, key=lambda item: (item["created_at"], item["id"]))
        return {
            entry["blob"] for entry in newest["entries"] if entry["kind"] == "file"
        }

    def _copy_object(self, blob: str, destination: Path, relative: str) -> None:
        source = self._objects / blob
        try:
            shutil.copyfile(source, destination)
        except FileNotFoundError as exc:
            raise CorruptStoreError(f"object {blob} referenced by {relative!r} is missing") from exc
        except OSError as exc:
            raise RestoreError(f"cannot restore {relative!r}: {exc}") from exc

    def _check_object(self, blob: str) -> str | None:
        path = self._objects / blob
        if not path.is_file():
            return f"object {blob} is missing"
        digest = hashlib.sha256()
        try:
            with path.open("rb") as handle:
                for chunk in iter(lambda: handle.read(HASH_CHUNK_BYTES), b""):
                    digest.update(chunk)
        except OSError as exc:
            return f"object {blob} is unreadable: {exc}"
        if digest.hexdigest() != blob:
            return f"object {blob} has corrupt content"
        return None

    def _clean_scratch(self) -> None:
        for item in sorted(self._tmp.iterdir()):
            if item.is_file():
                item.unlink()

    def _prepare_target(self, target_path: Path) -> None:
        if target_path.exists():
            if not target_path.is_dir():
                raise RestoreError(f"target exists and is not a directory: {target_path}")
            if any(target_path.iterdir()):
                raise RestoreError(f"target directory is not empty: {target_path}")
            return
        try:
            target_path.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise RestoreError(f"cannot create target {target_path}: {exc}") from exc

    def _write_manifest(self, target: Path, document: dict[str, Any]) -> None:
        text = manifest_mod.dumps_manifest(document)
        try:
            handle, scratch_name = tempfile.mkstemp(
                dir=self._tmp, prefix="manifest-", suffix=".tmp"
            )
            try:
                with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                    stream.write(text)
                os.replace(scratch_name, target)
            except BaseException:
                Path(scratch_name).unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise SnapshotError(f"cannot write snapshot manifest: {exc}") from exc

    def _write_json_atomic(self, target: Path, payload: dict[str, Any]) -> None:
        text = json.dumps(payload, ensure_ascii=False) + "\n"
        handle, scratch_name = tempfile.mkstemp(dir=self._tmp, prefix="meta-", suffix=".tmp")
        try:
            with os.fdopen(handle, "w", encoding="utf-8", newline="\n") as stream:
                stream.write(text)
            os.replace(scratch_name, target)
        except BaseException:
            Path(scratch_name).unlink(missing_ok=True)
            raise
