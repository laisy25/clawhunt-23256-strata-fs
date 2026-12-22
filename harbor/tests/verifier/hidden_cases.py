"""Hand-written and randomised hidden scenarios for the STRATA verifier.

Every case receives the candidate ``strata`` module and a fresh temporary
directory.  Each case returns a list of named checks; the verifier aggregates
them into the correctness and incremental-consistency dimensions.
"""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path
from typing import Any, Callable

import oracle
import workloads

Check = dict[str, Any]
CaseFn = Callable[[Any, Path], list[Check]]


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _run(checks: list[Check], name: str, fn: Callable[[], tuple[bool, str]]) -> None:
    try:
        ok, detail = fn()
    except Exception as exc:  # noqa: BLE001 - every failure is reported, never raised
        ok, detail = False, f"{type(exc).__name__}: {exc}"
    checks.append({"name": name, "passed": bool(ok), "detail": "" if ok else str(detail)[:400]})


def _eq(actual: Any, expected: Any, label: str = "value") -> tuple[bool, str]:
    return actual == expected, f"{label}: expected {expected!r}, got {actual!r}"


def _raises(fn: Callable[[], Any], types: tuple[type, ...]) -> tuple[bool, str]:
    try:
        fn()
    except types:
        return True, ""
    except Exception as exc:  # noqa: BLE001 - mismatch is reported as a failed check
        return False, f"raised {type(exc).__name__}: {exc}"
    return False, "did not raise"


def _links_supported(base: Path) -> bool:
    probe = base / "symlink-probe"
    created = oracle.try_symlink("probe-target", probe)
    if created:
        try:
            probe.unlink()
        except OSError:
            pass
    return created


def _verify_ok(report: dict, snapshots: int | None = None) -> tuple[bool, str]:
    if not isinstance(report, dict):
        return False, f"verify() returned {type(report).__name__}"
    if report.get("ok") is not True:
        return False, f"verify() not ok: problems={report.get('problems')!r}"
    if report.get("problems") not in ([], ()):
        return False, f"verify() reported problems: {report.get('problems')!r}"
    if snapshots is not None and report.get("snapshots") != snapshots:
        return False, f"verify() snapshots={report.get('snapshots')} expected {snapshots}"
    return True, ""


def _empty_diff() -> dict[str, list[str]]:
    return {"added": [], "removed": [], "modified": [], "type_changed": []}


def _new(base: Path, mod: Any, name: str = "store") -> Any:
    return mod.SnapshotStore(base / name)


def _write(path: Path, data: bytes) -> None:
    oracle.write_bytes(path, data)


def _rewrite(path: Path, data: bytes) -> None:
    oracle.rewrite_bytes(path, data)


def _restore_matches(store: Any, sid: str, target: Path, state: dict[str, Any]) -> tuple[bool, str]:
    expected_dirs = state["dirs"]
    expected_entries = state["entries"]
    store.restore(sid, target)
    return oracle.compare_tree(target, expected_dirs, expected_entries)


def _manifest(store: Any, sid: str) -> dict[str, Any]:
    return oracle.read_manifest(store.root, sid)


# ---------------------------------------------------------------------------
# core correctness cases
# ---------------------------------------------------------------------------


