#!/usr/bin/env python
"""Hidden verifier for the STRATA filesystem snapshot optimisation task.

Usage::

    python run_verifier.py --submission /app --out /logs/verifier/rubric.json \
        --reward-dir /logs/verifier

It checks, in order:

1. scope          protected files, allowed paths, forbidden imports/calls
2. correctness    API contract + hidden hand-written and randomised cases +
                  public tests + the timing pipeline's own outputs
3. incremental    metadata-cache correctness: same-size edits, touch, mode
                  changes, cross-source isolation, dedup/GC after deletes
4. performance    hidden timing pipeline (full/incremental snapshot, diff,
                  restore, gc), scaling and total speed-up vs the baseline
5. quality/style  AST-based checks for the code-quality and convention
                  rubric dimensions
6. test quality   tests/test_optimized.py exists, passes, and catches
                  injected semantic faults

The script always writes a result JSON and (optionally) a numeric reward to
``reward.txt``; it exits 0 when verification completed, regardless of verdict.
"""

from __future__ import annotations

import argparse
import ast
import importlib.util
import json
import os
import re
import shutil
import statistics
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

VERIFIER_DIR = Path(__file__).resolve().parent
if str(VERIFIER_DIR) not in sys.path:
    sys.path.insert(0, str(VERIFIER_DIR))

import hidden_cases  # noqa: E402
import hidden_spec  # noqa: E402
import oracle  # noqa: E402
import quality_check  # noqa: E402
import scope_check  # noqa: E402
import style_check  # noqa: E402
import workloads  # noqa: E402

