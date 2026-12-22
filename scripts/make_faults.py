#!/usr/bin/env python
"""Build baseline_strata/ and faults/ for the STRATA verifier.

* ``baseline_strata/`` is an exact copy of the starter ``strata`` package (the
  slow but correct baseline used for relative timing).
* ``faults/<name>/strata/`` are copies of the reference solution with exactly
  one deliberate semantic defect.  They are used to check that a submission's
  own ``tests/test_optimized.py`` catches real bugs (test-quality rubric).
"""

from __future__ import annotations

import shutil
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / "harbor" / "environment" / "workspace" / "strata"
SOLUTION = ROOT / "harbor" / "solution" / "strata"
VERIFIER = ROOT / "harbor" / "tests" / "verifier"

GC_FAULT = '''    def _referenced_blobs(self) -> set[str]:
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
'''


def _patch_store(text: str, fault: str) -> str:
    if fault == "fault_stale_size_cache":
        old = '            and previous["mtime_ns"] == entry["mtime_ns"]\n'
        if old not in text:
            raise SystemExit("stale-cache patch target not found")
        return text.replace(old, "")
    if fault == "fault_gc_latest_only":
        start = text.index("    def _referenced_blobs(self) -> set[str]:")
        end = text.index("    def _copy_object(", start)
        return text[:start] + GC_FAULT + "\n" + text[end:]
    if fault == "fault_restore_no_metadata":
        old = (
            '                self._copy_object(entry["blob"], destination, entry["path"])\n'
            '                os.chmod(destination, entry["mode"])\n'
            '                os.utime(destination, ns=(entry["mtime_ns"], entry["mtime_ns"]))\n'
        )
        if old not in text:
            raise SystemExit("restore-metadata patch target not found")
        return text.replace(
            old, '                self._copy_object(entry["blob"], destination, entry["path"])\n'
        )
    raise SystemExit(f"unknown fault: {fault}")


FAULTS = ("fault_stale_size_cache", "fault_gc_latest_only", "fault_restore_no_metadata")


def main() -> int:
    baseline = VERIFIER / "baseline_strata"
    if baseline.exists():
        shutil.rmtree(baseline)
    shutil.copytree(STARTER, baseline, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    faults_dir = VERIFIER / "faults"
    if faults_dir.exists():
        shutil.rmtree(faults_dir)
    for fault in FAULTS:
        target = faults_dir / fault / "strata"
        shutil.copytree(SOLUTION, target, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        store_path = target / "store.py"
        patched = _patch_store(store_path.read_text(encoding="utf-8"), fault)
        store_path.write_text(patched, encoding="utf-8")
        print(f"built {fault}")
    print(f"baseline_strata + {len(FAULTS)} faults written under {VERIFIER}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