def case_empty_tree(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    store = _new(base, mod)
    src = base / "src"
    src.mkdir()
    expected = oracle.scan_state(src)
    sid = store.snapshot(src, label="empty")

    def snapshot_ok() -> tuple[bool, str]:
        if sid != expected["id"]:
            return False, f"id {sid} != oracle {expected['id']}"
        manifest = _manifest(store, sid)
        if manifest.get("dirs") != [] or manifest.get("entries") != []:
            return (
                False,
                f"manifest not empty: {manifest.get('dirs')!r} {manifest.get('entries')!r}",
            )
        return True, ""

    _run(checks, "empty_tree:snapshot_and_id", snapshot_ok)

    def restore_ok() -> tuple[bool, str]:
        target = base / "restored"
        counts = store.restore(sid, target)
        if not target.is_dir():
            return False, "restore did not create the target directory"
        return _eq(counts, {"files": 0, "symlinks": 0, "dirs": 0}, "restore counts")

    _run(checks, "empty_tree:restore", restore_ok)
    _run(
        checks,
        "empty_tree:diff_and_verify",
        lambda: (
            store.diff(sid, sid) == _empty_diff() and _verify_ok(store.verify(), 1)[0],
            f"diff={store.diff(sid, sid)!r} verify={store.verify()!r}",
        ),
    )
    return checks


def case_basic_mixed(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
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
        _write(src / relative, data)
    (src / "empty-dir").mkdir()
    (src / "sub" / "nested-empty").mkdir()
    expected = oracle.scan_state(src)
    store = _new(base, mod)
    sid = store.snapshot(src, label="mixed")

    def manifest_ok() -> tuple[bool, str]:
        if sid != expected["id"]:
            return False, f"id {sid} != oracle {expected['id']}"
        manifest = _manifest(store, sid)
        ok, detail = _eq(manifest.get("dirs"), expected["dirs"], "dirs")
        if not ok:
            return ok, detail
        ok, detail = _eq(manifest.get("entries"), expected["entries"], "entries")
        if not ok:
            return ok, detail
        if manifest.get("version") != 1 or manifest.get("label") != "mixed":
            return False, "version/label mismatch"
        return True, ""

    _run(checks, "basic_mixed:manifest_matches_oracle", manifest_ok)

    def restore_ok() -> tuple[bool, str]:
        return _restore_matches(store, sid, base / "restored", expected)

    _run(checks, "basic_mixed:restore_matches_tree", restore_ok)

    def roundtrip_ok() -> tuple[bool, str]:
        other = _new(base, mod, "store2")
        again = other.snapshot(base / "restored")
        return _eq(again, sid, "re-snapshot id of restored tree")

    _run(checks, "basic_mixed:restore_roundtrip_id", roundtrip_ok)

    def stats_ok() -> tuple[bool, str]:
        stats = store.stats()
        unique = {oracle.sha256_bytes(data): len(data) for data in files.values()}
        checks_ok = (
            stats.get("snapshots") == 1
            and stats.get("blobs") == len(unique)
            and stats.get("blob_bytes") == sum(unique.values())
            and stats.get("logical_bytes") == sum(len(data) for data in files.values())
        )
        ok, detail = oracle.objects_are_content_addressed(store.root)
        if not ok:
            return False, detail
        return checks_ok, f"stats={stats!r} expected blobs={len(unique)}"

    _run(checks, "basic_mixed:stats_and_dedup", stats_ok)

    def verify_ok() -> tuple[bool, str]:
        return _verify_ok(store.verify(), 1)

    _run(checks, "basic_mixed:verify", verify_ok)
    return checks


def case_type_changes(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    links = _links_supported(base)
    src = base / "src"
    src.mkdir()
    _write(src / "file-to-dir", b"was a file")
    (src / "dir-to-file" / "child").mkdir(parents=True)
    _write(src / "dir-to-file" / "child" / "x.txt", b"child")
    _write(src / "stays.txt", b"one")
    if links:
        _write(src / "file-to-link", b"file body")
        os.symlink("target", src / "link-to-file")
    store = _new(base, mod)
    first_state = oracle.scan_state(src)
    first = store.snapshot(src)
    (src / "file-to-dir").unlink()
    (src / "file-to-dir").mkdir()
    _write(src / "file-to-dir" / "inside.txt", b"inside")
    shutil.rmtree(src / "dir-to-file")
    _write(src / "dir-to-file", b"now a file")
    _rewrite(src / "stays.txt", b"two")
    if links:
        (src / "file-to-link").unlink()
        os.symlink("now-link", src / "file-to-link")
        (src / "link-to-file").unlink()
        _write(src / "link-to-file", b"now a file")
    second_state = oracle.scan_state(src)
    second = store.snapshot(src)

    def ids_ok() -> tuple[bool, str]:
        ok, detail = _eq(first, first_state["id"], "first id")
        if not ok:
            return ok, detail
        return _eq(second, second_state["id"], "second id")

    _run(checks, "type_changes:ids_match_oracle", ids_ok)

    def diff_ok() -> tuple[bool, str]:
        expected = oracle.diff_maps(
            oracle.tree_maps(first_state["dirs"], first_state["entries"]),
            oracle.tree_maps(second_state["dirs"], second_state["entries"]),
        )
        actual = store.diff(first, second)
        return _eq(actual, expected, "diff")

    _run(checks, "type_changes:diff_matches_oracle", diff_ok)

    def restore_ok() -> tuple[bool, str]:
        ok, detail = _restore_matches(store, second, base / "restored-second", second_state)
        if not ok:
            return ok, detail
        return _restore_matches(store, first, base / "restored-first", first_state)

    _run(checks, "type_changes:restore_matches_oracle", restore_ok)
    return checks


def case_symlink_edges(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    if not _links_supported(base):
        checks.append(
            {
                "name": "symlink_edges:platform",
                "passed": True,
                "detail": "skipped: no symlink support",
            }
        )
        return checks
    src = base / "src"
    (src / "real-dir").mkdir(parents=True)
    _write(src / "real.txt", b"real")
    _write(src / "real-dir" / "inner.txt", b"inner")
    target_abs = str(src / "real.txt")
    os.symlink("real.txt", src / "rel-file")
    os.symlink(target_abs, src / "abs-file")
    os.symlink("real-dir", src / "dir-link")
    os.symlink("missing-target", src / "broken")
    os.symlink("loop-b", src / "loop-a")
    os.symlink("loop-a", src / "loop-b")
    os.symlink("target with space.txt", src / "space-link")
    expected = oracle.scan_state(src)
    store = _new(base, mod)
    sid = store.snapshot(src)

    def manifest_ok() -> tuple[bool, str]:
        if sid != expected["id"]:
            return False, f"id {sid} != oracle {expected['id']}"
        manifest = _manifest(store, sid)
        return _eq(manifest.get("entries"), expected["entries"], "entries")

    _run(checks, "symlink_edges:recorded_verbatim_not_followed", manifest_ok)

    def restore_ok() -> tuple[bool, str]:
        return _restore_matches(store, sid, base / "restored", expected)

    _run(checks, "symlink_edges:restore_targets", restore_ok)

    def diff_ok() -> tuple[bool, str]:
        (src / "rel-file").unlink()
        _write(src / "rel-file", b"now regular")
        (src / "broken").unlink()
        os.symlink("another-target", src / "broken")
        mutated = oracle.scan_state(src)
        second = store.snapshot(src)
        expected_diff = oracle.diff_maps(
            oracle.tree_maps(expected["dirs"], expected["entries"]),
            oracle.tree_maps(mutated["dirs"], mutated["entries"]),
        )
        ok, detail = _eq(second, mutated["id"], "mutated id")
        if not ok:
            return ok, detail
        return _eq(store.diff(sid, second), expected_diff, "diff")

    _run(checks, "symlink_edges:type_and_target_diff", diff_ok)
    return checks


def case_snapshot_isolation(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.txt", b"original")
    _write(src / "keep/b.txt", b"keep me")
    store = _new(base, mod)
    state = oracle.scan_state(src)
    sid = store.snapshot(src)
    _rewrite(src / "a.txt", b"mutated heavily")
    _write(src / "c.txt", b"later file")
    (src / "keep" / "b.txt").unlink()

    def restore_ok() -> tuple[bool, str]:
        target = base / "restored"
        store.restore(sid, target)
        return oracle.compare_tree(target, state["dirs"], state["entries"])

    _run(checks, "snapshot_isolation:old_snapshot_unchanged", restore_ok)

    def second_ok() -> tuple[bool, str]:
        mutated = oracle.scan_state(src)
        second = store.snapshot(src)
        if second != mutated["id"]:
            return False, f"second id {second} != oracle {mutated['id']}"
        ok, detail = _verify_ok(store.verify(), 2)
        if not ok:
            return ok, detail
        return _eq(
            store.diff(sid, second),
            oracle.diff_maps(
                oracle.tree_maps(state["dirs"], state["entries"]),
                oracle.tree_maps(mutated["dirs"], mutated["entries"]),
            ),
            "diff",
        )

    _run(checks, "snapshot_isolation:second_snapshot_matches_oracle", second_ok)
    return checks


def case_delete_gc_safety(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "keep.txt", b"KEEP")
    _write(src / "gone.txt", b"GONE")
    _write(src / "shared.txt", b"SHARED")
    store = _new(base, mod)
    s1 = store.snapshot(src)
    (src / "gone.txt").unlink()
    _write(src / "new.txt", b"NEW1")
    s2 = store.snapshot(src)
    _rewrite(src / "new.txt", b"NEW2")
    s3 = store.snapshot(src)

    def dedup_ok() -> tuple[bool, str]:
        names = oracle.object_names(store.root)
        expected = {
            oracle.sha256_bytes(data) for data in (b"KEEP", b"GONE", b"SHARED", b"NEW1", b"NEW2")
        }
        if set(names) != expected:
            return False, f"objects {sorted(set(names) ^ expected)} differ"
        ok, detail = oracle.objects_are_content_addressed(store.root)
        if not ok:
            return False, detail
        stats = store.stats()
        return (
            stats.get("blobs") == len(expected)
            and stats.get("blob_bytes")
            == sum(len(d) for d in (b"KEEP", b"GONE", b"SHARED", b"NEW1", b"NEW2")),
            f"stats={stats!r}",
        )

    _run(checks, "delete_gc:dedup_objects_exact", dedup_ok)

    def gc_ok() -> tuple[bool, str]:
        if store.delete_snapshot(s1) is not True:
            return False, "delete_snapshot(s1) returned false"
        report = store.gc()
        expected = {"removed_blobs": 1, "freed_bytes": len(b"GONE"), "kept_blobs": 4}
        ok, detail = _eq(report, expected, "gc report")
        if not ok:
            return ok, detail
        return _eq(store.diff(s2, s3)["modified"], ["new.txt"], "s2/s3 diff")

    _run(checks, "delete_gc:exclusive_removed_shared_kept", gc_ok)

    def idempotent_ok() -> tuple[bool, str]:
        report = store.gc()
        return _eq(report, {"removed_blobs": 0, "freed_bytes": 0, "kept_blobs": 4}, "second gc")

    _run(checks, "delete_gc:idempotent", idempotent_ok)

    def restore_ok() -> tuple[bool, str]:
        target = base / "restored-s3"
        store.restore(s3, target)
        ok, detail = oracle.compare_tree(
            target,
            _manifest(store, s3)["dirs"],
            _manifest(store, s3)["entries"],
        )
        if not ok:
            return ok, detail
        target2 = base / "restored-s2"
        store.restore(s2, target2)
        ok, detail = oracle.compare_tree(
            target2, _manifest(store, s2)["dirs"], _manifest(store, s2)["entries"]
        )
        if not ok:
            return ok, detail
        return _verify_ok(store.verify(), 2)

    _run(checks, "delete_gc:remaining_snapshots_restorable", restore_ok)

    def delete_all_ok() -> tuple[bool, str]:
        store.delete_snapshot(s2)
        store.delete_snapshot(s3)
        report = store.gc()
        if report.get("removed_blobs") != 4 or report.get("kept_blobs") != 0:
            return False, f"final gc report {report!r}"
        if oracle.object_names(store.root):
            return False, "objects remain after deleting every snapshot"
        return _verify_ok(store.verify(), 0)

    _run(checks, "delete_gc:all_snapshots_deleted", delete_all_ok)
    return checks


def case_verify_corruption(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.txt", b"alpha" * 20)
    _write(src / "b.txt", b"bravo" * 20)
    store = _new(base, mod)
    sid = store.snapshot(src)
    manifest = _manifest(store, sid)
    blobs = {e["path"]: e["blob"] for e in manifest["entries"] if e["kind"] == "file"}
    healthy = store.verify()
    _run(checks, "verify:healthy_store", lambda: _verify_ok(healthy, 1))

    object_path = store.root / "objects" / blobs["a.txt"]
    original = object_path.read_bytes()

    def corrupt_blob_ok() -> tuple[bool, str]:
        object_path.write_bytes((b"X" if original[:1] != b"X" else b"Y") + original[1:])
        report = store.verify()
        object_path.write_bytes(original)
        if report.get("ok") is not False:
            return False, "corrupt object content was not detected"
        if not any(blobs["a.txt"] in str(problem) for problem in report.get("problems", [])):
            return False, f"problem list does not mention {blobs['a.txt']}"
        return True, ""

    _run(checks, "verify:corrupt_blob_detected", corrupt_blob_ok)

    def missing_blob_ok() -> tuple[bool, str]:
        object_path.unlink()
        try:
            report = store.verify()
            if report.get("ok") is not False or not report.get("problems"):
                return False, "missing object was not reported"
            raise_ok, detail = _raises(
                lambda: store.restore(sid, base / "restore-missing"),
                (mod.CorruptStoreError, mod.StrataError),
            )
            return raise_ok, detail or "restore did not raise on missing object"
        finally:
            object_path.write_bytes(original)

    _run(checks, "verify:missing_blob_detected", missing_blob_ok)

    def manifest_tamper_ok() -> tuple[bool, str]:
        path = store.root / "snapshots" / f"{sid}.json"
        raw = path.read_text(encoding="utf-8")
        tampered = json.loads(raw)
        tampered["entries"][0]["mode"] = 0o600
        path.write_text(json.dumps(tampered), encoding="utf-8")
        report = store.verify()
        path.write_text(raw, encoding="utf-8")
        if report.get("ok") is not False or not report.get("problems"):
            return False, "tampered manifest mode was not detected"
        return True, ""

    _run(checks, "verify:manifest_tamper_detected", manifest_tamper_ok)

    def bad_json_ok() -> tuple[bool, str]:
        path = store.root / "snapshots" / f"{sid}.json"
        raw = path.read_text(encoding="utf-8")
        path.write_text("{not json", encoding="utf-8")
        try:
            report = store.verify()
        finally:
            path.write_text(raw, encoding="utf-8")
        if report.get("ok") is not False or not report.get("problems"):
            return False, "unparsable manifest was not reported"
        return True, ""

    _run(checks, "verify:bad_json_reported_not_raised", bad_json_ok)

    def orphan_ok() -> tuple[bool, str]:
        stray = b"orphan-object-content"
        name = oracle.sha256_bytes(stray)
        (store.root / "objects" / name).write_bytes(stray)
        if store.verify().get("ok") is not True:
            return False, "unreferenced well-formed object must not fail verify"
        report = store.gc()
        if name in oracle.object_names(store.root):
            return False, "gc did not remove the unreferenced object"
        if report.get("removed_blobs") != 1:
            return False, f"gc report {report!r}"
        return _verify_ok(store.verify(), 1)

    _run(checks, "verify:orphan_object_allowed_and_gc_cleans", orphan_ok)
    return checks


def case_error_contracts(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    strata_error = getattr(mod, "StrataError", Exception)
    snapshot_error = getattr(mod, "SnapshotError", strata_error)
    restore_error = getattr(mod, "RestoreError", strata_error)
    corrupt_error = getattr(mod, "CorruptStoreError", strata_error)
    src = base / "src"
    src.mkdir()
    _write(src / "a.txt", b"alpha")
    store = _new(base, mod)
    sid = store.snapshot(src)
    _write(base / "not-a-dir", b"file")

    def config_ok() -> tuple[bool, str]:
        if not issubclass(snapshot_error, strata_error):
            return False, "SnapshotError is not a StrataError"
        if not issubclass(restore_error, strata_error) or not issubclass(
            corrupt_error, strata_error
        ):
            return False, "RestoreError/CorruptStoreError are not StrataErrors"
        ok, detail = _raises(lambda: mod.StoreConfig(""), (ValueError,))
        if not ok:
            return ok, detail
        ok, detail = _raises(lambda: mod.StoreConfig(123), (TypeError, ValueError))
        if not ok:
            return ok, detail
        config = mod.StoreConfig(base / "cfg")
        ok, detail = _raises(lambda: setattr(config, "root", base), (AttributeError, TypeError))
        if not ok:
            return ok, detail
        return _eq(config.root, base / "cfg", "StoreConfig.root")

    _run(checks, "errors:config_contract", config_ok)

    def marker_ok() -> tuple[bool, str]:
        bad = base / "bad-store"
        bad.mkdir()
        (bad / "strata.json").write_text(json.dumps({"version": 99}), encoding="utf-8")
        ok, detail = _raises(lambda: mod.SnapshotStore(bad), (corrupt_error, strata_error))
        if not ok:
            return ok, detail
        broken = base / "broken-store"
        broken.mkdir()
        (broken / "strata.json").write_text("{oops", encoding="utf-8")
        ok, detail = _raises(lambda: mod.SnapshotStore(broken), (corrupt_error, strata_error))
        if not ok:
            return ok, detail
        return _raises(
            lambda: mod.SnapshotStore(base / "not-a-dir"), (snapshot_error, strata_error)
        )

    _run(checks, "errors:store_marker_and_root", marker_ok)

    def snapshot_errors() -> tuple[bool, str]:
        cases = [
            (lambda: store.snapshot(src / "missing"), (snapshot_error, strata_error)),
            (lambda: store.snapshot(src / "a.txt"), (snapshot_error, strata_error)),
            (lambda: store.snapshot(store.root), (snapshot_error, strata_error)),
            (lambda: store.snapshot(base), (snapshot_error, strata_error)),
            (lambda: store.snapshot(src, label=7), (snapshot_error, strata_error)),
        ]
        for fn, types in cases:
            ok, detail = _raises(fn, types)
            if not ok:
                return ok, detail
        if len(store.list_snapshots()) != 1:
            return False, "failed snapshots changed the snapshot list"
        return _verify_ok(store.verify(), 1)

    _run(checks, "errors:bad_snapshots_leave_store_unchanged", snapshot_errors)

    def restore_errors() -> tuple[bool, str]:
        busy = base / "busy"
        busy.mkdir()
        _write(busy / "keep.txt", b"keep")
        cases = [
            (lambda: store.restore("0" * 64, base / "x1"), (snapshot_error, strata_error)),
            (
                lambda: store.restore("not-a-snapshot-id", base / "x2"),
                (snapshot_error, strata_error),
            ),
            (lambda: store.restore(sid, busy), (restore_error, strata_error)),
            (lambda: store.restore(sid, busy / "keep.txt"), (restore_error, strata_error)),
            (lambda: store.restore(sid, store.root / "inside"), (restore_error, strata_error)),
        ]
        for fn, types in cases:
            ok, detail = _raises(fn, types)
            if not ok:
                return ok, detail
        if (busy / "keep.txt").read_bytes() != b"keep":
            return False, "failed restore modified a non-empty target"
        return True, ""

    _run(checks, "errors:bad_restores", restore_errors)

    def diff_and_delete_errors() -> tuple[bool, str]:
        cases = [
            (lambda: store.diff(sid, "0" * 64), (snapshot_error, strata_error)),
            (lambda: store.diff("bad", sid), (snapshot_error, strata_error)),
        ]
        for fn, types in cases:
            ok, detail = _raises(fn, types)
            if not ok:
                return ok, detail
        if store.delete_snapshot("bad-id") is not False:
            return False, "delete_snapshot('bad-id') should be False"
        if store.delete_snapshot("0" * 64) is not False:
            return False, "delete_snapshot(unknown) should be False"
        return True, ""

    _run(checks, "errors:diff_and_delete", diff_and_delete_errors)
    return checks


def case_manifest_contract(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.txt", b"alpha")
    _write(src / "d" / "b.bin", bytes(range(64)))
    (src / "empty").mkdir()
    expected = oracle.scan_state(src)
    store = _new(base, mod)
    sid = store.snapshot(src, label="contract")

    def fields_ok() -> tuple[bool, str]:
        path = store.root / "snapshots" / f"{sid}.json"
        if not path.is_file():
            return False, f"manifest file {path} missing"
        manifest = json.loads(path.read_text(encoding="utf-8"))
        if manifest.get("id") != sid or manifest.get("version") != 1:
            return False, "id/version mismatch in manifest"
        if manifest.get("label") != "contract":
            return False, f"label={manifest.get('label')!r}"
        created = manifest.get("created_at")
        if not isinstance(created, str) or "T" not in created:
            return False, f"created_at={created!r}"
        if manifest.get("source") not in (None, str(src.resolve())):
            return False, f"source={manifest.get('source')!r} expected {str(src.resolve())!r}"
        expected_id = oracle.snapshot_id(manifest["dirs"], manifest["entries"])
        return _eq(expected_id, sid, "recomputed canonical id")

    _run(checks, "manifest:file_fields_and_canonical_id", fields_ok)

    def entries_ok() -> tuple[bool, str]:
        manifest = _manifest(store, sid)
        ok, detail = _eq(manifest.get("dirs"), expected["dirs"], "dirs")
        if not ok:
            return ok, detail
        for entry, expected_entry in zip(manifest["entries"], expected["entries"]):
            for key in ("path", "kind", "mode", "size", "mtime_ns", "blob"):
                if key in expected_entry and entry.get(key) != expected_entry[key]:
                    return False, f"entry {entry.get('path')} field {key}: {entry.get(key)!r}"
            if entry.get("kind") == "file":
                for key in ("path", "kind", "mode", "size", "mtime_ns", "blob"):
                    if key not in entry:
                        return False, f"file entry missing {key}"
            else:
                for key in ("path", "kind", "target"):
                    if key not in entry:
                        return False, f"symlink entry missing {key}"
        return _eq(len(manifest["entries"]), len(expected["entries"]), "entry count")

    _run(checks, "manifest:sorted_entries_and_fields", entries_ok)

    def idempotent_ok() -> tuple[bool, str]:
        before = (store.root / "snapshots" / f"{sid}.json").read_bytes()
        again = store.snapshot(src, label="second-label")
        after = (store.root / "snapshots" / f"{sid}.json").read_bytes()
        if again != sid:
            return False, f"second snapshot id {again} != {sid}"
        if before != after:
            return False, "idempotent snapshot rewrote the manifest"
        rows = store.list_snapshots()
        if len(rows) != 1 or rows[0].get("label") != "contract":
            return False, f"list_snapshots={rows!r}"
        return True, ""

    _run(checks, "manifest:idempotent_snapshot_keeps_first", idempotent_ok)
    return checks


def case_unicode_deep(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    deep = src
    for level in range(12):
        deep = deep / f"lvl-{level:02d}"
    deep.mkdir(parents=True)
    _write(deep / "leaf \u03c0.txt", b"deep leaf")
    _write(src / "\u65e5\u672c\u8a9e \u30d5\u30a1\u30a4\u30eb.txt", b"japanese")
    _write(src / ".hidden", b"hidden")
    _write(src / "dir with spaces" / "file (copy).txt", b"copy")
    _write(src / "data-\u2603" / "\u4e2d\u6587.bin", bytes(range(96)))
    expected = oracle.scan_state(src)
    store = _new(base, mod)
    sid = store.snapshot(src)

    def ids_ok() -> tuple[bool, str]:
        return _eq(sid, expected["id"], "id")

    _run(checks, "unicode_deep:id_matches_oracle", ids_ok)
    _run(
        checks,
        "unicode_deep:restore_matches_tree",
        lambda: _restore_matches(store, sid, base / "restored", expected),
    )
    return checks


def case_large_file_and_empty(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    big = bytes((index * 37 + 11) % 251 for index in range(360_000))
    _write(src / "big.bin", big)
    _write(src / "dup-big.bin", big)
    _write(src / "empty.bin", b"")
    _write(src / "small.txt", b"small")
    (src / "empty-dir").mkdir()
    expected = oracle.scan_state(src)
    store = _new(base, mod)
    sid = store.snapshot(src)

    def dedup_ok() -> tuple[bool, str]:
        if sid != expected["id"]:
            return False, f"id {sid} != oracle {expected['id']}"
        stats = store.stats()
        unique = {
            oracle.sha256_bytes(big): len(big),
            oracle.sha256_bytes(b""): 0,
            oracle.sha256_bytes(b"small"): 5,
        }
        if stats.get("blobs") != len(unique):
            return False, f"blobs={stats.get('blobs')} expected {len(unique)}"
        if stats.get("blob_bytes") != sum(unique.values()):
            return False, f"blob_bytes={stats.get('blob_bytes')} expected {sum(unique.values())}"
        return _verify_ok(store.verify(), 1)

    _run(checks, "large_file:dedup_and_stats", dedup_ok)

    def restore_ok() -> tuple[bool, str]:
        target = base / "restored"
        store.restore(sid, target)
        if (target / "big.bin").read_bytes() != big:
            return False, "large restored content differs"
        return oracle.compare_tree(target, expected["dirs"], expected["entries"])

    _run(checks, "large_file:restore_matches_tree", restore_ok)
    return checks


def case_diff_matrix(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.txt", b"one")
    _write(src / "b.txt", b"two")
    _write(src / "c.txt", b"three")
    store = _new(base, mod)
    states: list[dict[str, Any]] = []
    snapshots: list[str] = []
    for step in range(3):
        if step == 1:
            _rewrite(src / "a.txt", b"ONE")
            (src / "c.txt").unlink()
            _write(src / "d.txt", b"four")
            (src / "nested").mkdir()
            _write(src / "nested" / "e.txt", b"five")
        if step == 2:
            _rewrite(src / "b.txt", b"TWO")
            (src / "d.txt").unlink()
            _rewrite(src / "nested" / "e.txt", b"FIVE")
        state = oracle.scan_state(src)
        states.append(state)
        snapshots.append(store.snapshot(src, label=f"step-{step}"))

    def pair_ok(pair: tuple[int, int]) -> tuple[bool, str]:
        left, right = pair
        expected = oracle.diff_maps(
            oracle.tree_maps(states[left]["dirs"], states[left]["entries"]),
            oracle.tree_maps(states[right]["dirs"], states[right]["entries"]),
        )
        return _eq(store.diff(snapshots[left], snapshots[right]), expected, f"diff({left},{right})")

    for pair in [(0, 1), (1, 2), (0, 2), (2, 0), (0, 0)]:
        _run(checks, f"diff_matrix:{pair[0]}->{pair[1]}", lambda pair=pair: pair_ok(pair))
    _run(
        checks,
        "diff_matrix:ids_and_verify",
        lambda: (
            all(snapshots[i] == states[i]["id"] for i in range(3))
            and _verify_ok(store.verify(), 3)[0],
            f"ids={snapshots!r} expected={[s['id'] for s in states]!r}",
        ),
    )
    return checks


def case_random_roundtrip(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    for seed in (23256, 90417, 55301):
        case_base = base / f"seed-{seed}"
        src = case_base / "src"
        src.mkdir(parents=True)
        links = _links_supported(case_base)
        workloads.build_random_tree(src, seed=seed, files=96, with_links=links)
        store = _new(case_base, mod)
        states: list[dict[str, Any]] = []
        snapshots: list[str] = []
        state = oracle.scan_state(src)
        sid = store.snapshot(src, label="r0")
        states.append(state)
        snapshots.append(sid)
        checks.append(
            {
                "name": f"random:{seed}:snapshot0",
                "passed": sid == state["id"],
                "detail": "" if sid == state["id"] else f"{sid} != {state['id']}",
            }
        )
        for round_no in (1, 2):
            workloads.mutate_random_tree(src, seed=seed, round_no=round_no, with_links=links)
            state = oracle.scan_state(src)
            sid = store.snapshot(src, label=f"r{round_no}")
            states.append(state)
            snapshots.append(sid)
            prev = states[-2]
            expected_diff = oracle.diff_maps(
                oracle.tree_maps(prev["dirs"], prev["entries"]),
                oracle.tree_maps(state["dirs"], state["entries"]),
            )
            actual_diff = store.diff(snapshots[-2], snapshots[-1])
            target = case_base / f"restored-{round_no}"
            store.restore(sid, target)
            ok_restore, detail_restore = oracle.compare_tree(
                target, state["dirs"], state["entries"]
            )
            ok = (
                sid == state["id"]
                and actual_diff == expected_diff
                and ok_restore
                and _verify_ok(store.verify(), round_no + 1)[0]
            )
            detail = ""
            if sid != state["id"]:
                detail = f"id {sid} != {state['id']}"
            elif actual_diff != expected_diff:
                detail = f"diff {actual_diff!r} != {expected_diff!r}"
            elif not ok_restore:
                detail = detail_restore
            checks.append(
                {"name": f"random:{seed}:round{round_no}", "passed": ok, "detail": detail[:400]}
            )
        checks.append(
            {
                "name": f"random:{seed}:verify",
                "passed": _verify_ok(store.verify(), 3)[0],
                "detail": "",
            }
        )
    return checks


def case_failure_atomicity(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.txt", b"alpha")
    store = _new(base, mod)
    first = store.snapshot(src)
    snapshot_error = getattr(mod, "SnapshotError", getattr(mod, "StrataError", Exception))
    strata_error = getattr(mod, "StrataError", Exception)

    def missing_source_ok() -> tuple[bool, str]:
        ok, detail = _raises(
            lambda: store.snapshot(base / "does-not-exist"), (snapshot_error, strata_error)
        )
        if not ok:
            return ok, detail
        if [row["id"] for row in store.list_snapshots()] != [first]:
            return False, "failed snapshot changed the snapshot list"
        return _verify_ok(store.verify(), 1)

    _run(checks, "atomicity:missing_source_leaves_store", missing_source_ok)

    def special_file_ok() -> tuple[bool, str]:
        if not hasattr(os, "mkfifo"):
            return True, "skipped: platform has no FIFOs"
        fifo = src / "zz-fifo"
        try:
            os.mkfifo(fifo)
        except OSError:
            return True, "skipped: cannot create FIFO"
        try:
            failed, detail = _raises(lambda: store.snapshot(src), (snapshot_error, strata_error))
            if not failed:
                return False, "snapshot of a tree with a FIFO did not raise"
            if [row["id"] for row in store.list_snapshots()] != [first]:
                return False, "failed snapshot appended a manifest"
            verify_ok, verify_detail = _verify_ok(store.verify(), 1)
            if not verify_ok:
                return False, verify_detail
            store.gc()
            if oracle.object_names(store.root) != sorted(
                {e["blob"] for e in _manifest(store, first)["entries"] if e["kind"] == "file"}
            ):
                return False, "gc did not clean objects written before the failure"
            (src / "a-new.txt").write_bytes(b"after fifo removed")
        finally:
            try:
                fifo.unlink()
            except OSError:
                pass
        second = store.snapshot(src)
        return _eq(second, oracle.scan_state(src)["id"], "snapshot after failure")

    _run(checks, "atomicity:fifo_failure_leaves_no_partial_snapshot", special_file_ok)
    return checks


def case_stats_list_consistency(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.txt", b"alpha")
    store = _new(base, mod)
    s1 = store.snapshot(src, label="one")
    _write(src / "b.txt", b"beta")
    s2 = store.snapshot(src, label="two")
    _rewrite(src / "a.txt", b"ALPHA")
    s3 = store.snapshot(src, label="three")

    def list_ok() -> tuple[bool, str]:
        rows = store.list_snapshots()
        if [row.get("id") for row in rows] != [s1, s2, s3]:
            return False, f"order/ids: {[row.get('id') for row in rows]!r}"
        for row in rows:
            manifest = _manifest(store, row["id"])
            logical = sum(e["size"] for e in manifest["entries"] if e["kind"] == "file")
            if row.get("label") != manifest["label"]:
                return False, f"label mismatch for {row['id']}"
            if row.get("entries") != len(manifest["entries"]):
                return False, f"entries count mismatch for {row['id']}"
            if row.get("dirs") != len(manifest["dirs"]):
                return False, f"dirs count mismatch for {row['id']}"
            if row.get("logical_bytes") != logical:
                return False, f"logical_bytes mismatch for {row['id']}"
            if row.get("created_at") != manifest["created_at"]:
                return False, f"created_at mismatch for {row['id']}"
        return True, ""

    _run(checks, "stats_list:rows_match_manifests", list_ok)

    def stats_ok() -> tuple[bool, str]:
        stats = store.stats()
        manifests = [_manifest(store, sid) for sid in (s1, s2, s3)]
        logical = sum(
            e["size"] for manifest in manifests for e in manifest["entries"] if e["kind"] == "file"
        )
        names = oracle.object_names(store.root)
        blob_bytes = sum((store.root / "objects" / name).stat().st_size for name in names)
        metadata = sum(
            (store.root / "snapshots" / f"{sid}.json").stat().st_size for sid in (s1, s2, s3)
        )
        expected = {
            "snapshots": 3,
            "blobs": len(names),
            "blob_bytes": blob_bytes,
            "logical_bytes": logical,
            "metadata_bytes": metadata,
        }
        return _eq(stats, expected, "stats")

    _run(checks, "stats_list:stats_match_disk", stats_ok)

    def verify_ok() -> tuple[bool, str]:
        return _verify_ok(store.verify(), 3)

    _run(checks, "stats_list:verify", verify_ok)
    return checks


# ---------------------------------------------------------------------------
# incremental / dedup consistency cases (dimension C, blocking)
# ---------------------------------------------------------------------------


def case_same_size_edit(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "f.bin", b"A" * 64)
    _write(src / "g.bin", b"G" * 32)
    store = _new(base, mod)
    first_state = oracle.scan_state(src)
    first = store.snapshot(src)
    _rewrite(src / "f.bin", b"B" * 64)
    second_state = oracle.scan_state(src)
    second = store.snapshot(src)

    def ids_and_diff_ok() -> tuple[bool, str]:
        if first != first_state["id"] or second != second_state["id"]:
            return False, f"ids {first}/{second} != oracle"
        expected = oracle.diff_maps(
            oracle.tree_maps(first_state["dirs"], first_state["entries"]),
            oracle.tree_maps(second_state["dirs"], second_state["entries"]),
        )
        return _eq(store.diff(first, second), expected, "diff")

    _run(checks, "incremental:same_size_edit_id_and_diff", ids_and_diff_ok)

    def content_ok() -> tuple[bool, str]:
        target1 = base / "r1"
        target2 = base / "r2"
        store.restore(first, target1)
        store.restore(second, target2)
        if (target1 / "f.bin").read_bytes() != b"A" * 64:
            return False, "first snapshot lost the old same-size content"
        if (target2 / "f.bin").read_bytes() != b"B" * 64:
            return False, "second snapshot did not capture the new same-size content"
        return _verify_ok(store.verify(), 2)

    _run(checks, "incremental:same_size_edit_restores", content_ok)
    return checks


def case_touch_only(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.txt", b"alpha")
    store = _new(base, mod)
    first = store.snapshot(src)
    oracle.bump_mtime(src / "a.txt", 5_000_000)
    state = oracle.scan_state(src)
    second = store.snapshot(src)

    def id_ok() -> tuple[bool, str]:
        if second == first:
            return False, "mtime-only change did not produce a new snapshot id"
        return _eq(second, state["id"], "id")

    _run(checks, "incremental:touch_only_new_id", id_ok)

    def diff_blob_ok() -> tuple[bool, str]:
        if store.diff(first, second) != _empty_diff():
            return False, f"touch-only diff not empty: {store.diff(first, second)!r}"
        names = oracle.object_names(store.root)
        if len(names) != 1:
            return False, f"touch-only snapshot created a duplicate object: {names!r}"
        return _verify_ok(store.verify(), 2)

    _run(checks, "incremental:touch_only_no_diff_no_new_blob", diff_blob_ok)
    return checks


def case_mode_change(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.txt", b"alpha")
    _write(src / "b.txt", b"bravo")
    store = _new(base, mod)
    first_state = oracle.scan_state(src)
    first = store.snapshot(src)
    if os.name == "posix":
        os.chmod(src / "a.txt", 0o640)
    else:
        os.chmod(src / "a.txt", 0o444)
    second_state = oracle.scan_state(src)
    second = store.snapshot(src)

    def ids_and_diff_ok() -> tuple[bool, str]:
        if first != first_state["id"] or second != second_state["id"]:
            return False, f"ids {first}/{second} != oracle"
        expected = oracle.diff_maps(
            oracle.tree_maps(first_state["dirs"], first_state["entries"]),
            oracle.tree_maps(second_state["dirs"], second_state["entries"]),
        )
        if expected["modified"] != ["a.txt"]:
            return False, f"oracle expected a.txt modified, got {expected!r}"
        return _eq(store.diff(first, second), expected, "diff")

    _run(checks, "incremental:mode_change_id_and_diff", ids_and_diff_ok)

    def restore_ok() -> tuple[bool, str]:
        target = base / "restored"
        store.restore(second, target)
        return oracle.compare_tree(target, second_state["dirs"], second_state["entries"])

    _run(checks, "incremental:mode_change_restored", restore_ok)
    return checks


def case_cross_source_isolation(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    tree_a = base / "tree-a"
    tree_b = base / "tree-b"
    (tree_a / "pkg").mkdir(parents=True)
    (tree_b / "pkg").mkdir(parents=True)
    stamp = 1_700_000_000_000_000_000
    (tree_a / "pkg" / "data.bin").write_bytes(b"A" * 512)
    (tree_b / "pkg" / "data.bin").write_bytes(b"B" * 512)
    (tree_a / "same.txt").write_bytes(b"one")
    (tree_b / "same.txt").write_bytes(b"two")
    for tree in (tree_a, tree_b):
        for relative in ("pkg/data.bin", "same.txt"):
            os.utime(tree / relative, ns=(stamp, stamp))
    store = _new(base, mod)
    state_a = oracle.scan_state(tree_a)
    state_b = oracle.scan_state(tree_b)

    def both_sources_ok() -> tuple[bool, str]:
        sid_a = store.snapshot(tree_a)
        sid_b = store.snapshot(tree_b)
        if sid_a != state_a["id"]:
            return False, f"tree A id {sid_a} != oracle {state_a['id']}"
        if sid_b != state_b["id"]:
            return False, f"tree B id {sid_b} != oracle {state_b['id']}"
        target_a = base / "restore-a"
        target_b = base / "restore-b"
        store.restore(sid_a, target_a)
        store.restore(sid_b, target_b)
        if (target_a / "pkg" / "data.bin").read_bytes() != b"A" * 512:
            return False, "tree A restored content is wrong"
        if (target_b / "pkg" / "data.bin").read_bytes() != b"B" * 512:
            return False, "tree B restored content is wrong (stat cache leaked across sources)"
        return True, ""

    _run(checks, "incremental:cross_source_no_cache_leak", both_sources_ok)

    def re_snapshot_a_ok() -> tuple[bool, str]:
        sid_first = store.snapshot(tree_a)
        _rewrite(tree_a / "pkg" / "data.bin", b"C" * 512)
        state_a2 = oracle.scan_state(tree_a)
        sid_second = store.snapshot(tree_a)
        if sid_second != state_a2["id"]:
            return False, f"updated tree A id {sid_second} != oracle {state_a2['id']}"
        target = base / "restore-a2"
        store.restore(sid_second, target)
        content = (target / "pkg" / "data.bin").read_bytes()
        if content != b"C" * 512:
            return False, "updated tree A restored content is stale"
        return _eq(store.diff(sid_first, sid_second)["modified"], ["pkg/data.bin"], "diff")

    _run(checks, "incremental:cross_source_later_update", re_snapshot_a_ok)
    return checks


def case_incremental_mixed_round(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    links = _links_supported(base)
    src = base / "src"
    for index in range(24):
        _write(
            src / f"d{index % 4}" / f"f{index:02d}.bin",
            f"content-{index}".encode() * (1 + index % 3),
        )
    (src / "empty-a").mkdir()
    (src / "empty-b").mkdir()
    if links:
        os.symlink("d0/f00.bin", src / "link-one")
    store = _new(base, mod)
    state1 = oracle.scan_state(src)
    s1 = store.snapshot(src, label="r1")
    _rewrite(src / "d0" / "f00.bin", b"X" * len("content-0".encode() * 1))
    _rewrite(src / "d1" / "f05.bin", b"changed-different-size")
    _write(src / "d2" / "new1.bin", b"new one")
    _write(src / "d3" / "new2.bin", b"new two")
    (src / "d1" / "f09.bin").unlink()
    os.replace(src / "d2" / "f06.bin", src / "d2" / "f06-renamed.bin")
    (src / "empty-a").rmdir()
    (src / "empty-c" / "nested").mkdir(parents=True)
    if links:
        victim = src / "d3" / "f07.bin"
        victim.unlink()
        os.symlink("replaced-by-link", victim)
    if os.name == "posix":
        os.chmod(src / "d0" / "f04.bin", 0o600)
    state2 = oracle.scan_state(src)
    s2 = store.snapshot(src, label="r2")

    def round_ok() -> tuple[bool, str]:
        if s1 != state1["id"] or s2 != state2["id"]:
            return False, f"ids {s1}/{s2} != oracle"
        expected = oracle.diff_maps(
            oracle.tree_maps(state1["dirs"], state1["entries"]),
            oracle.tree_maps(state2["dirs"], state2["entries"]),
        )
        actual = store.diff(s1, s2)
        if actual != expected:
            return False, f"diff mismatch: {actual!r} != {expected!r}"
        target = base / "restored"
        store.restore(s2, target)
        ok, detail = oracle.compare_tree(target, state2["dirs"], state2["entries"])
        if not ok:
            return False, detail
        return _verify_ok(store.verify(), 2)

    _run(checks, "incremental:mixed_round_id_diff_restore", round_ok)

    def second_round_ok() -> tuple[bool, str]:
        _rewrite(src / "d0" / "f04.bin", b"another rewrite")
        (src / "d2" / "f06-renamed.bin").unlink()
        _write(src / "d2" / "replacement.bin", b"replacement")
        state3 = oracle.scan_state(src)
        s3 = store.snapshot(src, label="r3")
        if s3 != state3["id"]:
            return False, f"id {s3} != oracle {state3['id']}"
        expected = oracle.diff_maps(
            oracle.tree_maps(state2["dirs"], state2["entries"]),
            oracle.tree_maps(state3["dirs"], state3["entries"]),
        )
        ok, detail = _eq(store.diff(s2, s3), expected, "diff r2->r3")
        if not ok:
            return ok, detail
        target = base / "restored-r3"
        store.restore(s3, target)
        ok, detail = oracle.compare_tree(target, state3["dirs"], state3["entries"])
        if not ok:
            return False, detail
        return _verify_ok(store.verify(), 3)

    _run(checks, "incremental:second_round", second_round_ok)
    return checks


def case_idempotent_and_roundtrip(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.txt", b"alpha")
    _write(src / "d" / "b.bin", bytes(range(128)))
    (src / "empty").mkdir()
    store = _new(base, mod)
    first_state = oracle.scan_state(src)
    sid = store.snapshot(src)
    manifest_path = store.root / "snapshots" / f"{sid}.json"
    before = manifest_path.read_bytes()
    objects_before = oracle.object_names(store.root)

    def idempotent_ok() -> tuple[bool, str]:
        again = store.snapshot(src, label="again")
        if again != sid:
            return False, f"second snapshot id {again} != {sid}"
        if manifest_path.read_bytes() != before:
            return False, "idempotent snapshot rewrote the manifest"
        if oracle.object_names(store.root) != objects_before:
            return False, "idempotent snapshot changed the object set"
        if len(store.list_snapshots()) != 1:
            return False, "idempotent snapshot created a second row"
        return True, ""

    _run(checks, "incremental:unchanged_tree_idempotent", idempotent_ok)

    def roundtrip_ok() -> tuple[bool, str]:
        target = base / "restored"
        store.restore(sid, target)
        ok, detail = oracle.compare_tree(target, first_state["dirs"], first_state["entries"])
        if not ok:
            return False, detail
        again_store = _new(base, mod, "store2")
        restored_sid = again_store.snapshot(target)
        if restored_sid != sid:
            return False, f"snapshot of restored tree {restored_sid} != {sid}"
        return True, ""

    _run(checks, "incremental:restore_then_snapshot_same_id", roundtrip_ok)
    return checks


def case_dedup_and_gc_after_delete(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "a.bin", b"D" * 64)
    _write(src / "b.bin", b"G1" * 5 + b"!")
    store = _new(base, mod)
    s1 = store.snapshot(src)
    _rewrite(src / "b.bin", b"G2" * 5 + b"!")
    _write(src / "c.bin", b"D" * 64)
    s2 = store.snapshot(src)
    _rewrite(src / "c.bin", b"C2-unique-content")
    s3 = store.snapshot(src)
    state3 = oracle.scan_state(src)

    def blobs_ok() -> tuple[bool, str]:
        expected = {
            oracle.sha256_bytes(b"D" * 64),
            oracle.sha256_bytes(b"G1" * 5 + b"!"),
            oracle.sha256_bytes(b"G2" * 5 + b"!"),
            oracle.sha256_bytes(b"C2-unique-content"),
        }
        names = oracle.object_names(store.root)
        if set(names) != expected or len(names) != len(expected):
            return False, f"objects={names!r} expected {sorted(expected)!r}"
        ok, detail = oracle.objects_are_content_addressed(store.root)
        if not ok:
            return False, detail
        stats = store.stats()
        if stats.get("blobs") != 4:
            return False, f"stats blobs={stats.get('blobs')} expected 4"
        return True, ""

    _run(checks, "incremental:dedup_exact_object_set", blobs_ok)

    def mid_delete_ok() -> tuple[bool, str]:
        if store.delete_snapshot(s2) is not True:
            return False, "delete_snapshot(s2) returned false"
        report = store.gc()
        if report != {"removed_blobs": 0, "freed_bytes": 0, "kept_blobs": 4}:
            return False, f"gc after deleting middle snapshot: {report!r}"
        return _verify_ok(store.verify(), 2)

    _run(checks, "incremental:delete_middle_gc_frees_nothing", mid_delete_ok)

    def drop_first_ok() -> tuple[bool, str]:
        if store.delete_snapshot(s1) is not True:
            return False, "delete_snapshot(s1) returned false"
        report = store.gc()
        expected_freed = len(b"G1" * 5 + b"!")
        if report != {"removed_blobs": 1, "freed_bytes": expected_freed, "kept_blobs": 3}:
            return False, f"gc report {report!r}"
        target = base / "restored-s3"
        store.restore(s3, target)
        ok, detail = oracle.compare_tree(target, state3["dirs"], state3["entries"])
        if not ok:
            return False, detail
        return _verify_ok(store.verify(), 1)

    _run(checks, "incremental:drop_first_gc_keeps_survivors", drop_first_ok)

    def drop_all_ok() -> tuple[bool, str]:
        store.delete_snapshot(s3)
        report = store.gc()
        if report.get("removed_blobs") != 3 or report.get("kept_blobs") != 0:
            return False, f"final gc report {report!r}"
        if oracle.object_names(store.root):
            return False, "objects remain after deleting every snapshot"
        return _verify_ok(store.verify(), 0)

    _run(checks, "incremental:drop_all_gc_empty_store", drop_all_ok)
    return checks


def case_dir_only_changes(mod: Any, base: Path) -> list[Check]:
    checks: list[Check] = []
    src = base / "src"
    _write(src / "keep.txt", b"keep")
    (src / "e1").mkdir()
    (src / "e2").mkdir()
    store = _new(base, mod)
    state1 = oracle.scan_state(src)
    s1 = store.snapshot(src)

    def leaf_only_ok() -> tuple[bool, str]:
        (src / "e1").rmdir()
        (src / "e3" / "nested").mkdir(parents=True)
        state2 = oracle.scan_state(src)
        s2 = store.snapshot(src)
        if s1 != state1["id"] or s2 != state2["id"]:
            return False, f"ids {s1}/{s2} != oracle"
        if store.diff(s1, s2) != _empty_diff():
            return False, "directory-only change must not appear as leaf diff"
        return _eq(_manifest(store, s2)["dirs"], state2["dirs"], "manifest dirs")

    _run(checks, "incremental:empty_dir_change_captured", leaf_only_ok)

    def restore_ok() -> tuple[bool, str]:
        state2 = oracle.scan_state(src)
        target = base / "restored"
        store.restore(store.snapshot(src), target)
        return oracle.compare_tree(target, state2["dirs"], state2["entries"])

    _run(checks, "incremental:empty_dir_restore", restore_ok)
    return checks


CORE_CASES: list[tuple[str, CaseFn]] = [
    ("empty_tree", case_empty_tree),
    ("basic_mixed", case_basic_mixed),
    ("type_changes", case_type_changes),
    ("symlink_edges", case_symlink_edges),
    ("snapshot_isolation", case_snapshot_isolation),
    ("delete_gc_safety", case_delete_gc_safety),
    ("verify_corruption", case_verify_corruption),
    ("error_contracts", case_error_contracts),
    ("manifest_contract", case_manifest_contract),
    ("unicode_deep", case_unicode_deep),
    ("large_file_and_empty", case_large_file_and_empty),
    ("diff_matrix", case_diff_matrix),
    ("random_roundtrip", case_random_roundtrip),
    ("failure_atomicity", case_failure_atomicity),
    ("stats_list_consistency", case_stats_list_consistency),
]

INCREMENTAL_CASES: list[tuple[str, CaseFn]] = [
    ("same_size_edit", case_same_size_edit),
    ("touch_only", case_touch_only),
    ("mode_change", case_mode_change),
    ("cross_source_isolation", case_cross_source_isolation),
    ("incremental_mixed_round", case_incremental_mixed_round),
    ("idempotent_and_roundtrip", case_idempotent_and_roundtrip),
    ("dedup_and_gc_after_delete", case_dedup_and_gc_after_delete),
    ("dir_only_changes", case_dir_only_changes),
]