TASK_NAME = "clawhunt-23256-strata-filesystem-optimization"
STAGE_KEYS = ("full", "incremental", "diff", "restore", "verify", "gc")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _load_package(name: str, path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(
        name, path / "__init__.py", submodule_search_locations=[str(path)]
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_submission(submission: Path) -> tuple[Any, str | None]:
    for name in [key for key in sys.modules if key == "strata" or key.startswith("strata.")]:
        del sys.modules[name]
    if str(submission) not in sys.path:
        sys.path.insert(0, str(submission))
    try:
        import strata  # type: ignore

        return strata, None
    except Exception as exc:  # pragma: no cover - reported in the result JSON
        return None, f"{type(exc).__name__}: {exc}"


def _subprocess_env() -> dict[str, str]:
    env = os.environ.copy()
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    env.pop("PYTHONPATH", None)
    return env


def _run_pytest(cwd: Path, args: list[str], timeout: int) -> tuple[int, str]:
    command = [
        sys.executable,
        "-m",
        "pytest",
        *args,
        "-q",
        "-p",
        "no:cacheprovider",
        "-p",
        "no:asyncio",
        "-p",
        "no:randomly",
        "-p",
        "no:xdist",
        "-p",
        "no:rerunfailures",
        "-p",
        "no:cov",
        "-o",
        "addopts=",
    ]
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=_subprocess_env(),
        )
        return completed.returncode, (completed.stdout or "") + (completed.stderr or "")
    except subprocess.TimeoutExpired:
        return 124, "TIMEOUT"
    except Exception as exc:  # pragma: no cover
        return 125, f"{type(exc).__name__}: {exc}"


def _timed(func: Any) -> tuple[Any, float]:
    start = time.perf_counter()
    value = func()
    return value, time.perf_counter() - start


def _median(values: list[float]) -> float:
    return float(statistics.median(values)) if values else 0.0


# ---------------------------------------------------------------------------
# API contract
# ---------------------------------------------------------------------------


def _api_checks(module: Any) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    base = Path(tempfile.mkdtemp(prefix="strata-api-"))
    src = base / "src"
    src.mkdir()
    oracle.write_bytes(src / "a.txt", b"alpha")
    oracle.write_bytes(src / "d" / "b.bin", bytes(range(96)))
    (src / "empty").mkdir()
    store = None

    def add(name: str, fn: Any) -> None:
        try:
            ok, detail = fn()
            checks.append(
                {"name": name, "passed": bool(ok), "detail": "" if ok else str(detail)[:300]}
            )
        except Exception as exc:  # noqa: BLE001 - reported as a failed check
            checks.append({"name": name, "passed": False, "detail": f"{type(exc).__name__}: {exc}"})

    def exports() -> tuple[bool, str]:
        names = (
            "SnapshotStore",
            "StoreConfig",
            "StrataError",
            "SnapshotError",
            "RestoreError",
            "CorruptStoreError",
        )
        missing = [name for name in names if not hasattr(module, name)]
        if missing:
            return False, f"missing exports: {missing}"
        hierarchy = all(
            issubclass(getattr(module, name), getattr(module, "StrataError"))
            for name in ("SnapshotError", "RestoreError", "CorruptStoreError")
        )
        return hierarchy, "error classes must inherit StrataError"

    add("api:exports_and_error_hierarchy", exports)

    def config_contract() -> tuple[bool, str]:
        config = module.StoreConfig(base / "cfg")
        if not isinstance(config.root, Path):
            return False, f"StoreConfig.root is {type(config.root).__name__}"
        for bad in ("", "   "):
            try:
                module.StoreConfig(bad)
            except ValueError:
                continue
            return False, f"StoreConfig({bad!r}) did not raise ValueError"
        try:
            module.StoreConfig(123)
        except (TypeError, ValueError):
            pass
        else:
            return False, "StoreConfig(123) did not raise"
        try:
            setattr(config, "root", base)
        except Exception:
            return True, ""
        return False, "StoreConfig instance is mutable"

    add("api:config_contract", config_contract)

    def store_init() -> tuple[bool, str]:
        nonlocal store
        store = module.SnapshotStore(module.StoreConfig(base / "store"))
        root = base / "store"
        for name in ("objects", "snapshots", "tmp"):
            if not (root / name).is_dir():
                return False, f"missing directory {name}/"
        if not (root / "strata.json").is_file():
            return False, "missing strata.json"
        again = module.SnapshotStore(str(root))
        return again.root == root, f"reopened root {again.root!r} != {root!r}"

    add("api:store_layout_and_constructor", store_init)

    def snapshot_contract() -> tuple[bool, str]:
        expected = oracle.scan_state(src)
        sid = store.snapshot(src)
        if not isinstance(sid, str) or len(sid) != 64:
            return False, f"snapshot id is {sid!r}"
        if sid != expected["id"]:
            return False, f"id {sid} != oracle {expected['id']}"
        rows = store.list_snapshots()
        if not isinstance(rows, list) or len(rows) != 1:
            return False, f"list_snapshots={rows!r}"
        row = rows[0]
        for key in ("id", "label", "created_at", "entries", "dirs", "logical_bytes"):
            if key not in row:
                return False, f"list row missing {key}"
        if row["label"] != "":
            return False, f"default label is {row['label']!r}"
        return sid == row["id"], "list row id mismatch"

    add("api:snapshot_and_list", snapshot_contract)

    def restore_contract() -> tuple[bool, str]:
        sid = store.list_snapshots()[0]["id"]
        counts = store.restore(sid, base / "restored")
        required = {"files", "symlinks", "dirs"}
        if not isinstance(counts, dict) or not required <= set(counts):
            return False, f"restore returned {counts!r}"
        if (base / "restored" / "a.txt").read_bytes() != b"alpha":
            return False, "restored content differs"
        return counts == {"files": 2, "symlinks": 0, "dirs": 2}, f"counts={counts!r}"

    add("api:restore_shape_and_counts", restore_contract)

    def diff_contract() -> tuple[bool, str]:
        sid = store.list_snapshots()[0]["id"]
        result = store.diff(sid, sid)
        keys = {"added", "removed", "modified", "type_changed"}
        if not isinstance(result, dict) or set(result) != keys:
            return False, f"diff keys {result!r}"
        return all(value == [] for value in result.values()), f"self diff {result!r}"

    add("api:diff_shape", diff_contract)

    def gc_and_verify() -> tuple[bool, str]:
        report = store.gc()
        if not isinstance(report, dict) or not {
            "removed_blobs",
            "freed_bytes",
            "kept_blobs",
        } <= set(report):
            return False, f"gc returned {report!r}"
        verify = store.verify()
        if not isinstance(verify, dict) or not {"ok", "snapshots", "blobs", "problems"} <= set(
            verify
        ):
            return False, f"verify returned {verify!r}"
        if verify["ok"] is not True or verify["snapshots"] != 1:
            return False, f"verify={verify!r}"
        return report["removed_blobs"] == 0, f"gc on clean store removed {report!r}"

    add("api:gc_and_verify_shape", gc_and_verify)

    def errors() -> tuple[bool, str]:
        try:
            store.snapshot(base / "missing-dir")
        except module.SnapshotError:
            pass
        except Exception as exc:
            return False, f"snapshot(missing) raised {type(exc).__name__}"
        else:
            return False, "snapshot(missing) did not raise"
        try:
            store.restore("0" * 64, base / "nowhere")
        except module.SnapshotError:
            pass
        except Exception as exc:
            return False, f"restore(unknown) raised {type(exc).__name__}"
        else:
            return False, "restore(unknown) did not raise"
        if store.delete_snapshot("0" * 64) is not False:
            return False, "delete_snapshot(unknown) should return False"
        return True, ""

    add("api:error_types", errors)
    try:
        oracle.remove_tree(base)
    except Exception:
        pass
    return checks


# ---------------------------------------------------------------------------
# hidden cases
# ---------------------------------------------------------------------------


def _run_cases(module: Any, cases: list[tuple[str, Any]]) -> list[dict[str, Any]]:
    checks: list[dict[str, Any]] = []
    for name, func in cases:
        case_base = Path(tempfile.mkdtemp(prefix=f"strata-case-{name}-"))
        try:
            checks.extend(func(module, case_base))
        except Exception as exc:  # noqa: BLE001 - reported, never raised
            checks.append(
                {
                    "name": f"{name}:case_crash",
                    "passed": False,
                    "detail": f"{type(exc).__name__}: {exc}",
                }
            )
        finally:
            oracle.remove_tree(case_base)
    return checks


def _public_tests(submission: Path) -> dict[str, Any]:
    rc, output = _run_pytest(submission, ["tests/test_public.py"], timeout=240)
    passed = rc == 0 and re.search(r"\b\d+ passed\b", output) is not None
    tail = "\n".join(output.strip().splitlines()[-4:])
    return {"name": "public_tests", "passed": passed, "returncode": rc, "tail": tail}


# ---------------------------------------------------------------------------
# timing pipeline
# ---------------------------------------------------------------------------


def _run_pipeline(mod: Any, seed: int, files: int, dirs: int) -> dict[str, Any]:
    """Time and validate one complete snapshot/diff/restore/gc pipeline."""
    base = Path(tempfile.mkdtemp(prefix=f"strata-pipe-{seed}-"))
    result: dict[str, Any] = {
        "seed": seed,
        "files": files,
        "error": None,
        "correct": False,
        "checks": {},
        "timings": {},
        "details": {},
    }
    try:
        source = base / "source"
        workloads.build_tree(source, seed=seed, files=files, dirs=dirs)
        state1 = oracle.scan_state(source)
        store = mod.SnapshotStore(base / "store")
        sid1, t_full = _timed(lambda: store.snapshot(source, label="v1"))
        checks = {"full": sid1 == state1["id"]}
        try:
            manifest = oracle.read_manifest(store.root, sid1)
            checks["manifest"] = (
                manifest.get("dirs") == state1["dirs"]
                and manifest.get("entries") == state1["entries"]
            )
        except Exception as exc:  # noqa: BLE001
            checks["manifest"] = False
            result["details"]["manifest_error"] = f"{type(exc).__name__}: {exc}"
        workloads.mutate_tree(source, seed=seed, files=files, dirs=dirs)
        state2 = oracle.scan_state(source)
        sid2, t_incr = _timed(lambda: store.snapshot(source, label="v2"))
        checks["incremental"] = sid2 == state2["id"]
        expected_diff = oracle.diff_maps(
            oracle.tree_maps(state1["dirs"], state1["entries"]),
            oracle.tree_maps(state2["dirs"], state2["entries"]),
        )
        actual_diff, t_diff = _timed(lambda: store.diff(sid1, sid2))
        checks["diff"] = actual_diff == expected_diff
        target = base / "restored"
        counts, t_restore = _timed(lambda: store.restore(sid2, target))
        ok_restore, detail_restore = oracle.compare_tree(target, state2["dirs"], state2["entries"])
        checks["restore"] = ok_restore
        result["details"]["restore"] = detail_restore
        verify, t_verify = _timed(lambda: store.verify())
        checks["verify"] = bool(verify.get("ok")) and not verify.get("problems")
        store.delete_snapshot(sid1)
        unique1 = oracle.unique_file_contents(state1["dirs"], state1["entries"])
        unique2 = oracle.unique_file_contents(state2["dirs"], state2["entries"])
        removed_expected = set(unique1) - set(unique2)
        freed_expected = sum(unique1[blob] for blob in removed_expected)
        report, t_gc = _timed(lambda: store.gc())
        checks["gc"] = (
            report.get("removed_blobs") == len(removed_expected)
            and report.get("freed_bytes") == freed_expected
            and report.get("kept_blobs") == len(set(unique2))
        )
        verify_after = store.verify()
        checks["verify_after_gc"] = bool(verify_after.get("ok")) and not verify_after.get(
            "problems"
        )
        timings = {
            "full": t_full,
            "incremental": t_incr,
            "diff": t_diff,
            "restore": t_restore,
            "verify": t_verify,
            "gc": t_gc,
        }
        timings["total"] = sum(timings[key] for key in STAGE_KEYS)
        result["timings"] = timings
        result["checks"] = checks
        result["correct"] = all(checks.values())
        result["restored_counts"] = counts
    except Exception as exc:  # noqa: BLE001 - solver failure is a result, not a crash
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        oracle.remove_tree(base)
    return result


def _run_full_snapshot(mod: Any, seed: int, files: int, dirs: int) -> dict[str, Any]:
    """Time only the first (full) snapshot, used for the scaling gate."""
    base = Path(tempfile.mkdtemp(prefix=f"strata-scale-{seed}-{files}-"))
    result: dict[str, Any] = {
        "seed": seed,
        "files": files,
        "error": None,
        "correct": False,
        "seconds": 0.0,
    }
    try:
        source = base / "source"
        workloads.build_tree(source, seed=seed, files=files, dirs=dirs)
        expected = oracle.scan_state(source)
        store = mod.SnapshotStore(base / "store")
        sid, seconds = _timed(lambda: store.snapshot(source, label="scale"))
        result["seconds"] = seconds
        result["correct"] = sid == expected["id"]
    except Exception as exc:  # noqa: BLE001
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        oracle.remove_tree(base)
    return result


def _run_performance(solver: Any, baseline: Any) -> dict[str, Any]:
    files = hidden_spec.TIMING_FILES
    dirs = hidden_spec.TIMING_DIRS
    baseline_runs = [
        _run_pipeline(baseline, seed, files, dirs) for seed in hidden_spec.BASELINE_SEEDS
    ]
    solver_runs = [_run_pipeline(solver, seed, files, dirs) for seed in hidden_spec.SOLVER_SEEDS]
    baseline_sane = all(run["correct"] for run in baseline_runs)
    solver_correct = all(run["correct"] for run in solver_runs)
    solver_errors = [run["error"] for run in solver_runs if run["error"]]
    baseline_errors = [run["error"] for run in baseline_runs if run["error"]]

    def stage_medians(runs: list[dict[str, Any]]) -> dict[str, float]:
        medians: dict[str, float] = {}
        for key in (*STAGE_KEYS, "total"):
            values = [run["timings"].get(key) for run in runs if run.get("timings")]
            medians[key] = _median([float(v) for v in values if v is not None])
        return medians

    baseline_medians = stage_medians(baseline_runs)
    solver_medians = stage_medians(solver_runs)

    def speedup(key: str) -> float:
        solver_value = solver_medians.get(key, 0.0)
        baseline_value = baseline_medians.get(key, 0.0)
        if solver_value <= 0:
            return 0.0
        return baseline_value / solver_value

    speedups = {key: round(speedup(key), 2) for key in (*STAGE_KEYS, "total")}

    scaling_runs: dict[str, list[dict[str, Any]]] = {"baseline": [], "solver": []}
    for side, mod, seeds in (
        ("baseline", baseline, hidden_spec.SCALING_BASELINE_SEEDS),
        ("solver", solver, hidden_spec.SCALING_SOLVER_SEEDS),
    ):
        for seed in seeds:
            for count in (hidden_spec.SCALING_SMALL, hidden_spec.SCALING_LARGE):
                scaling_runs[side].append(_run_full_snapshot(mod, seed, count, dirs))

    def scaling_ratio(side: str) -> float:
        runs = scaling_runs[side]
        small = [run["seconds"] for run in runs if run["files"] == hidden_spec.SCALING_SMALL]
        large = [run["seconds"] for run in runs if run["files"] == hidden_spec.SCALING_LARGE]
        small_median = _median(small)
        large_median = _median(large)
        if small_median <= 0:
            return float("inf")
        return round(large_median / small_median, 3)

    baseline_scaling = scaling_ratio("baseline")
    solver_scaling = scaling_ratio("solver")
    scaling_correct = all(run["correct"] for run in scaling_runs["solver"])

    incremental_ratio = (
        round(solver_medians["incremental"] / solver_medians["full"], 3)
        if solver_medians.get("full", 0.0) > 0
        else float("inf")
    )
    gates = {
        "full": (
            speedups["full"] >= hidden_spec.MIN_SPEEDUP_FULL
            and solver_medians["full"] <= hidden_spec.MAX_FULL_SECONDS
        ),
        "incremental": (
            speedups["incremental"] >= hidden_spec.MIN_SPEEDUP_INCREMENTAL
            and solver_medians["incremental"] <= hidden_spec.MAX_INCREMENTAL_SECONDS
            and incremental_ratio <= hidden_spec.MAX_INCREMENTAL_RATIO
        ),
        "diff": (
            speedups["diff"] >= hidden_spec.MIN_SPEEDUP_DIFF
            and solver_medians["diff"] <= hidden_spec.MAX_DIFF_SECONDS
        ),
        "gc": (
            speedups["gc"] >= hidden_spec.MIN_SPEEDUP_GC
            and solver_medians["gc"] <= hidden_spec.MAX_GC_SECONDS
        ),
        "restore": solver_medians["restore"] <= hidden_spec.MAX_RESTORE_SECONDS,
        "total": (
            speedups["total"] >= hidden_spec.MIN_SPEEDUP_TOTAL
            and solver_medians["total"] <= hidden_spec.MAX_TOTAL_SECONDS
        ),
        "scaling": solver_scaling <= hidden_spec.MAX_SCALING_RATIO and scaling_correct,
    }
    gate = all(gates.values()) and solver_correct and baseline_sane

    score = 0.0
    if gate:
        score = 12.0
        if speedups["full"] >= hidden_spec.BONUS_FULL_5:
            score += 3.0
        if speedups["full"] >= hidden_spec.BONUS_FULL_7:
            score += 2.0
        if speedups["incremental"] >= hidden_spec.BONUS_INCREMENTAL_20:
            score += 3.0
        if speedups["diff"] >= hidden_spec.BONUS_DIFF_15:
            score += 2.0
        if speedups["total"] >= hidden_spec.BONUS_TOTAL_8:
            score += 3.0
    return {
        "error": "; ".join(solver_errors) if solver_errors else None,
        "baseline_error": "; ".join(baseline_errors) if baseline_errors else None,
        "gate_passed": gate,
        "gates": gates,
        "score": round(score, 2),
        "max": 25.0,
        "files": files,
        "dirs": dirs,
        "baseline_sane": baseline_sane,
        "solver_correct": solver_correct,
        "baseline_medians_s": {k: round(v, 5) for k, v in baseline_medians.items()},
        "solver_medians_s": {k: round(v, 5) for k, v in solver_medians.items()},
        "speedups": speedups,
        "incremental_ratio": incremental_ratio,
        "scaling": {
            "small_files": hidden_spec.SCALING_SMALL,
            "large_files": hidden_spec.SCALING_LARGE,
            "baseline_ratio": baseline_scaling,
            "solver_ratio": solver_scaling,
            "baseline_runs_s": [round(run["seconds"], 4) for run in scaling_runs["baseline"]],
            "solver_runs_s": [round(run["seconds"], 4) for run in scaling_runs["solver"]],
            "solver_correct": scaling_correct,
        },
        "baseline_runs": [
            {
                "seed": run["seed"],
                "correct": run["correct"],
                "error": run["error"],
                "timings": {k: round(v, 5) for k, v in run["timings"].items()},
                "checks": run["checks"],
            }
            for run in baseline_runs
        ],
        "solver_runs": [
            {
                "seed": run["seed"],
                "correct": run["correct"],
                "error": run["error"],
                "timings": {k: round(v, 5) for k, v in run["timings"].items()},
                "checks": run["checks"],
                "details": run.get("details", {}),
            }
            for run in solver_runs
        ],
    }


# ---------------------------------------------------------------------------
# test quality
# ---------------------------------------------------------------------------


def _fault_names() -> list[Path]:
    faults_dir = VERIFIER_DIR / "faults"
    if not faults_dir.is_dir():
        return []
    return sorted(path for path in faults_dir.iterdir() if (path / "strata").is_dir())


def _test_quality(submission: Path, module: Any) -> dict[str, Any]:
    test_path = submission / "tests" / "test_optimized.py"
    result: dict[str, Any] = {
        "score": 0.0,
        "max": 10.0,
        "exists": test_path.is_file(),
        "test_functions": 0,
        "asserts": 0,
        "passes_on_solver": False,
        "faults_caught": [],
        "faults_total": 0,
        "blocking_passed": False,
        "notes": [],
    }
    if not test_path.is_file():
        result["notes"].append("tests/test_optimized.py is missing")
        return result
    try:
        text = test_path.read_text(encoding="utf-8")
        tree = ast.parse(text)
    except Exception as exc:  # noqa: BLE001
        result["notes"].append(f"cannot parse tests/test_optimized.py: {type(exc).__name__}: {exc}")
        return result
    test_functions = [
        node
        for node in ast.walk(tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
        and node.name.startswith("test_")
    ]
    asserts = sum(1 for node in ast.walk(tree) if isinstance(node, ast.Assert))
    result["test_functions"] = len(test_functions)
    result["asserts"] = asserts
    result["test_names"] = [node.name for node in test_functions]

    rc, output = _run_pytest(submission, ["tests/test_optimized.py"], timeout=240)
    result["passes_on_solver"] = rc == 0 and re.search(r"\b\d+ passed\b", output) is not None
    if not result["passes_on_solver"]:
        result["notes"].append("tests/test_optimized.py does not pass on the submission")
        result["solver_output_tail"] = "\n".join(output.strip().splitlines()[-5:])
        return result

    score = 4.0
    structure_ok = len(test_functions) >= hidden_spec.MIN_TEST_FUNCTIONS and (
        asserts >= hidden_spec.MIN_TEST_ASSERTS
    )
    if structure_ok:
        score += 2.0
    result["structure_bonus"] = structure_ok

    faults = _fault_names()
    result["faults_total"] = len(faults)
    for fault in faults:
        temp_dir = Path(tempfile.mkdtemp(prefix="strata-fault-"))
        try:
            copy_dir = temp_dir / "submission"
            shutil.copytree(
                submission,
                copy_dir,
                ignore=shutil.ignore_patterns(
                    ".git",
                    "__pycache__",
                    ".pytest_cache",
                    ".ruff_cache",
                    ".mypy_cache",
                    "*.pyc",
                    ".venv",
                    "venv",
                ),
            )
            shutil.rmtree(copy_dir / "strata", ignore_errors=True)
            shutil.copytree(fault / "strata", copy_dir / "strata")
            fault_rc, fault_output = _run_pytest(copy_dir, ["tests/test_optimized.py"], timeout=180)
            caught = fault_rc != 0 and re.search(r"\b\d+ failed\b", fault_output) is not None
            result["faults_caught"].append({"fault": fault.name, "caught": caught})
        except Exception as exc:  # pragma: no cover
            result["faults_caught"].append(
                {"fault": fault.name, "caught": False, "error": str(exc)}
            )
        finally:
            shutil.rmtree(temp_dir, ignore_errors=True)

    caught_count = sum(1 for item in result["faults_caught"] if item["caught"])
    if caught_count >= hidden_spec.FAULTS_REQUIRED:
        score += 4.0
        result["blocking_passed"] = True
    elif caught_count == 1:
        score += 2.0
    result["score"] = round(score, 2)
    return result


# ---------------------------------------------------------------------------
# main
# ---------------------------------------------------------------------------


def _read_sources(submission: Path) -> dict[str, str]:
    sources: dict[str, str] = {}
    strata_dir = submission / "strata"
    if not strata_dir.is_dir():
        return sources
    for path in sorted(strata_dir.rglob("*.py")):
        rel = path.relative_to(submission).as_posix()
        try:
            sources[rel] = path.read_text(encoding="utf-8")
        except Exception:  # noqa: BLE001 - unreadable files are reported elsewhere
            continue
    return sources


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="STRATA hidden verifier")
    parser.add_argument("--submission", default="/app")
    parser.add_argument("--out", default=None, help="write full result JSON here")
    parser.add_argument("--reward-dir", default=None, help="write reward.txt and rubric.json here")
    parser.add_argument("--quiet", action="store_true")
    args = parser.parse_args(argv)

    submission = Path(args.submission).resolve()
    started = time.time()
    manifest_path = VERIFIER_DIR / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    scope = scope_check.check_scope(submission, manifest)

    module, import_error = _load_submission(submission)
    result: dict[str, Any] = {
        "task": TASK_NAME,
        "submission": str(submission),
        "generated_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
        "verifier_version": "1.0",
    }

    if module is None:
        result.update(
            {
                "reward": 0.0,
                "resolved": False,
                "rubric_score": 0.0,
                "blocking": {
                    "correctness": False,
                    "performance": False,
                    "incremental_consistency": False,
                    "scope": bool(scope["ok"]),
                    "test_quality": False,
                },
                "import_error": import_error,
                "scope": scope,
            }
        )
        _emit(result, args)
        if not args.quiet:
            print(f"import failed: {import_error}")
        return 0

    baseline, baseline_error = None, None
    if (VERIFIER_DIR / "baseline_strata" / "__init__.py").is_file():
        try:
            baseline = _load_package("strata_baseline", VERIFIER_DIR / "baseline_strata")
        except Exception as exc:  # pragma: no cover
            baseline_error = f"{type(exc).__name__}: {exc}"
    else:
        baseline_error = "baseline_strata package is missing"

    api_checks = _api_checks(module)
    core_checks = _run_cases(module, hidden_cases.CORE_CASES)
    incremental_checks = _run_cases(module, hidden_cases.INCREMENTAL_CASES)
    public = _public_tests(submission)
    sources = _read_sources(submission)
    quality = quality_check.run_quality_checks(sources, module)
    style = style_check.run_style_checks(sources)
    test_quality = _test_quality(submission, module)

    if baseline is None:
        performance = {
            "error": f"baseline unavailable: {baseline_error}",
            "gate_passed": False,
            "gates": {},
            "score": 0.0,
            "max": 25.0,
            "baseline_sane": False,
            "solver_correct": False,
            "speedups": {},
            "solver_medians_s": {},
            "baseline_medians_s": {},
            "incremental_ratio": None,
            "scaling": {},
        }
    else:
        performance = _run_performance(module, baseline)

    api_ok = all(item["passed"] for item in api_checks)
    core_ok = all(item["passed"] for item in core_checks)
    incremental_ok = all(item["passed"] for item in incremental_checks)
    public_ok = bool(public["passed"])
    perf_correct = bool(performance.get("solver_correct"))
    correctness_ok = api_ok and core_ok and public_ok and perf_correct
    perf_ok = bool(performance.get("gate_passed"))
    scope_ok = bool(scope["ok"])
    test_ok = bool(test_quality.get("blocking_passed"))

    blocking = {
        "correctness": correctness_ok,
        "performance": perf_ok,
        "incremental_consistency": incremental_ok,
        "scope": scope_ok,
        "test_quality": test_ok,
    }

    correctness_score = 35.0 if correctness_ok else 0.0
    performance_score = float(performance.get("score", 0.0))
    incremental_score = 10.0 if incremental_ok else 0.0
    quality_score = float(quality.get("score", 0.0))
    test_quality_score = float(test_quality.get("score", 0.0))
    scope_score = 5.0 if scope_ok else 0.0
    conventions_score = float(style.get("score", 0.0))

    total = round(
        correctness_score
        + performance_score
        + incremental_score
        + quality_score
        + test_quality_score
        + scope_score
        + conventions_score,
        2,
    )
    resolved = all(blocking.values()) and total >= hidden_spec.RESOLVE_SCORE
    reward = 1.0 if resolved else 0.0

    failed = [
        {"name": item["name"], "detail": item["detail"]}
        for item in [*api_checks, *core_checks, *incremental_checks]
        if not item["passed"]
    ]
    if not public_ok:
        failed.append({"name": "public_tests", "detail": public.get("tail", "")})

    result.update(
        {
            "reward": reward,
            "resolved": resolved,
            "rubric_score": total,
            "blocking": blocking,
            "dimensions": {
                "correctness": {
                    "score": correctness_score,
                    "max": 35.0,
                    "passed": correctness_ok,
                    "api_ok": api_ok,
                    "core_cases_ok": core_ok,
                    "public_ok": public_ok,
                    "timing_outputs_ok": perf_correct,
                },
                "performance": {
                    "score": performance_score,
                    "max": 25.0,
                    "passed": perf_ok,
                    "speedups": performance.get("speedups"),
                    "solver_medians_s": performance.get("solver_medians_s"),
                    "baseline_medians_s": performance.get("baseline_medians_s"),
                    "incremental_ratio": performance.get("incremental_ratio"),
                    "scaling": performance.get("scaling"),
                    "gates": performance.get("gates"),
                    "error": performance.get("error"),
                },
                "incremental_consistency": {
                    "score": incremental_score,
                    "max": 10.0,
                    "passed": incremental_ok,
                },
                "code_quality": {"score": quality_score, "max": 10.0},
                "test_quality": {
                    "score": test_quality_score,
                    "max": 10.0,
                    "passed": test_ok,
                    "faults_caught": sum(
                        1 for item in test_quality.get("faults_caught", []) if item.get("caught")
                    ),
                    "faults_total": test_quality.get("faults_total"),
                },
                "scope": {"score": scope_score, "max": 5.0, "passed": scope_ok},
                "conventions": {"score": conventions_score, "max": 5.0},
            },
            "details": {
                "api": api_checks,
                "core_cases": core_checks,
                "incremental_cases": incremental_checks,
                "failed": failed,
                "public": public,
                "performance": performance,
                "code_quality": quality,
                "conventions": style,
                "test_quality": test_quality,
                "scope": scope,
            },
            "elapsed_s": round(time.time() - started, 2),
        }
    )
    _emit(result, args)

    if not args.quiet:
        print(
            f"rubric={total:.2f}/100 resolved={resolved} reward={reward:.0f} | "
            f"correctness={correctness_ok} performance={perf_ok} "
            f"incremental={incremental_ok} scope={scope_ok} test_quality={test_ok}"
        )
        if failed:
            first = failed[0]
            detail = first["detail"][:140]
            print(f"failed checks: {len(failed)} (first: {first['name']} — {detail})")
        if performance.get("error"):
            print("performance error:", performance["error"])
        elif performance.get("speedups"):
            print(
                f"speedups={performance['speedups']} "
                f"solver_total={performance.get('solver_medians_s', {}).get('total')}s "
                f"baseline_total={performance.get('baseline_medians_s', {}).get('total')}s"
            )
            print(
                f"scaling={performance.get('scaling', {}).get('solver_ratio')}x "
                f"(baseline {performance.get('scaling', {}).get('baseline_ratio')}x) "
                f"incremental/full={performance.get('incremental_ratio')}"
            )
        caught = sum(1 for item in test_quality.get("faults_caught", []) if item.get("caught"))
        print(
            f"quality={quality_score}/10 conventions={conventions_score}/5 "
            f"test_quality={test_quality_score}/10 "
            f"faults_caught={caught}/{test_quality.get('faults_total')}"
        )
    return 0


def _emit(result: dict[str, Any], args: argparse.Namespace) -> None:
    text = json.dumps(result, ensure_ascii=False, indent=1)
    if args.out:
        out_path = Path(args.out)
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(text + "\n", encoding="utf-8")
    if args.reward_dir:
        reward_dir = Path(args.reward_dir)
        reward_dir.mkdir(parents=True, exist_ok=True)
        (reward_dir / "reward.txt").write_text(f"{result['reward']:.0f}\n", encoding="utf-8")
        (reward_dir / "rubric.json").write_text(text + "\n", encoding="utf-8")


if __name__ == "__main__":
    raise SystemExit(main())
