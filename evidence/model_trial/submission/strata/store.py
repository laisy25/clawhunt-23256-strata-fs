"""Content-addressed snapshot store.

The public behaviour is specified by ``docs/SPEC.md``.  Every hot path is kept
linear in the size of the tree and of the store:

* snapshots hash each file at most once and reuse the ``(size, mtime_ns, mode)``
  records of the latest snapshot of the *same* resolved source directory;
* manifests are validated once and then cached in memory, keyed by the
  on-disk stat signature so external tampering always invalidates the cache;
* ``diff`` merges two sorted entry lists in a single pass;
* ``gc`` builds one reference set from all manifests and scans ``objects/``
  once;
* ``restore`` copies objects in bulk and sets metadata without redundant
  directory creation.

Layout, manifest content, public signatures and error contracts are unchanged.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import manifest as manifest_mod
from . import tree as tree_mod
from .cache import ManifestCache, SourceIndex
from .config import StoreConfig
from .errors import CorruptStoreError, RestoreError, SnapshotError

STORE_VERSION = 1
STORE_MARKER = "strata.json"
OBJECTS_DIR = "objects"
SNAPSHOTS_DIR = "snapshots"
TMP_DIR = "tmp"
INDEX_DIR = "index"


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
        self._cache = ManifestCache()
        self._latest_by_source: dict[str, tuple[str, str]] = {}
        self._source_index = SourceIndex(self._root / INDEX_DIR)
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
        resolved = str(source_path.resolve())
        dirs, entries = tree_mod.scan_tree(source_path)
        previous = self._previous_manifest(resolved)
        known = self._object_names()
        self._fill_blobs(source_path, entries, previous, known)
        snapshot_id = manifest_mod.manifest_digest(dirs, entries)
        target = self._snapshots / f"{snapshot_id}.json"
        if target.exists():
            self._remember_existing(resolved, snapshot_id, target)
            return snapshot_id
        document = {
            "version": manifest_mod.MANIFEST_VERSION,
            "id": snapshot_id,
            "label": label,
            "created_at": _now_utc(),
            "source": resolved,
            "dirs": dirs,
            "entries": entries,
        }
        self._write_manifest(target, document)
        self._remember(resolved, snapshot_id, document["created_at"])
        return snapshot_id

    def list_snapshots(self) -> list[dict[str, Any]]:
        """Return one summary per snapshot, oldest first."""
        summaries: list[dict[str, Any]] = []
        for name in self._snapshot_names():
            manifest = self._load_snapshot(self._snapshots / name)
            summaries.append(self._summary(manifest))
        summaries.sort(key=lambda item: (item["created_at"], item["id"]))
        return summaries

    def diff(self, before: str, after: str) -> dict[str, list[str]]:
        """Classify leaf paths that differ between two snapshots.

        The result has the four sorted keys ``added``, ``removed``,
        ``modified`` and ``type_changed``.  A pure mtime change is not reported.
        """
        left = self._require_snapshot(before)
        right = self._require_snapshot(after)
        entries_left = left["entries"]
        entries_right = right["entries"]
        added: list[str] = []
        removed: list[str] = []
        modified: list[str] = []
        type_changed: list[str] = []
        index_left = 0
        index_right = 0
        count_left = len(entries_left)
        count_right = len(entries_right)
        while index_left < count_left and index_right < count_right:
            entry_left = entries_left[index_left]
            entry_right = entries_right[index_right]
            path_left = entry_left["path"]
            path_right = entry_right["path"]
            if path_left < path_right:
                removed.append(path_left)
                index_left += 1
                continue
            if path_left > path_right:
                added.append(path_right)
                index_right += 1
                continue
            if entry_left["kind"] != entry_right["kind"]:
                type_changed.append(path_left)
            elif self._entry_changed(entry_left, entry_right):
                modified.append(path_left)
            index_left += 1
            index_right += 1
        removed.extend(entry["path"] for entry in entries_left[index_left:])
        added.extend(entry["path"] for entry in entries_right[index_right:])
        return {
            "added": added,
            "removed": removed,
            "modified": modified,
            "type_changed": type_changed,
        }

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
        self._create_dirs(manifest["dirs"], target_path)
        counts = {"files": 0, "symlinks": 0, "dirs": len(manifest["dirs"])}
        for entry in manifest["entries"]:
            destination = target_path.joinpath(*entry["path"].split("/"))
            if entry["kind"] == "file":
                self._restore_file(entry, destination)
                counts["files"] += 1
            else:
                self._restore_symlink(entry, destination)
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
        self._cache.discard(path)
        self._forget_snapshot(snapshot_id)
        return True

    def gc(self) -> dict[str, int]:
        """Delete objects and scratch files that no snapshot references.

        Returns ``removed_blobs``, ``freed_bytes`` and ``kept_blobs``.  The
        operation is idempotent and never touches a referenced object.
        """
        references: set[str] = set()
        for name in self._snapshot_names():
            manifest = self._load_snapshot(self._snapshots / name)
            for entry in manifest["entries"]:
                if entry["kind"] == "file":
                    references.add(entry["blob"])
        removed = 0
        freed = 0
        kept = 0
        for item in os.scandir(self._objects):
            if not item.is_file():
                continue
            if item.name in references:
                kept += 1
                continue
            try:
                size = item.stat().st_size
                os.unlink(item.path)
            except OSError as exc:
                raise CorruptStoreError(f"cannot remove object {item.name}: {exc}") from exc
            freed += size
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
        for name in self._snapshot_names():
            path = self._snapshots / name
            try:
                manifest = manifest_mod.load_manifest(path)
            except CorruptStoreError as exc:
                problems.append(str(exc))
                continue
            snapshots += 1
            for entry in manifest["entries"]:
                if entry["kind"] == "file":
                    referenced.add(entry["blob"])
        try:
            object_names = self._object_names()
        except OSError:
            object_names = set()
        for blob in sorted(referenced):
            problem = self._check_object(blob, object_names)
            if problem is not None:
                problems.append(problem)
        return {
            "ok": not problems,
            "snapshots": snapshots,
            "blobs": len(object_names),
            "problems": problems,
        }

    def stats(self) -> dict[str, int]:
        """Return store-wide counters used to reason about deduplication."""
        logical_bytes = 0
        metadata_bytes = 0
        snapshots = 0
        for name in self._snapshot_names():
            path = self._snapshots / name
            manifest = self._load_snapshot(path)
            snapshots += 1
            metadata_bytes += path.stat().st_size
            for entry in manifest["entries"]:
                if entry["kind"] == "file":
                    logical_bytes += entry["size"]
        blobs = 0
        blob_bytes = 0
        for item in os.scandir(self._objects):
            if item.is_file():
                blobs += 1
                blob_bytes += item.stat().st_size
        return {
            "snapshots": snapshots,
            "blobs": blobs,
            "blob_bytes": blob_bytes,
            "logical_bytes": logical_bytes,
            "metadata_bytes": metadata_bytes,
        }

    # -- snapshot internals -------------------------------------------------

    def _fill_blobs(
        self,
        source_path: Path,
        entries: list[dict[str, Any]],
        previous: dict[str, Any] | None,
        known: set[str],
    ) -> None:
        """Attach object digests to file entries, reusing unchanged stat records."""
        previous_files: dict[str, dict[str, Any]] = {}
        if previous is not None:
            for entry in previous["entries"]:
                if entry["kind"] == "file":
                    previous_files[entry["path"]] = entry
        for entry in entries:
            if entry["kind"] != "file":
                continue
            cached = previous_files.get(entry["path"])
            if cached is not None and self._cache_hit(cached, entry, known):
                entry["blob"] = cached["blob"]
            else:
                entry["blob"] = self._store_object(source_path, entry["path"], known)

    @staticmethod
    def _cache_hit(cached: dict[str, Any], entry: dict[str, Any], known: set[str]) -> bool:
        return (
            cached["size"] == entry["size"]
            and cached["mtime_ns"] == entry["mtime_ns"]
            and cached["mode"] == entry["mode"]
            and cached["blob"] in known
        )

    def _store_object(self, source_root: Path, relative: str, known: set[str]) -> str:
        """Read one source file, return its digest and persist a missing object."""
        full = os.path.join(os.fspath(source_root), relative.replace("/", os.sep))
        try:
            with open(full, "rb") as stream:
                data = stream.read()
        except OSError as exc:
            raise SnapshotError(f"cannot read {full!r}: {exc}") from exc
        digest = hashlib.sha256(data).hexdigest()
        if digest in known:
            return digest
        target = self._objects / digest
        try:
            handle, scratch_name = tempfile.mkstemp(dir=self._tmp, prefix="object-", suffix=".tmp")
            try:
                with os.fdopen(handle, "wb") as stream:
                    stream.write(data)
                os.replace(scratch_name, target)
            except BaseException:
                Path(scratch_name).unlink(missing_ok=True)
                raise
        except OSError as exc:
            raise SnapshotError(f"cannot store object for {relative!r}: {exc}") from exc
        known.add(digest)
        return digest

    def _previous_manifest(self, resolved: str) -> dict[str, Any] | None:
        """Find the latest valid snapshot taken from the same resolved source."""
        candidates: list[tuple[str, str]] = []
        remembered = self._latest_by_source.get(resolved)
        if remembered is not None:
            candidates.append(remembered)
        hinted = self._source_index.lookup(resolved)
        if hinted is not None and hinted not in candidates:
            candidates.append(hinted)
        for _created_at, snapshot_id in sorted(candidates, reverse=True):
            manifest = self._load_candidate(snapshot_id, resolved)
            if manifest is not None:
                self._latest_by_source[resolved] = (manifest["created_at"], snapshot_id)
                return manifest
        return self._scan_previous(resolved)

    def _load_candidate(self, snapshot_id: str, resolved: str) -> dict[str, Any] | None:
        """Load a manifest usable as an incremental base, or ``None``."""
        if not manifest_mod.is_sha256_hex(snapshot_id):
            return None
        path = self._snapshots / f"{snapshot_id}.json"
        if not path.is_file():
            self._cache.discard(path)
            return None
        try:
            manifest = self._load_snapshot(path)
        except CorruptStoreError:
            return None
        if manifest.get("source") != resolved:
            return None
        return manifest

    def _scan_previous(self, resolved: str) -> dict[str, Any] | None:
        """Fallback: derive the incremental base from the manifests on disk."""
        best: tuple[tuple[str, str], dict[str, Any]] | None = None
        for name in self._snapshot_names():
            try:
                manifest = self._load_snapshot(self._snapshots / name)
            except CorruptStoreError:
                continue
            if manifest.get("source") != resolved:
                continue
            key = (manifest["created_at"], manifest["id"])
            if best is None or key > best[0]:
                best = (key, manifest)
        if best is None:
            return None
        manifest = best[1]
        self._latest_by_source[resolved] = (manifest["created_at"], manifest["id"])
        return manifest

    def _remember(self, resolved: str, snapshot_id: str, created_at: str) -> None:
        self._latest_by_source[resolved] = (created_at, snapshot_id)
        self._source_index.remember(resolved, snapshot_id, created_at)

    def _remember_existing(self, resolved: str, snapshot_id: str, target: Path) -> None:
        try:
            manifest = self._load_snapshot(target)
        except CorruptStoreError:
            return
        if manifest.get("source") == resolved and manifest.get("id") == snapshot_id:
            self._remember(resolved, snapshot_id, manifest["created_at"])

    def _forget_snapshot(self, snapshot_id: str) -> None:
        for source, (_created_at, remembered_id) in list(self._latest_by_source.items()):
            if remembered_id == snapshot_id:
                self._latest_by_source.pop(source, None)
        self._source_index.forget(snapshot_id)

    # -- manifest and store helpers -----------------------------------------

    def _snapshot_names(self) -> list[str]:
        try:
            names = os.listdir(self._snapshots)
        except OSError:
            return []
        return sorted(name for name in names if name.endswith(".json"))

    def _object_names(self) -> set[str]:
        names: set[str] = set()
        with os.scandir(self._objects) as iterator:
            for item in iterator:
                if item.is_file():
                    names.add(item.name)
        return names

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
        cached = self._cache.get(path)
        if cached is not None:
            return cached
        manifest = manifest_mod.load_manifest(path)
        self._cache.put(path, manifest)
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

    def _check_object(self, blob: str, known: set[str]) -> str | None:
        if blob not in known:
            return f"object {blob} is missing"
        path = self._objects / blob
        try:
            data = path.read_bytes()
        except FileNotFoundError:
            return f"object {blob} is missing"
        except OSError as exc:
            return f"object {blob} is unreadable: {exc}"
        if hashlib.sha256(data).hexdigest() != blob:
            return f"object {blob} has corrupt content"
        return None

    # -- restore helpers ----------------------------------------------------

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

    def _create_dirs(self, directories: list[str], target_path: Path) -> None:
        for relative in directories:
            destination = target_path.joinpath(*relative.split("/"))
            try:
                os.mkdir(destination)
            except FileExistsError:
                if not destination.is_dir():
                    raise RestoreError(f"cannot create directory {relative!r}: path exists")
            except FileNotFoundError:
                try:
                    destination.mkdir(parents=True, exist_ok=True)
                except OSError as exc:
                    raise RestoreError(f"cannot create directory {relative!r}: {exc}") from exc
            except OSError as exc:
                raise RestoreError(f"cannot create directory {relative!r}: {exc}") from exc

    def _restore_file(self, entry: dict[str, Any], destination: Path) -> None:
        relative = entry["path"]
        blob = entry["blob"]
        source = self._objects / blob
        try:
            data = source.read_bytes()
        except (FileNotFoundError, IsADirectoryError, NotADirectoryError) as exc:
            raise CorruptStoreError(f"object {blob} referenced by {relative!r} is missing") from exc
        except OSError as exc:
            raise RestoreError(f"cannot restore {relative!r}: {exc}") from exc
        try:
            self._write_file(destination, relative, data)
            os.utime(destination, ns=(entry["mtime_ns"], entry["mtime_ns"]))
            os.chmod(destination, entry["mode"])
        except OSError as exc:
            raise RestoreError(f"cannot restore {relative!r}: {exc}") from exc

    @staticmethod
    def _write_file(destination: Path, relative: str, data: bytes) -> None:
        try:
            with destination.open("wb") as stream:
                stream.write(data)
        except FileNotFoundError:
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                with destination.open("wb") as stream:
                    stream.write(data)
            except OSError as exc:
                raise RestoreError(f"cannot restore {relative!r}: {exc}") from exc

    def _restore_symlink(self, entry: dict[str, Any], destination: Path) -> None:
        relative = entry["path"]
        try:
            os.symlink(entry["target"], destination)
        except FileNotFoundError:
            try:
                destination.parent.mkdir(parents=True, exist_ok=True)
                os.symlink(entry["target"], destination)
            except OSError as exc:
                raise RestoreError(f"cannot create symlink {relative!r}: {exc}") from exc
        except OSError as exc:
            raise RestoreError(f"cannot create symlink {relative!r}: {exc}") from exc

    # -- atomic file helpers ------------------------------------------------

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
        self._cache.put(target, dict(document))

    def _clean_scratch(self) -> None:
        for item in os.scandir(self._tmp):
            if item.is_file():
                os.unlink(item.path)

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
