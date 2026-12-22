"""Regression tests for the optimised STRATA implementation.

They cover the semantics that are easy to break while adding a metadata cache,
hash-map diff, reachable-set GC and bulk restore: same-size rewrites, mtime-only
changes, permission changes, cross-source cache isolation, dedup/GC safety,
restored metadata, corruption detection and the restore→snapshot round trip.
"""

from __future__ import annotations

import json
import os
import stat
from pathlib import Path

import pytest
from reference_oracle import compare_tree, diff_maps, scan_state, tree_maps
from strata import CorruptStoreError, SnapshotError, SnapshotStore

SYMLINKS = pytest.mark.skipif(
    not hasattr(os, "symlink") or os.name != "posix", reason="symlinks need POSIX support"
)


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def _rewrite(path: Path, data: bytes) -> None:
    """Rewrite a file and guarantee that its mtime_ns advances."""
    before = path.stat().st_mtime_ns
    _write(path, data)
    after = path.stat().st_mtime_ns
    if after == before:
        stamp = before + 2_000_000
        os.utime(path, ns=(stamp, stamp))


def _manifest(store: SnapshotStore, sid: str) -> dict:
    return json.loads((store.root / "snapshots" / f"{sid}.json").read_text(encoding="utf-8"))


def _empty_diff() -> dict[str, list[str]]:
    return {"added": [], "removed": [], "modified": [], "type_changed": []}


def test_same_size_rewrite_with_new_mtime_is_captured(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "f.bin", b"A" * 64)
    store = SnapshotStore(tmp_path / "store")
    first = store.snapshot(src)
    _rewrite(src / "f.bin", b"B" * 64)
    expected = scan_state(src)
    second = store.snapshot(src)
    assert second == expected["id"]
    assert second != first
    assert store.diff(first, second)["modified"] == ["f.bin"]
    assert store.stats()["blobs"] == 2
    store.restore(first, tmp_path / "r1")
    store.restore(second, tmp_path / "r2")
    assert (tmp_path / "r1" / "f.bin").read_bytes() == b"A" * 64
    assert (tmp_path / "r2" / "f.bin").read_bytes() == b"B" * 64


def test_touch_only_changes_id_but_not_diff(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "a.txt", b"alpha")
    store = SnapshotStore(tmp_path / "store")
    first = store.snapshot(src)
    info = os.stat(src / "a.txt")
    stamp = info.st_mtime_ns + 5_000_000
    os.utime(src / "a.txt", ns=(stamp, stamp))
    second = store.snapshot(src)
    assert second == scan_state(src)["id"]
    assert second != first
    assert store.diff(first, second) == _empty_diff()
    assert len(os.listdir(store.root / "objects")) == 1


def test_mode_change_is_modified_and_restored(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "a.txt", b"alpha")
    store = SnapshotStore(tmp_path / "store")
    first = store.snapshot(src)
    target_mode = 0o640 if os.name == "posix" else 0o444
    os.chmod(src / "a.txt", target_mode)
    expected = scan_state(src)
    second = store.snapshot(src)
    assert second == expected["id"]
    assert store.diff(first, second)["modified"] == ["a.txt"]
    restored = tmp_path / "restored"
    store.restore(second, restored)
    restored_mode = stat.S_IMODE(os.stat(restored / "a.txt").st_mode)
    if os.name == "posix":
        assert restored_mode == target_mode
    else:
        assert (restored_mode & 0o222 == 0) == (target_mode & 0o222 == 0)
    assert SnapshotStore(tmp_path / "store2").snapshot(restored) == second


def test_cross_source_stat_cache_does_not_leak(tmp_path: Path) -> None:
    tree_a = tmp_path / "tree-a"
    tree_b = tmp_path / "tree-b"
    stamp = 1_700_000_000_000_000_000
    for tree, payload in ((tree_a, b"A" * 256), (tree_b, b"B" * 256)):
        _write(tree / "pkg" / "same.bin", payload)
        os.utime(tree / "pkg" / "same.bin", ns=(stamp, stamp))
    store = SnapshotStore(tmp_path / "store")
    sid_a = store.snapshot(tree_a)
    sid_b = store.snapshot(tree_b)
    assert sid_a == scan_state(tree_a)["id"]
    assert sid_b == scan_state(tree_b)["id"]
    store.restore(sid_a, tmp_path / "r-a")
    store.restore(sid_b, tmp_path / "r-b")
    assert (tmp_path / "r-a" / "pkg" / "same.bin").read_bytes() == b"A" * 256
    assert (tmp_path / "r-b" / "pkg" / "same.bin").read_bytes() == b"B" * 256


def test_incremental_mixed_changes_match_oracle(tmp_path: Path) -> None:
    src = tmp_path / "src"
    for index in range(20):
        _write(src / f"d{index % 3}" / f"f{index:02d}.bin", f"content-{index}".encode())
    (src / "empty-a").mkdir()
    (src / "empty-b").mkdir()
    store = SnapshotStore(tmp_path / "store")
    state1 = scan_state(src)
    first = store.snapshot(src)
    _rewrite(src / "d0" / "f00.bin", b"X" * len(b"content-0"))
    _write(src / "d1" / "new.bin", b"new file")
    (src / "d2" / "f02.bin").unlink()
    os.replace(src / "d1" / "f01.bin", src / "d1" / "f01-renamed.bin")
    (src / "empty-a").rmdir()
    (src / "empty-c" / "nested").mkdir(parents=True)
    state2 = scan_state(src)
    second = store.snapshot(src)
    assert first == state1["id"]
    assert second == state2["id"]
    expected = diff_maps(
        tree_maps(state1["dirs"], state1["entries"]),
        tree_maps(state2["dirs"], state2["entries"]),
    )
    assert store.diff(first, second) == expected
    target = tmp_path / "restored"
    store.restore(second, target)
    ok, detail = compare_tree(target, state2["dirs"], state2["entries"])
    assert ok, detail


