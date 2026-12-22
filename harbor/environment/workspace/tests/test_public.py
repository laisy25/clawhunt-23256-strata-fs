"""Public acceptance tests for the STRATA snapshot store.

These tests pin the externally observable contract in ``docs/SPEC.md``.  They
are protected: do not edit them.  Hidden acceptance uses the same contract with
additional edge cases, randomised trees and larger workloads.
"""

from __future__ import annotations

import hashlib
import json
import os
import stat
import time
from pathlib import Path

import pytest
from reference_oracle import compare_tree, diff_maps, scan_state, tree_maps

from strata import (
    CorruptStoreError,
    RestoreError,
    SnapshotError,
    SnapshotStore,
    StoreConfig,
    StrataError,
)


def _symlink_supported() -> bool:
    probe_dir = Path(os.environ.get("TEMP", os.environ.get("TMP", ".")))
    if not probe_dir.is_dir():
        return False
    target = probe_dir / f"strata-symlink-probe-{os.getpid()}"
    link = probe_dir / f"strata-symlink-probe-link-{os.getpid()}"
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


def _build_sample(root: Path) -> dict[str, bytes]:
    """Create a mixed tree and return the expected file contents."""
    files = {
        "a.txt": b"alpha\n",
        "sub/b.bin": bytes(range(256)),
        "sub/deep/c.txt": b"gamma" * 40,
        "empty.dat": b"",
        "dup/one.bin": b"same-content" * 30,
        "dup/two.bin": b"same-content" * 30,
        "unicode/\u6570\u636e \u6587\u4ef6.txt": "你好, STRATA\n".encode("utf-8"),
        "space name.txt": b"spaces are fine",
    }
    for relative, data in files.items():
        _write(root / relative, data)
    (root / "empty-dir").mkdir(parents=True, exist_ok=True)
    (root / "sub" / "nested-empty").mkdir(parents=True, exist_ok=True)
    return files


@pytest.fixture()
def store_path(tmp_path: Path) -> Path:
    return tmp_path / "store"


@pytest.fixture()
def source_path(tmp_path: Path) -> Path:
    root = tmp_path / "source"
    root.mkdir()
    return root


def test_exports_and_error_hierarchy() -> None:
    assert issubclass(SnapshotError, StrataError)
    assert issubclass(RestoreError, StrataError)
    assert issubclass(CorruptStoreError, StrataError)


def test_store_config_validation(tmp_path: Path) -> None:
    config = StoreConfig(tmp_path / "s")
    assert config.root == tmp_path / "s"
    assert StoreConfig(str(tmp_path / "s")).root == tmp_path / "s"
    with pytest.raises(ValueError):
        StoreConfig("")
    with pytest.raises(ValueError):
        StoreConfig("   ")
    with pytest.raises(TypeError):
        StoreConfig(123)  # type: ignore[arg-type]
    with pytest.raises(AttributeError):
        config.root = tmp_path  # type: ignore[misc]


def test_store_layout_and_reopen(store_path: Path) -> None:
    store = SnapshotStore(StoreConfig(store_path))
    assert store.root == store_path
    assert (store_path / "strata.json").is_file()
    assert json.loads((store_path / "strata.json").read_text(encoding="utf-8")) == {"version": 1}
    for name in ("objects", "snapshots", "tmp"):
        assert (store_path / name).is_dir()
    reopened = SnapshotStore(store_path)
    assert reopened.verify() == {"ok": True, "snapshots": 0, "blobs": 0, "problems": []}
    assert reopened.stats() == {
        "snapshots": 0,
        "blobs": 0,
        "blob_bytes": 0,
        "logical_bytes": 0,
        "metadata_bytes": 0,
    }


def test_snapshot_matches_canonical_contract(store_path: Path, source_path: Path) -> None:
    _build_sample(source_path)
    store = SnapshotStore(store_path)
    expected = scan_state(source_path)
    sid = store.snapshot(source_path, label="first")
    assert sid == expected["id"]
    assert len(sid) == 64 and set(sid) <= set("0123456789abcdef")
    manifest = _manifest(store_path, sid)
    assert manifest["version"] == 1
    assert manifest["id"] == sid
    assert manifest["label"] == "first"
    assert manifest["dirs"] == expected["dirs"]
    assert manifest["entries"] == expected["entries"]
    assert manifest["source"] == str(source_path.resolve())
    parsed = time.strptime(manifest["created_at"][:19], "%Y-%m-%dT%H:%M:%S")
    assert parsed.tm_year >= 2024


