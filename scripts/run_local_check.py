#!/usr/bin/env python
"""One-command local reproduction of the STRATA task evidence.

Runs the whole validation on this machine (no Docker required):

* copies the starter workspace to a temp dir and applies ``harbor/solution``;
* runs the public + optimised pytest suites, ruff and package tests;
* runs the baseline/reference benchmarks and the cross-check;
* runs the fault-capture check and the identify/dedup check;
* runs the hidden verifier on the reference submission (and, with
  ``--with-baseline``, on the unmodified baseline; with ``--with-calibration``
  on four calibration variants);
* writes raw outputs under ``evidence/``.

Performance gates are calibrated on Linux (ext4, Python 3.12).  Run this script
on Linux (or WSL2) for authoritative timing evidence; on Windows the functional
checks pass but the absolute-duration caps are not meaningful.

Usage (from the repository root)::

    python scripts/run_local_check.py
    python scripts/run_local_check.py --with-baseline --with-calibration
    python scripts/run_local_check.py --skip-bench --skip-verifier
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STARTER = ROOT / "harbor" / "environment" / "workspace"
SOLUTION = ROOT / "harbor" / "solution"
VERIFIER = ROOT / "harbor" / "tests" / "verifier" / "run_verifier.py"
EVIDENCE = ROOT / "evidence"
FAULTS = ROOT / "harbor" / "tests" / "verifier" / "faults"


def _env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUTF8"] = "1"
    env.pop("PYTHONPATH", None)
    return env


def _run(command: list[str], cwd: Path, timeout: int = 900) -> tuple[int, str]:
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=_env(),
        )
        return completed.returncode, (completed.stdout or "") + (completed.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"


def _write(name: str, text: str) -> None:
    target = EVIDENCE / name
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text.rstrip() + "\n", encoding="utf-8")
    print(f"  wrote evidence/{name}")


def _copy_submission(dest: Path, with_solution: bool) -> None:
    shutil.copytree(
        STARTER,
        dest,
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc", ".pytest_cache", ".ruff_cache"),
    )
    if with_solution:
        shutil.copytree(SOLUTION / "strata", dest / "strata", dirs_exist_ok=True)
        shutil.copy2(
            SOLUTION / "tests" / "test_optimized.py", dest / "tests" / "test_optimized.py"
        )


def _pytest_summary(output: str) -> str:
    lines = [line.strip() for line in output.strip().splitlines() if line.strip()]
    for line in reversed(lines):
        if " passed" in line or " failed" in line or " error" in line:
            return line
    return lines[-1] if lines else "(no output)"


def _bench(cwd: Path, files: int, seed: int) -> dict:
    rc, output = _run(
        [sys.executable, "bench/bench.py", "--files", str(files), "--seed", str(seed), "--json"],
        cwd,
        timeout=600,
    )
    if rc != 0:
        return {"error": output.strip()[-400:]}
    start = output.find("{")
    try:
        return json.loads(output[start:])
    except ValueError:
        return {"error": output.strip()[-400:]}


def _verifier(submission: Path, label: str, timeout: int = 900) -> dict:
    out = EVIDENCE / f"verifier_{label}.json"
    reward_dir = EVIDENCE / f"reward_{label}"
    rc, output = _run(
        [
            sys.executable,
            str(VERIFIER),
            "--submission",
            str(submission),
            "--out",
            str(out),
            "--reward-dir",
            str(reward_dir),
        ],
        ROOT,
        timeout=timeout,
    )
    _write(f"verifier_{label}.txt", output)
    if not out.is_file():
        return {"error": output.strip()[-500:], "returncode": rc}
    return json.loads(out.read_text(encoding="utf-8"))


def _calibrate(work: Path, reference: Path) -> None:
    variants: dict[str, Path] = {}
    weak = work / "calib-weak"
    shutil.copytree(reference, weak)
    (weak / "tests" / "test_optimized.py").write_text(
        '"""Deliberately weak suite for calibration."""\n\n'
        "from pathlib import Path\n\n"
        "from strata import SnapshotStore\n\n\n"
        "def test_smoke(tmp_path: Path) -> None:\n"
        '    src = tmp_path / "src"\n'
        "    src.mkdir()\n"
        '    (src / "a.txt").write_bytes(b"a")\n'
        '    store = SnapshotStore(tmp_path / "store")\n'
        "    sid = store.snapshot(src)\n"
        "    assert len(sid) == 64\n",
        encoding="utf-8",
    )
    variants["weak_tests"] = weak

    scope = work / "calib-scope"
    shutil.copytree(reference, scope)
    with (scope / "pyproject.toml").open("a", encoding="utf-8") as handle:
        handle.write("\n# out-of-scope edit for calibration\n")
    variants["scope_violation"] = scope

    fault = work / "calib-fault"
    shutil.copytree(reference, fault)
    shutil.rmtree(fault / "strata")
    shutil.copytree(FAULTS / "fault_gc_latest_only" / "strata", fault / "strata")
    variants["semantic_fault"] = fault

    no_tests = work / "calib-notests"
    shutil.copytree(reference, no_tests)
    (no_tests / "tests" / "test_optimized.py").unlink()
    variants["no_tests"] = no_tests

    lines = [
        "Calibration variants — every variant must end with reward 0",
        "",
        "| variant | rubric | resolved | reward | blocking failed |",
        "| --- | --- | --- | --- | --- |",
    ]
    for label, submission in variants.items():
        print(f"calibration: {label}")
        result = _verifier(submission, label)
        if "error" in result:
            lines.append(f"| {label} | ERROR | - | - | {result['error'][:80]} |")
            continue
        failed = [key for key, value in result.get("blocking", {}).items() if not value]
        lines.append(
            f"| {label} | {result['rubric_score']:.2f} | {result['resolved']} | "
            f"{result['reward']:.0f} | {', '.join(failed) or 'none'} |"
        )
    _write("calibration.md", "\n".join(lines))


def main() -> int:
    parser = argparse.ArgumentParser(description="STRATA local evidence reproduction")
    parser.add_argument("--with-baseline", action="store_true", help="also verifier the baseline")
    parser.add_argument("--with-calibration", action="store_true", help="also run calibration variants")
    parser.add_argument("--skip-bench", action="store_true")
    parser.add_argument("--skip-verifier", action="store_true")
    parser.add_argument(
        "--deliveries",
        default=None,
        help="directory of sibling clawhunt-* deliveries for identify.py --check",
    )
    parser.add_argument("--keep", action="store_true")
    args = parser.parse_args()

    work = Path(tempfile.mkdtemp(prefix="strata-local-"))
    print(f"workdir: {work}")
    try:
        reference = work / "reference"
        baseline = work / "baseline"
        _copy_submission(reference, with_solution=True)
        _copy_submission(baseline, with_solution=False)

        print("tests")
        sections: list[str] = []
        baseline_pub_rc, baseline_pub = _run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_public.py"],
            baseline,
        )
        sections.append(
            f"$ python -m pytest -q tests/test_public.py   # unmodified starter\n"
            f"{baseline_pub.strip()}\n"
        )
        ref_pub_rc, ref_pub = _run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_public.py"],
            reference,
        )
        sections.append(
            f"$ python -m pytest -q tests/test_public.py   # reference solution\n"
            f"{ref_pub.strip()}\n"
        )
        opt_rc, opt_out = _run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider", "tests/test_optimized.py"],
            reference,
        )
        sections.append(
            f"$ python -m pytest -q tests/test_optimized.py   # reference regression suite\n"
            f"{opt_out.strip()}\n"
        )
        ruff_rc, ruff_version = _run([sys.executable, "-m", "ruff", "--version"], reference)
        if ruff_rc == 0:
            ruff_rc, ruff_out = _run(
                [sys.executable, "-m", "ruff", "check", "strata", "tests"], reference
            )
            ruff_line = f"ruff (reference): {'clean' if ruff_rc == 0 else 'FAILED'}"
        else:
            ruff_out = "ruff is not installed in this Python environment (skipped)"
            ruff_line = "ruff (reference): skipped (ruff not installed)"
        sections.append(
            f"$ python -m ruff check strata tests   # reference solution\n{ruff_out.strip()}\n"
        )
        sections.append(
            f"pytest public (baseline): {_pytest_summary(baseline_pub)}\n"
            f"pytest public (reference): {_pytest_summary(ref_pub)}\n"
            f"pytest optimized (reference): {_pytest_summary(opt_out)}\n"
            f"{ruff_line}\n"
        )
        _write("tests.txt", "\n".join(sections))

        if not args.skip_bench:
            print("bench")
            bench_lines = [
                "Deterministic synthetic benchmark (bench/bench.py, fixed seed 23256)",
                "Linux/WSL2 ext4, Python 3.12; timings are wall clock seconds.",
                "",
            ]
            for label, cwd in (("baseline", baseline), ("reference", reference)):
                for files in (2_000, 5_000):
                    data = _bench(cwd, files, 23256)
                    bench_lines.append(f"== {label} · files={files} ==")
                    if "error" in data:
                        bench_lines.append(f"ERROR: {data['error']}")
                    else:
                        timings = data["timings"]
                        bench_lines.append(
                            "  " + "  ".join(f"{key}={value:.4f}" for key, value in timings.items())
                        )
                        bench_lines.append(
                            f"  logical_bytes={data['logical_bytes']} blobs={data['blobs_before_gc']}"
                            f"/{data['blobs_after_gc']} verify_ok={data['verify_ok']}"
                        )
                    bench_lines.append("")
            _write("bench.txt", "\n".join(bench_lines))

        print("scripts: crosscheck, faults, identify")
        rc, out = _run([sys.executable, "scripts/crosscheck.py"], ROOT, timeout=600)
        _write("golden_crosscheck.txt", out if rc == 0 else out + "\nCROSSCHECK_EXIT=" + str(rc))
        rc, out = _run([sys.executable, "scripts/check_faults.py"], ROOT, timeout=900)
        _write("mutants.txt", out if rc == 0 else out + "\nFAULTS_EXIT=" + str(rc))
        rc, out = _run([sys.executable, "identify.py"], ROOT, timeout=300)
        _write("identify.txt", out)
        identify_cmd = [sys.executable, "identify.py", "--check"]
        if args.deliveries:
            identify_cmd += ["--deliveries", str(Path(args.deliveries).resolve())]
        rc, out = _run(identify_cmd, ROOT, timeout=900)
        if args.deliveries:
            out = f"$ identify.py --check --deliveries {args.deliveries}\n" + out
        _write("identify_check.txt", out)

        if not args.skip_verifier:
            print("verifier: reference")
            reference_result = _verifier(reference, "reference")
            if "rubric_score" in reference_result:
                print(
                    f"  reference: rubric={reference_result['rubric_score']} "
                    f"resolved={reference_result['resolved']} reward={reference_result['reward']}"
                )
            if args.with_baseline:
                print("verifier: baseline")
                baseline_result = _verifier(baseline, "baseline")
                if "rubric_score" in baseline_result:
                    print(
                        f"  baseline: rubric={baseline_result['rubric_score']} "
                        f"resolved={baseline_result['resolved']} reward={baseline_result['reward']}"
                    )
            if args.with_calibration:
                print("verifier: calibration")
                _calibrate(work, reference)

        package_rc, package_output = _run(
            [sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider"], ROOT, timeout=300
        )
        _write(
            "package_tests.txt",
            "$ python -m pytest -q   # package-level acceptance tests (repo root)\n"
            + package_output.strip()
            + ("\nPACKAGE_TESTS_EXIT=" + str(package_rc)),
        )
    finally:
        if args.keep:
            print(f"kept {work}")
        else:
            shutil.rmtree(work, ignore_errors=True)
    print("done")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