def test_dedup_and_gc_preserve_objects_needed_by_older_snapshots(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "old.bin", b"OLD" * 20)
    store = SnapshotStore(tmp_path / "store")
    s1 = store.snapshot(src)
    (src / "old.bin").unlink()
    _write(src / "new.bin", b"NEW" * 20)
    s2 = store.snapshot(src)
    _rewrite(src / "new.bin", b"NEWER" * 20)
    s3 = store.snapshot(src)
    assert len(os.listdir(store.root / "objects")) == 3
    report = store.gc()
    assert report["removed_blobs"] == 0
    assert report["kept_blobs"] == 3
    assert store.verify()["ok"] is True
    state1 = {"dirs": [], "entries": _manifest(store, s1)["entries"]}
    store.restore(s1, tmp_path / "r1")
    ok, detail = compare_tree(tmp_path / "r1", state1["dirs"], state1["entries"])
    assert ok, detail
    store.restore(s3, tmp_path / "r3")
    assert (tmp_path / "r3" / "new.bin").read_bytes() == b"NEWER" * 20
    store.delete_snapshot(s2)
    removed = store.gc()
    assert removed["removed_blobs"] == 1
    assert removed["kept_blobs"] == 2
    assert store.verify()["ok"] is True
    assert store.diff(s1, s3)["added"] == ["new.bin"]
    assert store.diff(s1, s3)["removed"] == ["old.bin"]
    assert store.diff(s1, s3)["modified"] == []


def test_restore_restores_mode_mtime_and_roundtrips(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "a.txt", b"alpha")
    _write(src / "d" / "b.bin", bytes(range(128)))
    (src / "empty").mkdir()
    if os.name == "posix":
        os.chmod(src / "a.txt", 0o640)
    store = SnapshotStore(tmp_path / "store")
    state = scan_state(src)
    sid = store.snapshot(src)
    target = tmp_path / "restored"
    store.restore(sid, target)
    ok, detail = compare_tree(target, state["dirs"], state["entries"])
    assert ok, detail
    other = SnapshotStore(tmp_path / "store2")
    assert other.snapshot(target) == sid


def test_verify_detects_corrupt_and_missing_objects(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "a.txt", b"alpha" * 20)
    store = SnapshotStore(tmp_path / "store")
    sid = store.snapshot(src)
    blob = _manifest(store, sid)["entries"][0]["blob"]
    object_path = store.root / "objects" / blob
    original = object_path.read_bytes()
    object_path.write_bytes(b"X" + original[1:])
    broken = store.verify()
    assert broken["ok"] is False
    assert any(blob in problem for problem in broken["problems"])
    object_path.unlink()
    missing = store.verify()
    assert missing["ok"] is False
    with pytest.raises(CorruptStoreError):
        store.restore(sid, tmp_path / "restore-missing")
    object_path.write_bytes(original)
    assert store.verify()["ok"] is True


def test_idempotent_snapshot_and_roundtrip(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "a.txt", b"alpha")
    _write(src / "b.txt", b"bravo")
    store = SnapshotStore(tmp_path / "store")
    sid = store.snapshot(src, label="one")
    before = (store.root / "snapshots" / f"{sid}.json").read_bytes()
    again = store.snapshot(src, label="two")
    assert again == sid
    assert (store.root / "snapshots" / f"{sid}.json").read_bytes() == before
    rows = store.list_snapshots()
    assert len(rows) == 1
    assert rows[0]["label"] == "one"
    assert rows[0]["entries"] == 2
    target = tmp_path / "restored"
    store.restore(sid, target)
    assert SnapshotStore(tmp_path / "store2").snapshot(target) == sid


@SYMLINKS
def test_symlinks_are_recorded_not_followed(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "real.txt", b"real")
    (src / "dir").mkdir()
    _write(src / "dir" / "inner.txt", b"inner")
    os.symlink("real.txt", src / "link-file")
    os.symlink("dir", src / "link-dir")
    os.symlink("missing-target", src / "broken")
    os.symlink("cycle-b", src / "cycle-a")
    os.symlink("cycle-a", src / "cycle-b")
    state = scan_state(src)
    store = SnapshotStore(tmp_path / "store")
    sid = store.snapshot(src)
    assert sid == state["id"]
    manifest = _manifest(store, sid)
    targets = {e["path"]: e["target"] for e in manifest["entries"] if e["kind"] == "symlink"}
    assert targets["link-dir"] == "dir"
    assert targets["broken"] == "missing-target"
    assert targets["cycle-a"] == "cycle-b"
    restored = tmp_path / "restored"
    store.restore(sid, restored)
    ok, detail = compare_tree(restored, state["dirs"], state["entries"])
    assert ok, detail
    assert os.readlink(restored / "link-dir") == "dir"


def test_error_contracts_are_preserved(tmp_path: Path) -> None:
    src = tmp_path / "src"
    _write(src / "a.txt", b"alpha")
    store = SnapshotStore(tmp_path / "store")
    sid = store.snapshot(src)
    with pytest.raises(SnapshotError):
        store.snapshot(tmp_path / "missing")
    with pytest.raises(SnapshotError):
        store.snapshot(store.root)
    with pytest.raises(SnapshotError):
        store.restore("0" * 64, tmp_path / "nowhere")
    busy = tmp_path / "busy"
    busy.mkdir()
    _write(busy / "keep.txt", b"keep")
    with pytest.raises(Exception):
        store.restore(sid, busy)
    assert store.delete_snapshot("bad-id") is False
    assert store.delete_snapshot("0" * 64) is False