def test_snapshot_rejects_bad_sources(store_path: Path, source_path: Path) -> None:
    store = SnapshotStore(store_path)
    _write(source_path / "f.txt", b"x")
    with pytest.raises(SnapshotError):
        store.snapshot(source_path / "missing")
    with pytest.raises(SnapshotError):
        store.snapshot(source_path / "f.txt")
    with pytest.raises(SnapshotError):
        store.snapshot(store_path)
    with pytest.raises(SnapshotError):
        store.snapshot(store_path.parent)
    with pytest.raises(SnapshotError):
        store.snapshot(source_path, label=123)  # type: ignore[arg-type]
    assert store.list_snapshots() == []
    assert store.verify()["ok"] is True


def test_snapshot_is_idempotent(store_path: Path, source_path: Path) -> None:
    _write(source_path / "a.txt", b"alpha")
    store = SnapshotStore(store_path)
    first = store.snapshot(source_path, label="one")
    manifest_before = _manifest(store_path, first)
    objects_before = sorted(os.listdir(store_path / "objects"))
    time.sleep(0.01)
    again = store.snapshot(source_path, label="two")
    assert again == first
    assert store.list_snapshots()[0]["label"] == "one"
    assert _manifest(store_path, first) == manifest_before
    assert sorted(os.listdir(store_path / "objects")) == objects_before
    assert len(store.list_snapshots()) == 1


def test_dedup_counts(store_path: Path, source_path: Path) -> None:
    files = _build_sample(source_path)
    store = SnapshotStore(store_path)
    sid = store.snapshot(source_path)
    stats = store.stats()
    unique = {hashlib.sha256(data).hexdigest(): len(data) for data in files.values()}
    assert stats["snapshots"] == 1
    assert stats["blobs"] == len(unique)
    assert stats["blob_bytes"] == sum(unique.values())
    expected_logical = sum(entry["size"] for entry in _manifest(store_path, sid)["entries"])
    assert stats["logical_bytes"] == expected_logical
    assert stats["metadata_bytes"] == (store_path / "snapshots" / f"{sid}.json").stat().st_size


def test_incremental_snapshot_matches_oracle(store_path: Path, source_path: Path) -> None:
    _build_sample(source_path)
    store = SnapshotStore(store_path)
    first = store.snapshot(source_path, label="v1")
    _rewrite(source_path / "a.txt", b"alpha changed")
    _rewrite(source_path / "sub" / "b.bin", b"B" * 300)
    _write(source_path / "sub" / "new.txt", b"new file")
    (source_path / "empty.dat").unlink()
    (source_path / "dup" / "two.bin").unlink()
    (source_path / "extra-dir" / "nested").mkdir(parents=True)
    _write(source_path / "extra-dir" / "nested" / "x.txt", b"x")
    expected_after = scan_state(source_path)
    second = store.snapshot(source_path, label="v2")
    assert second == expected_after["id"]
    assert second != first
    diff = store.diff(first, second)
    expected_diff = diff_maps(
        tree_maps(*_pair(store_path, first)),
        tree_maps(expected_after["dirs"], expected_after["entries"]),
    )
    assert diff == expected_diff
    assert diff == {
        "added": ["extra-dir/nested/x.txt", "sub/new.txt"],
        "removed": ["dup/two.bin", "empty.dat"],
        "modified": ["a.txt", "sub/b.bin"],
        "type_changed": [],
    }


def test_same_size_edit_is_captured(store_path: Path, source_path: Path) -> None:
    _write(source_path / "f.bin", b"A" * 64)
    store = SnapshotStore(store_path)
    first = store.snapshot(source_path)
    _rewrite(source_path / "f.bin", b"B" * 64)
    second = store.snapshot(source_path)
    assert second == scan_state(source_path)["id"]
    assert store.diff(first, second)["modified"] == ["f.bin"]
    target = source_path.parent / "restored"
    store.restore(second, target)
    assert (target / "f.bin").read_bytes() == b"B" * 64
    assert store.stats()["blobs"] == 2


