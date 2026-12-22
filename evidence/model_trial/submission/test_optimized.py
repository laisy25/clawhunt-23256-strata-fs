"""Regression tests for the optimised STRATA snapshot store.

These tests target the semantics that the incremental cache, the linear
``diff``, the reference-set ``gc``, the bulk ``restore`` and the stat-keyed
manifest cache could plausibly break: same-size rewrites, mtime-only changes,
mode changes, cross-source isolation, add/delete/rename/directory transitions,
deduplication and gc safety, restore metadata, corruption detection, idempotent
snapshots and incremental snapshots after the private ``index/`` is removed.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import stat
from pathlib import Path

import pytest
from reference_oracle import compare_tree, diff_maps, scan_state, tree_maps

from strata import CorruptStoreError, RestoreError, SnapshotError, SnapshotStore


def _symlink_supported() -> bool:
    probe_dir = Path(os.environ.get("TEMP", os.environ.get("TMP", ".")))
    if not probe_dir.is_dir():
        return False
    target = probe_dir / f"strata-opt-probe-{os.getpid()}"
    link = probe_dir / f"strata-opt-probe-link-{os.getpid()}"
    try:
        target.write_text("x", encoding="utf-8")
        link.unlink(missing_ok=True)
        os.symlink(target.name, link)
        return True
    except OSError:
        return False
    finally:
        for path in (link, target):
            try:
                path.unlink(missing_ok=True)
            except OSError:
                pass


SYMLINKS = pytest.mark.skipif(not _symlink_supported(), reason="symlinks are unavailable")


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _rewrite(path: Path, data: bytes) -> None:
    """Rewrite a file and make sure its mtime_ns advances (normal write)."""
    before = path.stat().st_mtime_ns if path.exists() else 0
    _write(path, data)
    after = path.stat().st_mtime_ns
    target = max(after, before + 2_000_000)
    if target != after:
        os.utime(path, ns=(target, target))


def _manifest(store_root: Path, sid: str) -> dict:
    return json.loads((store_root / "snapshots" / f"{sid}.json").read_text(encoding="utf-8"))


def _pair(store_root: Path, sid: str) -> tuple[list[str], list[dict]]:
    manifest = _manifest(store_root, sid)
    return manifest["dirs"], manifest["entries"]


def _file_entries(manifest: dict) -> dict[str, dict]:
    return {entry["path"]: entry for entry in manifest["entries"] if entry["kind"] == "file"}


def _new_store(tmp_path: Path) -> tuple[SnapshotStore, Path]:
    root = tmp_path / "store"
    return SnapshotStore(root), root


def test_same_size_rewrite_is_captured(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    store, store_root = _new_store(tmp_path)
    _write(source / "same.bin", b"A" * 64)
    first = store.snapshot(source, label="v1")
    _rewrite(source / "same.bin", b"B" * 64)
    expected = scan_state(source)
    second = store.snapshot(source, label="v2")
    assert second == expected["id"]
    assert second != first
    assert store.diff(first, second)["modified"] == ["same.bin"]
    entry = _file_entries(_manifest(store_root, second))["same.bin"]
    assert entry["blob"] == hashlib.sha256(b"B" * 64).hexdigest()
    assert entry["size"] == 64
    assert _file_entries(_manifest(store_root, first))["same.bin"]["blob"] != entry["blob"]
    assert store.stats()["blobs"] == 2
    restored = tmp_path / "restored"
    store.restore(second, restored)
    assert (restored / "same.bin").read_bytes() == b"B" * 64


def test_mode_change_is_captured_and_restored(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    store, store_root = _new_store(tmp_path)
    _write(source / "a.txt", b"alpha")
    first = store.snapshot(source)
    before_mode = stat.S_IMODE(os.stat(source / "a.txt").st_mode)
    if os.name == "posix":
        target_mode = 0o640 if before_mode != 0o640 else 0o644
    else:
        target_mode = 0o444 if before_mode & 0o222 else 0o644
    os.chmod(source / "a.txt", target_mode)
    second = store.snapshot(source)
    assert second == scan_state(source)["id"]
    assert second != first
    assert store.diff(first, second)["modified"] == ["a.txt"]
    entry = _file_entries(_manifest(store_root, second))["a.txt"]
    assert entry["mode"] == target_mode
    assert entry["blob"] == _file_entries(_manifest(store_root, first))["a.txt"]["blob"]
    assert store.stats()["blobs"] == 1
    restored = tmp_path / "restored"
    store.restore(second, restored)
    restored_mode = stat.S_IMODE(os.stat(restored / "a.txt").st_mode)
    if os.name == "posix":
        assert restored_mode == target_mode
    else:
        assert (restored_mode & 0o222 == 0) == (target_mode & 0o222 == 0)


def test_touch_only_updates_manifest_but_not_diff(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    store, store_root = _new_store(tmp_path)
    _write(source / "a.txt", b"alpha")
    first = store.snapshot(source)
    first_entry = _file_entries(_manifest(store_root, first))["a.txt"]
    info = os.stat(source / "a.txt")
    stamp = info.st_mtime_ns + 5_000_000
    os.utime(source / "a.txt", ns=(stamp, stamp))
    expected = scan_state(source)
    second = store.snapshot(source)
    assert second == expected["id"]
    assert second != first
    assert store.diff(first, second) == {
        "added": [],
        "removed": [],
        "modified": [],
        "type_changed": [],
    }
    entry = _file_entries(_manifest(store_root, second))["a.txt"]
    assert entry["blob"] == first_entry["blob"]
    assert entry["mtime_ns"] != first_entry["mtime_ns"]
    assert entry["mtime_ns"] == os.stat(source / "a.txt").st_mtime_ns
    assert entry["mode"] == first_entry["mode"]
    assert store.stats()["blobs"] == 1


def test_cross_source_same_stat_isolation(tmp_path: Path) -> None:
    tree_a = tmp_path / "tree-a"
    tree_b = tmp_path / "tree-b"
    tree_a.mkdir()
    tree_b.mkdir()
    stamp = 1_700_000_000_000_000_000
    _write(tree_a / "same.bin", b"A" * 256)
    _write(tree_b / "same.bin", b"B" * 256)
    for tree in (tree_a, tree_b):
        os.utime(tree / "same.bin", ns=(stamp, stamp))
    store, store_root = _new_store(tmp_path)
    sid_a = store.snapshot(tree_a, label="a")
    sid_b = store.snapshot(tree_b, label="b")
    assert sid_a == scan_state(tree_a)["id"]
    assert sid_b == scan_state(tree_b)["id"]
    assert sid_a != sid_b
    entry_a = _file_entries(_manifest(store_root, sid_a))["same.bin"]
    entry_b = _file_entries(_manifest(store_root, sid_b))["same.bin"]
    assert entry_a["size"] == entry_b["size"] == 256
    assert entry_a["mtime_ns"] == entry_b["mtime_ns"] == stamp
    assert entry_a["blob"] == hashlib.sha256(b"A" * 256).hexdigest()
    assert entry_b["blob"] == hashlib.sha256(b"B" * 256).hexdigest()
    assert store.stats()["blobs"] == 2
    assert store.diff(sid_a, sid_b)["modified"] == ["same.bin"]
    again_a = store.snapshot(tree_a)
    assert again_a == sid_a
    target_a = tmp_path / "restored-a"
    target_b = tmp_path / "restored-b"
    store.restore(sid_a, target_a)
    store.restore(sid_b, target_b)
    assert (target_a / "same.bin").read_bytes() == b"A" * 256
    assert (target_b / "same.bin").read_bytes() == b"B" * 256


def test_add_delete_rename_and_directory_changes(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _write(source / "keep.txt", b"keep")
    _write(source / "gone.txt", b"gone")
    _write(source / "old-name.txt", b"rename me")
    _write(source / "dir" / "file.txt", b"one")
    (source / "empty-dir").mkdir()
    (source / "old-dir" / "nested").mkdir(parents=True)
    store, store_root = _new_store(tmp_path)
    first = store.snapshot(source, label="v1")
    (source / "gone.txt").unlink()
    (source / "old-name.txt").rename(source / "new-name.txt")
    _rewrite(source / "dir" / "file.txt", b"two")
    _write(source / "added.txt", b"added")
    _write(source / "new-dir" / "nested" / "deep.txt", b"deep")
    (source / "empty-dir").rmdir()
    (source / "empty-2").mkdir()
    (source / "old-dir" / "nested").rmdir()
    (source / "old-dir").rmdir()
    expected = scan_state(source)
    second = store.snapshot(source, label="v2")
    assert second == expected["id"]
    manifest = _manifest(store_root, second)
    assert manifest["dirs"] == expected["dirs"]
    assert manifest["entries"] == expected["entries"]
    expected_diff = diff_maps(
        tree_maps(*_pair(store_root, first)),
        tree_maps(expected["dirs"], expected["entries"]),
    )
    diff = store.diff(first, second)
    assert diff == expected_diff
    assert diff == {
        "added": ["added.txt", "new-dir/nested/deep.txt", "new-name.txt"],
        "removed": ["gone.txt", "old-name.txt"],
        "modified": ["dir/file.txt"],
        "type_changed": [],
    }


def test_file_directory_transitions_are_add_remove(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _write(source / "x", b"was a file")
    _write(source / "y" / "inner.txt", b"inner")
    store, store_root = _new_store(tmp_path)
    first = store.snapshot(source)
    (source / "x").unlink()
    _write(source / "x" / "inner.txt", b"now inside a directory")
    (source / "y" / "inner.txt").unlink()
    (source / "y").rmdir()
    _write(source / "y", b"now a file")
    expected = scan_state(source)
    second = store.snapshot(source)
    assert second == expected["id"]
    expected_diff = diff_maps(
        tree_maps(*_pair(store_root, first)),
        tree_maps(expected["dirs"], expected["entries"]),
    )
    diff = store.diff(first, second)
    assert diff == expected_diff
    assert diff == {
        "added": ["x/inner.txt", "y"],
        "removed": ["x", "y/inner.txt"],
        "modified": [],
        "type_changed": [],
    }


def test_gc_removes_only_unreferenced_objects_and_is_idempotent(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _write(source / "shared.bin", b"shared")
    _write(source / "v1-only.bin", b"only in v1")
    _write(source / "dup-a.bin", b"duplicate")
    _write(source / "dup-b.bin", b"duplicate")
    store, store_root = _new_store(tmp_path)
    first = store.snapshot(source, label="v1")
    (source / "v1-only.bin").unlink()
    _write(source / "v2-only.bin", b"only in v2")
    second = store.snapshot(source, label="v2")
    assert store.stats()["blobs"] == 4
    orphan_data = b"orphan object"
    orphan_blob = hashlib.sha256(orphan_data).hexdigest()
    (store_root / "objects" / orphan_blob).write_bytes(orphan_data)
    scratch = store_root / "tmp" / "leftover.tmp"
    scratch.write_bytes(b"junk")
    assert store.stats()["blobs"] == 5
    assert store.delete_snapshot(first) is True
    report = store.gc()
    assert report == {
        "removed_blobs": 2,
        "freed_bytes": len(b"only in v1") + len(orphan_data),
        "kept_blobs": 3,
    }
    assert store.gc() == {"removed_blobs": 0, "freed_bytes": 0, "kept_blobs": 3}
    assert not scratch.exists()
    assert store.verify()["ok"] is True
    restored = tmp_path / "restored"
    store.restore(second, restored)
    assert (restored / "shared.bin").read_bytes() == b"shared"
    assert (restored / "dup-a.bin").read_bytes() == b"duplicate"
    assert (restored / "dup-b.bin").read_bytes() == b"duplicate"
    assert (restored / "v2-only.bin").read_bytes() == b"only in v2"
    assert not (restored / "v1-only.bin").exists()


def test_gc_keeps_objects_shared_with_older_snapshots(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _write(source / "f1.bin", b"version one")
    _write(source / "shared.bin", b"shared across all")
    store, store_root = _new_store(tmp_path)
    v1 = store.snapshot(source, label="v1")
    _rewrite(source / "f1.bin", b"version two")
    v2 = store.snapshot(source, label="v2")
    _rewrite(source / "f1.bin", b"version three")
    v3 = store.snapshot(source, label="v3")
    assert store.delete_snapshot(v2) is True
    report = store.gc()
    assert report == {
        "removed_blobs": 1,
        "freed_bytes": len(b"version two"),
        "kept_blobs": 3,
    }
    assert store.verify()["ok"] is True
    for sid, content in ((v1, b"version one"), (v3, b"version three")):
        target = tmp_path / f"restore-{sid[:8]}"
        store.restore(sid, target)
        assert (target / "f1.bin").read_bytes() == content
        assert (target / "shared.bin").read_bytes() == b"shared across all"


@SYMLINKS
def test_restore_preserves_mode_mtime_dirs_and_symlinks(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    stamp_one = 1_700_000_000_000_000_000
    stamp_two = 1_700_000_123_000_000_000
    _write(source / "data.bin", b"payload")
    os.utime(source / "data.bin", ns=(stamp_one, stamp_one))
    mode = 0o640 if os.name == "posix" else 0o444
    os.chmod(source / "data.bin", mode)
    _write(source / "sub" / "nested.txt", b"nested")
    os.utime(source / "sub" / "nested.txt", ns=(stamp_two, stamp_two))
    (source / "empty-dir" / "deeper").mkdir(parents=True)
    os.symlink("data.bin", source / "link-file")
    os.symlink("sub", source / "link-dir")
    os.symlink("missing-target", source / "broken-link")
    os.symlink("cycle-b", source / "cycle-a")
    os.symlink("cycle-a", source / "cycle-b")
    _write(source / "\u6570\u636e \u6587\u4ef6.txt", "\u4f60\u597d".encode("utf-8"))
    store, store_root = _new_store(tmp_path)
    sid = store.snapshot(source)
    manifest = _manifest(store_root, sid)
    assert sid == scan_state(source)["id"]
    target = tmp_path / "restored"
    counts = store.restore(sid, target)
    assert counts == {"files": 3, "symlinks": 5, "dirs": len(manifest["dirs"])}
    ok, detail = compare_tree(target, manifest["dirs"], manifest["entries"])
    assert ok, detail
    assert os.stat(target / "data.bin").st_mtime_ns == stamp_one
    assert os.stat(target / "sub" / "nested.txt").st_mtime_ns == stamp_two
    restored_mode = stat.S_IMODE(os.stat(target / "data.bin").st_mode)
    if os.name == "posix":
        assert restored_mode == mode
    else:
        assert (restored_mode & 0o222 == 0) == (mode & 0o222 == 0)
    assert os.readlink(target / "link-file") == "data.bin"
    assert os.readlink(target / "link-dir") == "sub"
    assert os.readlink(target / "broken-link") == "missing-target"
    assert os.readlink(target / "cycle-a") == "cycle-b"
    assert os.readlink(target / "cycle-b") == "cycle-a"
    assert (target / "sub" / "nested.txt").read_bytes() == b"nested"
    assert (target / "empty-dir" / "deeper").is_dir()
    assert (target / "\u6570\u636e \u6587\u4ef6.txt").read_bytes() == "\u4f60\u597d".encode("utf-8")
    other = SnapshotStore(tmp_path / "store2")
    assert other.snapshot(target) == sid


def test_verify_detects_corruption_and_gc_cleans_orphans(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _write(source / "a.txt", b"alpha" * 10)
    _write(source / "b.txt", b"bravo" * 10)
    store, store_root = _new_store(tmp_path)
    sid = store.snapshot(source)
    manifest = _manifest(store_root, sid)
    blobs = {entry["path"]: entry["blob"] for entry in manifest["entries"]}
    assert store.verify() == {"ok": True, "snapshots": 1, "blobs": 2, "problems": []}
    object_path = store_root / "objects" / blobs["a.txt"]
    original = object_path.read_bytes()
    object_path.write_bytes(b"X" + original[1:])
    broken = store.verify()
    assert broken["ok"] is False and broken["snapshots"] == 1
    assert any(blobs["a.txt"] in problem for problem in broken["problems"])
    object_path.write_bytes(original)
    assert store.verify()["ok"] is True
    object_path.unlink()
    missing = store.verify()
    assert missing["ok"] is False
    assert any(blobs["a.txt"] in problem for problem in missing["problems"])
    with pytest.raises(CorruptStoreError):
        store.restore(sid, tmp_path / "restore-missing")
    object_path.write_bytes(original)
    assert store.verify()["ok"] is True
    manifest_path = store_root / "snapshots" / f"{sid}.json"
    original_manifest = manifest_path.read_text(encoding="utf-8")
    tampered = json.loads(original_manifest)
    fields = {entry["path"]: entry for entry in tampered["entries"]}
    fields["a.txt"]["mode"] = 0o600 if fields["a.txt"]["mode"] != 0o600 else 0o644
    manifest_path.write_text(json.dumps(tampered), encoding="utf-8")
    assert store.verify()["ok"] is False
    with pytest.raises(CorruptStoreError):
        store.diff(sid, sid)
    with pytest.raises(CorruptStoreError):
        store.list_snapshots()
    with pytest.raises(CorruptStoreError):
        store.stats()
    with pytest.raises(CorruptStoreError):
        store.restore(sid, tmp_path / "restore-corrupt")
    manifest_path.write_text(original_manifest, encoding="utf-8")
    assert store.verify()["ok"] is True
    orphan = store_root / "objects" / ("f" * 64)
    orphan.write_bytes(b"not a real object")
    unreferenced = b"unreferenced valid bytes"
    (store_root / "objects" / hashlib.sha256(unreferenced).hexdigest()).write_bytes(unreferenced)
    assert store.verify()["ok"] is True
    assert store.stats()["blobs"] == 4
    report = store.gc()
    assert report["removed_blobs"] == 2
    assert report["freed_bytes"] == len(b"not a real object") + len(unreferenced)
    assert not orphan.exists()
    assert store.verify()["ok"] is True


def test_idempotent_snapshot_preserves_manifest_objects_and_label(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _write(source / "a.txt", b"alpha")
    store, store_root = _new_store(tmp_path)
    first = store.snapshot(source, label="one")
    manifest_path = store_root / "snapshots" / f"{first}.json"
    before_text = manifest_path.read_text(encoding="utf-8")
    before_objects = sorted(os.listdir(store_root / "objects"))
    second = store.snapshot(source, label="two")
    assert second == first
    assert manifest_path.read_text(encoding="utf-8") == before_text
    assert sorted(os.listdir(store_root / "objects")) == before_objects
    rows = store.list_snapshots()
    assert len(rows) == 1
    assert rows[0]["label"] == "one"
    assert rows[0]["id"] == first
    assert store.stats()["snapshots"] == 1
    assert store.stats()["blobs"] == 1


def test_incremental_survives_index_removal_and_reopen(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _write(source / "a.bin", b"A" * 128)
    _write(source / "b.bin", b"B" * 128)
    store_root = tmp_path / "store"
    store = SnapshotStore(store_root)
    first = store.snapshot(source)
    shutil.rmtree(store_root / "index", ignore_errors=True)
    reopened = SnapshotStore(store_root)
    _rewrite(source / "a.bin", b"C" * 128)
    expected = scan_state(source)
    second = reopened.snapshot(source)
    assert second == expected["id"]
    assert second != first
    assert reopened.diff(first, second)["modified"] == ["a.bin"]
    entry = _file_entries(_manifest(store_root, second))["a.bin"]
    assert entry["blob"] == hashlib.sha256(b"C" * 128).hexdigest()
    target = tmp_path / "restored"
    reopened.restore(second, target)
    assert (target / "a.bin").read_bytes() == b"C" * 128
    assert (target / "b.bin").read_bytes() == b"B" * 128
    assert reopened.verify()["ok"] is True


def test_incremental_snapshot_does_not_reference_deleted_object(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _write(source / "cached.bin", b"cached content")
    _write(source / "other.bin", b"other content")
    store, store_root = _new_store(tmp_path)
    sid = store.snapshot(source)
    manifest = _manifest(store_root, sid)
    blob = _file_entries(manifest)["cached.bin"]["blob"]
    object_path = store_root / "objects" / blob
    object_path.unlink()
    assert store.verify()["ok"] is False
    try:
        again = store.snapshot(source)
    except SnapshotError:
        # Raising is allowed by the contract; the key invariant is that no
        # snapshot referring to the missing object may be reported as healthy.
        assert store.verify()["ok"] is False
    else:
        assert again == sid
        assert object_path.is_file()
        assert store.verify()["ok"] is True
        restored = tmp_path / "restored"
        store.restore(sid, restored)
        assert (restored / "cached.bin").read_bytes() == b"cached content"
        assert (restored / "other.bin").read_bytes() == b"other content"


def test_restore_rejects_overlap_and_nonempty_target(tmp_path: Path) -> None:
    source = tmp_path / "source"
    source.mkdir()
    _write(source / "a.txt", b"alpha")
    store, store_root = _new_store(tmp_path)
    sid = store.snapshot(source)
    with pytest.raises(RestoreError):
        store.restore(sid, store_root / "inside")
    with pytest.raises(RestoreError):
        store.restore(sid, tmp_path)
    busy = tmp_path / "busy"
    busy.mkdir()
    _write(busy / "keep.txt", b"keep")
    with pytest.raises(RestoreError):
        store.restore(sid, busy)
    with pytest.raises(RestoreError):
        store.restore(sid, busy / "keep.txt")
    assert (busy / "keep.txt").read_bytes() == b"keep"
    with pytest.raises(SnapshotError):
        store.snapshot("0" * 64)
