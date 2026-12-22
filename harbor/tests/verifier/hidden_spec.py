"""Hidden workload sizes, seeds and gate thresholds for the STRATA verifier.

Thresholds were calibrated on Linux (WSL2 ext4, Python 3.12.3) against the
shipped baseline and reference solution; see ``RUBRIC.md`` and ``README.md``
for the measured values.  The verifier always times the baseline and the
submission on the same machine in the same run, so speed-up gates are relative
and robust to CPU speed; absolute caps leave a wide margin above the reference.
"""

from __future__ import annotations

# ---- timing pipeline -------------------------------------------------------
TIMING_FILES = 5_000
TIMING_DIRS = 36
BASELINE_SEEDS = (23256, 90417)
SOLVER_SEEDS = (23256, 90417, 55301)

# ---- scaling ---------------------------------------------------------------
SCALING_SMALL = 2_000
SCALING_LARGE = 6_000
SCALING_BASELINE_SEEDS = (23256,)
SCALING_SOLVER_SEEDS = (23256, 90417)

# ---- randomised correctness rounds ----------------------------------------
RANDOM_SEEDS = (23256, 90417, 55301)
RANDOM_FILES = 96

# ---- gates (blocking) ------------------------------------------------------
MIN_SPEEDUP_FULL = 4.0
MAX_FULL_SECONDS = 2.5
MIN_SPEEDUP_INCREMENTAL = 10.0
MAX_INCREMENTAL_SECONDS = 0.8
MAX_INCREMENTAL_RATIO = 0.35
MIN_SPEEDUP_DIFF = 8.0
MAX_DIFF_SECONDS = 0.8
MIN_SPEEDUP_GC = 5.0
MAX_GC_SECONDS = 0.8
MAX_RESTORE_SECONDS = 2.5
MIN_SPEEDUP_TOTAL = 6.0
MAX_TOTAL_SECONDS = 6.0
MAX_SCALING_RATIO = 5.0

# ---- performance bonus thresholds (non-blocking) --------------------------
BONUS_FULL_5 = 5.0
BONUS_FULL_7 = 7.0
BONUS_INCREMENTAL_20 = 20.0
BONUS_DIFF_15 = 15.0
BONUS_TOTAL_8 = 8.0

# ---- scoring ---------------------------------------------------------------
RESOLVE_SCORE = 85.0
MIN_TEST_FUNCTIONS = 4
MIN_TEST_ASSERTS = 10
FAULTS_REQUIRED = 2
