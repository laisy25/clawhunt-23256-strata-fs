# Evidence Index — ClawHunt #23256 STRATA

All raw outputs were produced by `scripts/run_local_check.py --with-baseline --with-calibration`
on **WSL2 Ubuntu / ext4 / Python 3.12.3 / pytest 9.2.0 / ruff 0.17.6** (Linux environment
equivalent to the Docker grading environment; see `README.md` §6), except the solver-side
trial report and its Windows bench, which were produced by the trial solver on Windows 11 /
Python 3.14.0 and are labelled as such.

| File | What it is |
| --- | --- |
| `tests.txt` | Public tests (starter + reference), reference regression tests, ruff output |
| `bench.txt` | Deterministic `bench/bench.py` timings (2,000 and 5,000 files; baseline vs reference) |
| `golden_crosscheck.txt` | Baseline vs reference vs oracle agreement on ids, manifests, diffs, restores, GC, stats |
| `mutants.txt` | Reference suite passes on reference and catches each of the 3 injected faults (public tests comparison included) |
| `identify.txt` | Content fingerprints of the task package |
| `identify_check.txt` | Whole-file dedup check against sibling `clawhunt-*` deliveries (0 substantive overlap; 55 siblings / 37,990 files hashed; run on Windows against the final tree — the WSL attempt was stopped because hashing sibling repos over `/mnt/c` is very slow) |
| `verifier_reference.{json,txt}` + `reward_reference/` | Hidden verifier on the reference submission: 100.00/100, resolved=true, reward=1 |
| `verifier_baseline.{json,txt}` + `reward_baseline/` | Hidden verifier on the unmodified starter: 65.00/100, resolved=false, reward=0 |
| `verifier_weak_tests.{json,txt}` + `reward_weak_tests/` | Calibration: reference + weak test suite → 94.00, reward=0 (BC-5 fails) |
| `verifier_scope_violation.{json,txt}` + `reward_scope_violation/` | Calibration: reference + protected `pyproject.toml` edit → 95.00, reward=0 (BC-4 fails) |
| `verifier_semantic_fault.{json,txt}` + `reward_semantic_fault/` | Calibration: `fault_gc_latest_only` submission → 45.00, reward=0 (BC-1/BC-3/BC-5 fail) |
| `verifier_no_tests.{json,txt}` + `reward_no_tests/` | Calibration: reference without `tests/test_optimized.py` → 90.00, reward=0 (BC-5 fails) |
| `calibration.md` | Compact table of the four calibration variants |
| `package_tests.txt` | Package-level acceptance tests (`python -m pytest -q` at repository root): 10 passed |
| `model_trial/` | Blind strong-model trial: prompt, report, provenance, submission (`strata/`, `test_optimized.py`, `trial.diff`, `MANIFEST.sha256`), hidden-verifier result (100.00/100, resolved=true, 3/3 faults), per-file `SHA256SUMS` |
| `MANIFEST.sha256` | SHA-256 of every evidence file except itself, `checksums.txt` and `package_tests.txt` (the two logs written after the checksums exist) |
| `checksums.txt` | Output of `sha256sum -c SHA256SUMS` (130 files, all OK) |

`identify.txt` / `identify_check.txt`: `identify.txt` was produced in WSL; `identify_check.txt` records the
Windows run over the final tree (`55` sibling deliveries, `37,990` files hashed, `12` identical-content
matches, all boilerplate, `0` substantive). Both outputs are deterministic and OS-independent.

Note on protected-file hashes: `tests/test_public.py` received a one-line import-grouping blank
line (no semantic change) **after** the calibration runs recorded above; `manifest.json` was
rebuilt accordingly. The recorded verifier runs are otherwise identical to a rerun on the final
tree (the public tests and all checks are unchanged); `tests/test_package.py` verifies the final
tree against the rebuilt manifest and `SHA256SUMS`, and `sha256sum -c` passes on the final tree.
