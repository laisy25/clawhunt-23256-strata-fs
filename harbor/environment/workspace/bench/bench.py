"""Benchmark driver for the STRATA snapshot store.

Usage::

    python bench/bench.py --files 2000 --seed 23256

Creates a temporary source tree and store, times the five hot stages and
prints a compact report.  The hidden acceptance workload is larger and uses
different seeds, so use this script for iteration rather than as a target.
"""

from __future__ import annotations

import argparse
import json
import sys
import tempfile
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from strata import SnapshotStore  # noqa: E402

from bench.workload import build_tree, mutate_tree, remove_tree  # noqa: E402


def _time(label: str, timings: dict[str, float], func) -> object:
    start = time.perf_counter()
    result = func()
    elapsed = time.perf_counter() - start
    timings[label] = round(elapsed, 5)
    return result


def run(files: int, seed: int, dirs: int, keep: bool) -> dict:
    base = Path(tempfile.mkdtemp(prefix="strata-bench-"))
    source = base / "source"
    store_path = base / "store"
    timings: dict[str, float] = {}
    try:
        build_tree(source, seed=seed, files=files, dirs=dirs)
        store = SnapshotStore(store_path)
        first = _time("snapshot_full_s", timings, lambda: store.snapshot(source, label="v1"))
        mutate_tree(source, seed=seed + 1, files=files, dirs=dirs)
        second = _time(
            "snapshot_incremental_s", timings, lambda: store.snapshot(source, label="v2")
        )
        _time("diff_s", timings, lambda: store.diff(first, second))
        target = base / "restored"
        _time("restore_s", timings, lambda: store.restore(second, target))
        verify = _time("verify_s", timings, lambda: store.verify())
        store.delete_snapshot(first)
        stats_before_gc = store.stats()
        _time("gc_s", timings, lambda: store.gc())
        stats_after_gc = store.stats()
        timings["total_s"] = round(sum(timings.values()), 5)
        result = {
            "files": files,
            "seed": seed,
            "source": str(source),
            "snapshots": [first, second],
            "timings": {key: round(value, 4) for key, value in timings.items()},
            "verify_ok": verify["ok"],
            "logical_bytes": stats_before_gc["logical_bytes"],
            "blob_bytes_before_gc": stats_before_gc["blob_bytes"],
            "blobs_before_gc": stats_before_gc["blobs"],
            "blobs_after_gc": stats_after_gc["blobs"],
        }
        if keep:
            result["kept"] = str(base)
        return result
    finally:
        if not keep:
            remove_tree(base)


def main() -> int:
    parser = argparse.ArgumentParser(description="STRATA benchmark")
    parser.add_argument("--files", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=23256)
    parser.add_argument("--dirs", type=int, default=24)
    parser.add_argument("--keep", action="store_true", help="keep the temporary tree")
    parser.add_argument("--json", action="store_true", help="print JSON only")
    args = parser.parse_args()
    result = run(args.files, args.seed, args.dirs, args.keep)
    if args.json:
        print(json.dumps(result, indent=1))
        return 0
    print(f"files={result['files']} seed={result['seed']} logical={result['logical_bytes']} bytes")
    for key, value in result["timings"].items():
        print(f"  {key:<26} {value:>9.4f} s")
    print(
        f"  verify_ok={result['verify_ok']} blobs before/after gc="
        f"{result['blobs_before_gc']}/{result['blobs_after_gc']}"
    )
    if "kept" in result:
        print(f"  kept={result['kept']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
