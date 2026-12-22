#!/usr/bin/env python
"""Rebuild evidence/MANIFEST.sha256.

Covers every evidence file except the manifest itself and the two log files that
are produced *after* the checksums exist (``checksums.txt``, ``package_tests.txt``).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
EVIDENCE = ROOT / "evidence"
EXCLUDE = {"MANIFEST.sha256", "checksums.txt", "package_tests.txt"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    lines = []
    for path in sorted(EVIDENCE.rglob("*")):
        if not path.is_file():
            continue
        rel = path.relative_to(EVIDENCE).as_posix()
        if rel in EXCLUDE:
            continue
        lines.append(f"{sha256(path)}  {rel}")
    target = EVIDENCE / "MANIFEST.sha256"
    target.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    print(f"wrote {target} ({len(lines)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
