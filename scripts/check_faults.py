#!/usr/bin/env python
"""Check that the reference regression suite catches all injected faults.

For each package under ``harbor/tests/verifier/faults/`` the reference
submission is copied, its ``strata/`` package is replaced by the faulty variant
and ``tests/test_optimized.py`` is executed.  A fault counts as caught when the
suite fails.  The unmodified reference must pass the same suite.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / "harbor" / "environment" / "workspace"
SOLUTION = ROOT / "harbor" / "solution"
FAULTS = ROOT / "harbor" / "tests" / "verifier" / "faults"


def run_pytest(cwd: Path, target: str, timeout: int = 240) -> tuple[int, str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("PYTHONPATH", None)
    command = [
        sys.executable,
        "-m",
        "pytest",
        target,
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "no:asyncio",
        "-o",
        "addopts=",
    ]
    completed = subprocess.run(
        command, cwd=str(cwd), capture_output=True, text=True, encoding="utf-8",
        errors="replace", timeout=timeout, env=env,
    )
    return completed.returncode, (completed.stdout or "") + (completed.stderr or "")


def summary(output: str) -> str:
    lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
    for line in reversed(lines):
        if " passed" in line or " failed" in line or " error" in line:
            return line
    return lines[-1] if lines else "(no output)"


def build_reference(dest: Path) -> Path:
    workspace = dest / "reference"
    shutil.copytree(STARTER, workspace, ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
    shutil.copytree(SOLUTION / "strata", workspace / "strata", dirs_exist_ok=True)
    shutil.copy2(SOLUTION / "tests" / "test_optimized.py", workspace / "tests" / "test_optimized.py")
    return workspace


def main() -> int:
    work = Path(tempfile.mkdtemp(prefix="strata-faults-"))
    failures: list[str] = []
    try:
        reference = build_reference(work)
        rc, output = run_pytest(reference, "tests/test_optimized.py")
        print(f"reference: {summary(output)}")
        if rc != 0:
            failures.append("reference tests do not pass on the reference solution")
        for fault in sorted(FAULTS.iterdir()):
            if not (fault / "strata").is_dir():
                continue
            copy = work / fault.name
            shutil.copytree(reference, copy)
            shutil.rmtree(copy / "strata")
            shutil.copytree(fault / "strata", copy / "strata")
            rc, output = run_pytest(copy, "tests/test_optimized.py")
            public_rc, public_output = run_pytest(copy, "tests/test_public.py")
            caught = rc != 0
            print(
                f"{fault.name}: optimized={summary(output)} | public={summary(public_output)} "
                f"| {'CAUGHT' if caught else 'MISSED'}"
            )
            if not caught:
                failures.append(f"{fault.name}: reference tests did not catch the fault")
            if public_rc == 0:
                print(f"  (public tests alone do not catch {fault.name})")
    finally:
        shutil.rmtree(work, ignore_errors=True)
    if failures:
        print("FAULTS: FAILED")
        for item in failures:
            print("  -", item)
        return 1
    print("FAULTS: OK — reference suite passes on the reference and catches every injected fault")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
