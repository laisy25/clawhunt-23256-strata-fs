#!/usr/bin/env python
"""Build the scope manifest for the STRATA verifier.

``manifest.json`` records SHA-256 digests of every protected starter file and
lists the only paths a solver may touch (``strata/**`` and
``tests/test_optimized.py``).  Re-run after changing any protected file.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / "harbor" / "environment" / "workspace"
VERIFIER = ROOT / "harbor" / "tests" / "verifier"

IGNORE_DIRS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".git"}
ALLOWED = ["strata/**", "tests/test_optimized.py"]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    protected: dict[str, str] = {}
    for path in sorted(STARTER.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(STARTER)
        if any(part in IGNORE_DIRS for part in rel.parts):
            continue
        rel_posix = rel.as_posix()
        if rel_posix.startswith("strata/") or rel_posix == "tests/test_optimized.py":
            continue
        protected[rel_posix] = sha256(path)
    manifest = {
        "task": "clawhunt-23256-strata-filesystem-optimization",
        "allowed": ALLOWED,
        "protected": protected,
    }
    target = VERIFIER / "manifest.json"
    target.write_text(json.dumps(manifest, ensure_ascii=False, indent=1) + "\n", encoding="utf-8")
    print(f"wrote {target} ({len(protected)} protected files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
