#!/usr/bin/env python
"""Cross-check the baseline, the reference solution and the hidden oracle.

For two fixed seeds this script builds a synthetic tree, snapshots it with the
unmodified baseline and the reference solution, mutates the tree, snapshots
again, diffs, restores, deletes, garbage-collects and verifies.  Every
observable result (snapshot id, manifest, diff, restored tree, GC report,
stats) must agree between baseline, reference and oracle.
"""

from __future__ import annotations

import importlib.util
import json
import shutil
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / "harbor" / "environment" / "workspace"
SOLUTION = ROOT / "harbor" / "solution"
VERIFIER = ROOT / "harbor" / "tests" / "verifier"
sys.path.insert(0, str(VERIFIER))

import oracle  # noqa: E402
import workloads  # noqa: E402


def load_package(name: str, path: Path):
    spec = importlib.util.spec_from_file_location(
        name, path / "__init__.py", submodule_search_locations=[str(path)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def build_reference_tree(dest: Path) -> tuple[Path, Path]:
    reference = dest / "reference"
    shutil.copytree(STARTER, reference, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(SOLUTION / "strata", reference / "strata", dirs_exist_ok=True)
    return reference, reference / "strata"


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="strata-crosscheck-"))
    failures: list[str] = []
    try:
        reference_ws, _ = build_reference_tree(work)
        sys.path.insert(0, str(reference_ws))
        import strata as reference  # type: ignore

        baseline = load_package("strata_baseline_xc", VERIFIER / "baseline_strata")
        for seed in (23256, 90417):
            base = work / f"seed-{seed}"
            source = base / "source"
            base.mkdir(parents=True, exist_ok=True)
            workloads.build_tree(source, seed=seed, files=420, dirs=14)
            oracle.write_bytes(source / "extra.bin", b"extra-" + str(seed).encode())
            (source / "extra-dir" / "nested").mkdir(parents=True)
            state1 = oracle.scan_state(source)
            stores = {
                "baseline": baseline.SnapshotStore(base / "store-baseline"),
                "reference": reference.SnapshotStore(base / "store-reference"),
            }
            ids1 = {}
            manifests = {}
            for name, store in stores.items():
                sid = store.snapshot(source, label="v1")
                ids1[name] = sid
                manifests[name] = oracle.read_manifest(store.root, sid)
            if ids1["baseline"] != state1["id"] or ids1["reference"] != state1["id"]:
                failures.append(f"seed {seed}: snapshot id mismatch {ids1}")
            for name in ("baseline", "reference"):
                manifest = manifests[name]
                for key in ("id", "label", "source", "dirs", "entries"):
                    if manifest.get(key) != manifests["reference"].get(key):
                        failures.append(f"seed {seed}: manifest {key} mismatch ({name} vs reference)")
            if manifests["reference"].get("dirs") != state1["dirs"]:
                failures.append(f"seed {seed}: manifest dirs != oracle")
            if manifests["reference"].get("entries") != state1["entries"]:
                failures.append(f"seed {seed}: manifest entries != oracle")
            workloads.mutate_tree(source, seed=seed, files=420, dirs=14, phase=1)
            oracle.write_bytes(source / "extra.bin", b"extra-v2-" + str(seed).encode())
            state2 = oracle.scan_state(source)
            expected_diff = oracle.diff_maps(
                oracle.tree_maps(state1["dirs"], state1["entries"]),
                oracle.tree_maps(state2["dirs"], state2["entries"]),
            )
            ids2 = {}
            for name, store in stores.items():
                sid = store.snapshot(source, label="v2")
                ids2[name] = sid
                if sid != state2["id"]:
                    failures.append(f"seed {seed} {name}: second id mismatch")
                if store.diff(ids1[name], sid) != expected_diff:
                    failures.append(f"seed {seed} {name}: diff mismatch")
                target = base / f"restored-{name}"
                store.restore(sid, target)
                ok, detail = oracle.compare_tree(target, state2["dirs"], state2["entries"])
                if not ok:
                    failures.append(f"seed {seed} {name}: restore mismatch: {detail}")
                if store.verify()["ok"] is not True:
                    failures.append(f"seed {seed} {name}: verify failed before gc")
                report_before = store.stats()
                store.delete_snapshot(ids1[name])
                gc_report = store.gc()
                stats_after = store.stats()
                unique1 = oracle.unique_file_contents(state1["dirs"], state1["entries"])
                unique2 = oracle.unique_file_contents(state2["dirs"], state2["entries"])
                removed = set(unique1) - set(unique2)
                expected_gc = {
                    "removed_blobs": len(removed),
                    "freed_bytes": sum(unique1[blob] for blob in removed),
                    "kept_blobs": len(set(unique2)),
                }
                if gc_report != expected_gc:
                    failures.append(f"seed {seed} {name}: gc report {gc_report} != {expected_gc}")
                if store.verify()["ok"] is not True:
                    failures.append(f"seed {seed} {name}: verify failed after gc")
                if stats_after["blobs"] != len(set(unique2)):
                    failures.append(f"seed {seed} {name}: blobs after gc mismatch")
                content_ok, content_detail = oracle.objects_are_content_addressed(store.root)
                if not content_ok:
                    failures.append(f"seed {seed} {name}: {content_detail}")
                print(
                    f"seed {seed} {name}: id={ids2[name][:16]}… diff={sum(len(v) for v in expected_diff.values())} "
                    f"leaves restored={len(state2['entries'])} gc={gc_report} "
                    f"logical={report_before['logical_bytes']} blob_bytes={report_before['blob_bytes']}"
                )
            if ids2["baseline"] != ids2["reference"]:
                failures.append(f"seed {seed}: second id mismatch between baseline and reference")
    finally:
        oracle.remove_tree(work)
    if failures:
        print("CROSSCHECK: FAILED")
        for item in failures:
            print("  -", item)
        return 1
    print("CROSSCHECK: OK — baseline, reference and oracle agree on ids, manifests, diffs, restores, GC and stats")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