def test_touch_only_is_not_modified(store_path: Path, source_path: Path) -> None:
    _write(source_path / "a.txt", b"alpha")
    store = SnapshotStore(store_path)
    first = store.snapshot(source_path)
    info = os.stat(source_path / "a.txt")
    stamp = info.st_mtime_ns + 5_000_000
    os.utime(source_path / "a.txt", ns=(stamp, stamp))
    second = store.snapshot(source_path)
    assert second != first
    assert store.diff(first, second) == {
        "added": [],
        "removed": [],
        "modified": [],
        "type_changed": [],
    }
    assert store.stats()["blobs"] == 1


def test_mode_change_is_modified(store_path: Path, source_path: Path) -> None:
    _write(source_path / "a.txt", b"alpha")
    store = SnapshotStore(store_path)
    first = store.snapshot(source_path)
    before_mode = stat.S_IMODE(os.stat(source_path / "a.txt").st_mode)
    target_mode = 0o444 if os.name != "posix" else (0o640 if before_mode != 0o640 else 0o644)
    os.chmod(source_path / "a.txt", target_mode)
    second = store.snapshot(source_path)
    assert store.diff(first, second)["modified"] == ["a.txt"]
    restored = source_path.parent / "restored-mode"
    store.restore(second, restored)
    restored_mode = stat.S_IMODE(os.stat(restored / "a.txt").st_mode)
    if os.name == "posix":
        assert restored_mode == target_mode
    else:
        assert (restored_mode & 0o222 == 0) == (target_mode & 0o222 == 0)


def test_restore_roundtrip(store_path: Path, source_path: Path) -> None:
    _build_sample(source_path)
    store = SnapshotStore(store_path)
    sid = store.snapshot(source_path)
    manifest = _manifest(store_path, sid)
    target = source_path.parent / "restored"
    counts = store.restore(sid, target)
    assert counts == {
        "files": sum(1 for e in manifest["entries"] if e["kind"] == "file"),
        "symlinks": 0,
        "dirs": len(manifest["dirs"]),
    }
    ok, detail = compare_tree(target, manifest["dirs"], manifest["entries"])
    assert ok, detail
    assert (target / "empty-dir").is_dir()
    another_store = SnapshotStore(source_path.parent / "store2" / "nested")
    assert another_store.snapshot(target) == sid


def test_restore_rejects_bad_targets(store_path: Path, source_path: Path) -> None:
    _write(source_path / "a.txt", b"alpha")
    store = SnapshotStore(store_path)
    sid = store.snapshot(source_path)
    with pytest.raises(SnapshotError):
        store.restore("0" * 64, source_path.parent / "nowhere")
    with pytest.raises(SnapshotError):
        store.restore("not-an-id", source_path.parent / "nowhere")
    busy = source_path.parent / "busy"
    busy.mkdir()
    (busy / "keep.txt").write_text("keep", encoding="utf-8")
    with pytest.raises(RestoreError):
        store.restore(sid, busy)
    with pytest.raises(RestoreError):
        store.restore(sid, busy / "keep.txt")
    with pytest.raises(RestoreError):
        store.restore(sid, store_path / "restored")
    assert (busy / "keep.txt").read_text(encoding="utf-8") == "keep"


@SYMLINKS
def test_symlinks_are_recorded_not_followed(store_path: Path, source_path: Path) -> None:
    _write(source_path / "real.txt", b"real")
    (source_path / "dir").mkdir()
    _write(source_path / "dir" / "inner.txt", b"inner")
    os.symlink("real.txt", source_path / "link-file")
    os.symlink("dir", source_path / "link-dir")
    os.symlink("missing-target", source_path / "link-broken")
    os.symlink("cycle-b", source_path / "cycle-a")
    os.symlink("cycle-a", source_path / "cycle-b")
    expected = scan_state(source_path)
    store = SnapshotStore(store_path)
    sid = store.snapshot(source_path)
    assert sid == expected["id"]
    manifest = _manifest(store_path, sid)
    links = {e["path"]: e["target"] for e in manifest["entries"] if e["kind"] == "symlink"}
    assert links == {
        "link-file": "real.txt",
        "link-dir": "dir",
        "link-broken": "missing-target",
        "cycle-a": "cycle-b",
        "cycle-b": "cycle-a",
    }
    target = source_path.parent / "restored-links"
    counts = store.restore(sid, target)
    assert counts["symlinks"] == 5
    assert os.readlink(target / "link-dir") == "dir"
    assert os.readlink(target / "link-broken") == "missing-target"
    assert (target / "real.txt").read_bytes() == b"real"
    assert (target / "dir" / "inner.txt").read_bytes() == b"inner"
    ok, detail = compare_tree(target, manifest["dirs"], manifest["entries"])
    assert ok, detail


