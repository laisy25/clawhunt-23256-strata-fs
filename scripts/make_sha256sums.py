#!/usr/bin/env python
"""Rebuild SHA256SUMS for the whole delivery repository.

Excludes ``.git/``, caches, ``SHA256SUMS`` itself and the two evidence logs that
are written after the checksums exist (``evidence/checksums.txt`` and
``evidence/package_tests.txt``).
"""

from __future__ import annotations

import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
IGNORE_DIRS = {".git", "__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache",
               ".venv", "venv"}
EXCLUDE = {"SHA256SUMS", "evidence/checksums.txt", "evidence/package_tests.txt"}


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    lines = []
    for path in sorted(ROOT.rglob("*")):
        if not path.is_file():
            continue
        rel_path = path.relative_to(ROOT)
        if any(part in IGNORE_DIRS for part in rel_path.parts):
            continue
        rel = rel_path.as_posix()
        if rel in EXCLUDE:
            continue
        lines.append(f"{sha256(path)}  {rel}")
    target = ROOT / "SHA256SUMS"
    target.write_bytes(("\n".join(lines) + "\n").encode("utf-8"))
    print(f"wrote {target} ({len(lines)} files)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