@SYMLINKS
def test_diff_type_changes(store_path: Path, source_path: Path) -> None:
    _write(source_path / "becomes-link", b"file")
    os.symlink("target", source_path / "becomes-file")
    _write(source_path / "stays.txt", b"one")
    store = SnapshotStore(store_path)
    first = store.snapshot(source_path)
    (source_path / "becomes-link").unlink()
    os.symlink("now-a-link", source_path / "becomes-link")
    (source_path / "becomes-file").unlink()
    _write(source_path / "becomes-file", b"now a file")
    _rewrite(source_path / "stays.txt", b"two")
    second = store.snapshot(source_path)
    expected = diff_maps(
        tree_maps(*_pair(store_path, first)), tree_maps(*_pair(store_path, second))
    )
    assert store.diff(first, second) == expected
    assert store.diff(first, second) == {
        "added": [],
        "removed": [],
        "modified": ["stays.txt"],
        "type_changed": ["becomes-file", "becomes-link"],
    }


def test_snapshot_isolation(store_path: Path, source_path: Path) -> None:
    _write(source_path / "a.txt", b"original")
    store = SnapshotStore(store_path)
    sid = store.snapshot(source_path)
    _write(source_path / "a.txt", b"mutated")
    _write(source_path / "b.txt", b"later")
    target = source_path.parent / "restored-isolation"
    store.restore(sid, target)
    assert (target / "a.txt").read_bytes() == b"original"
    assert not (target / "b.txt").exists()


def test_delete_and_gc(store_path: Path, source_path: Path) -> None:
    _write(source_path / "shared.txt", b"shared")
    _write(source_path / "only-v1.txt", b"only in v1")
    store = SnapshotStore(store_path)
    first = store.snapshot(source_path)
    (source_path / "only-v1.txt").unlink()
    _write(source_path / "only-v2.txt", b"only in v2")
    second = store.snapshot(source_path)
    assert store.stats()["blobs"] == 3
    assert store.delete_snapshot(first) is True
    assert store.delete_snapshot(first) is False
    assert store.delete_snapshot("0" * 64) is False
    assert store.delete_snapshot("bad-id") is False
    report = store.gc()
    assert report == {"removed_blobs": 1, "freed_bytes": len(b"only in v1"), "kept_blobs": 2}
    assert store.gc() == {"removed_blobs": 0, "freed_bytes": 0, "kept_blobs": 2}
    assert store.verify()["ok"] is True
    target = source_path.parent / "restored-after-gc"
    store.restore(second, target)
    assert (target / "shared.txt").read_bytes() == b"shared"
    assert (target / "only-v2.txt").read_bytes() == b"only in v2"
    with pytest.raises(SnapshotError):
        store.restore(first, source_path.parent / "gone")


def test_verify_detects_corruption(store_path: Path, source_path: Path) -> None:
    _write(source_path / "a.txt", b"alpha" * 10)
    _write(source_path / "b.txt", b"bravo" * 10)
    store = SnapshotStore(store_path)
    sid = store.snapshot(source_path)
    manifest = _manifest(store_path, sid)
    blobs = {e["path"]: e["blob"] for e in manifest["entries"] if e["kind"] == "file"}
    assert store.verify()["ok"] is True
    object_path = store_path / "objects" / blobs["a.txt"]
    original = object_path.read_bytes()
    object_path.write_bytes(b"X" + original[1:])
    broken = store.verify()
    assert broken["ok"] is False
    assert any(blobs["a.txt"] in problem for problem in broken["problems"])
    object_path.write_bytes(original)
    assert store.verify()["ok"] is True
    object_path.unlink()
    missing = store.verify()
    assert missing["ok"] is False and missing["problems"]
    with pytest.raises(CorruptStoreError):
        store.restore(sid, source_path.parent / "restored-missing")


def test_verify_detects_manifest_tampering(store_path: Path, source_path: Path) -> None:
    _write(source_path / "a.txt", b"alpha")
    store = SnapshotStore(store_path)
    sid = store.snapshot(source_path)
    path = store_path / "snapshots" / f"{sid}.json"
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["entries"][0]["mode"] = 0o600
    path.write_text(json.dumps(manifest), encoding="utf-8")
    report = store.verify()
    assert report["ok"] is False and report["problems"]
    with pytest.raises(CorruptStoreError):
        store.diff(sid, sid)
    with pytest.raises(CorruptStoreError):
        store.list_snapshots()
    with pytest.raises(CorruptStoreError):
        store.stats()


def test_stats_and_list(store_path: Path, source_path: Path) -> None:
    _write(source_path / "a.txt", b"alpha")
    store = SnapshotStore(store_path)
    first = store.snapshot(source_path, label="v1")
    _write(source_path / "b.txt", b"beta")
    second = store.snapshot(source_path, label="v2")
    rows = store.list_snapshots()
    assert [row["id"] for row in rows] == [first, second]
    assert [row["label"] for row in rows] == ["v1", "v2"]
    assert rows[0]["entries"] == 1 and rows[0]["dirs"] == 0 and rows[0]["logical_bytes"] == 5
    assert rows[1]["entries"] == 2 and rows[1]["logical_bytes"] == 9
    stats = store.stats()
    assert stats["snapshots"] == 2
    assert stats["logical_bytes"] == 14
    assert stats["blobs"] == 2
    assert stats["blob_bytes"] == 9


def test_cross_source_isolation(tmp_path: Path) -> None:
    tree_a = tmp_path / "tree-a"
    tree_b = tmp_path / "tree-b"
    tree_a.mkdir()
    tree_b.mkdir()
    stamp = 1_700_000_000_000_000_000
    (tree_a / "same.bin").write_bytes(b"A" * 256)
    (tree_b / "same.bin").write_bytes(b"B" * 256)
    for tree in (tree_a, tree_b):
        os.utime(tree / "same.bin", ns=(stamp, stamp))
    store = SnapshotStore(tmp_path / "store")
    sid_a = store.snapshot(tree_a)
    sid_b = store.snapshot(tree_b)
    assert sid_a == scan_state(tree_a)["id"]
    assert sid_b == scan_state(tree_b)["id"]
    assert sid_a != sid_b
    target_a = tmp_path / "restored-a"
    target_b = tmp_path / "restored-b"
    store.restore(sid_a, target_a)
    store.restore(sid_b, target_b)
    assert (target_a / "same.bin").read_bytes() == b"A" * 256
    assert (target_b / "same.bin").read_bytes() == b"B" * 256


def test_unicode_and_deep_paths(store_path: Path, source_path: Path) -> None:
    deep = source_path
    for level in range(8):
        deep = deep / f"level-{level}"
    deep.mkdir(parents=True)
    _write(deep / "leaf.txt", b"deep leaf")
    _write(source_path / "\u65e5\u672c\u8a9e \u30d5\u30a1\u30a4\u30eb.txt", b"japanese")
    _write(source_path / ".hidden", b"hidden")
    expected = scan_state(source_path)
    store = SnapshotStore(store_path)
    sid = store.snapshot(source_path)
    assert sid == expected["id"]
    target = source_path.parent / "restored-deep"
    store.restore(sid, target)
    ok, detail = compare_tree(target, expected["dirs"], expected["entries"])
    assert ok, detail


def test_empty_source_and_large_file(store_path: Path, source_path: Path) -> None:
    store = SnapshotStore(store_path)
    empty_id = store.snapshot(source_path)
    assert empty_id == scan_state(source_path)["id"]
    target = source_path.parent / "restored-empty"
    assert store.restore(empty_id, target) == {"files": 0, "symlinks": 0, "dirs": 0}
    assert target.is_dir()
    big = b"0123456789abcdef" * 12_500
    _write(source_path / "big.bin", big)
    _write(source_path / "small.txt", b"small")
    expected = scan_state(source_path)
    sid = store.snapshot(source_path)
    assert sid == expected["id"]
    target_big = source_path.parent / "restored-big"
    store.restore(sid, target_big)
    assert (target_big / "big.bin").read_bytes() == big
    assert (target_big / "small.txt").read_bytes() == b"small"
