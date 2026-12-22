"""Hidden deterministic workload generator for the STRATA verifier.

All data is synthetic and derived from fixed seeds.  Trees are written below a
temporary directory chosen by the verifier; nothing outside that directory is
touched.  Mutations model normal writes: rewritten files always receive a new
``mtime_ns`` so that metadata-based incremental caching is sound.
"""

from __future__ import annotations

import os
import random
import stat
from pathlib import Path

import oracle

SHARED_POOL = 11


def _shared_blob(seed: int, pool: int) -> bytes:
    base = f"strata-hidden:{seed}:{pool}:".encode("ascii")
    return base * (7 + pool)


def content(seed: int, index: int, variant: int = 0) -> bytes:
    """Deterministic content for a generated file index and variant."""
    mixed = (seed * 1_000_003 + variant * 97_409 + index * 2_654_435_761) & 0xFFFFFFFF
    rng = random.Random(mixed)
    if index % 23 == 0:
        return b""
    if index % 7 == 3:
        return _shared_blob(seed, index % SHARED_POOL)
    size = 120 + rng.randrange(0, 2200)
    return rng.randbytes(size)


def file_path(index: int, dirs: int) -> str:
    """Deterministic relative path for a generated file index."""
    group = index % max(1, dirs)
    sub = (index // max(1, dirs)) % 2
    return f"g{group:02d}/h{sub}/f{index:04d}.bin"


def build_tree(
    root: str | os.PathLike[str],
    seed: int,
    files: int,
    dirs: int,
    with_links: bool = True,
) -> dict[str, int]:
    """Create a deterministic timing tree below ``root`` and return counts."""
    base = Path(root)
    base.mkdir(parents=True, exist_ok=True)
    for index in range(files):
        path = base / file_path(index, dirs)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content(seed, index))
    for group in range(dirs):
        for sub in (0, 1):
            (base / f"g{group:02d}" / f"h{sub}").mkdir(parents=True, exist_ok=True)
    for index in range(4):
        (base / f"empty-dir-{index}").mkdir(parents=True, exist_ok=True)
    (base / "nested" / "empty" / "leaf").mkdir(parents=True, exist_ok=True)
    links = 0
    if with_links:
        links += int(oracle.try_symlink("g00/h0", base / "link-to-dir"))
        links += int(oracle.try_symlink("missing-target", base / "broken-link"))
        links += int(oracle.try_symlink(file_path(3, dirs), base / "link-to-file"))
    return {"files": files, "dirs": dirs * 2 + 5, "symlinks": links}


def mutate_tree(
    root: str | os.PathLike[str],
    seed: int,
    files: int,
    dirs: int,
    with_links: bool = True,
    phase: int = 1,
) -> dict[str, int]:
    """Apply one deterministic round of normal edits to a timing tree."""
    base = Path(root)
    counts = {"modified": 0, "added": 0, "deleted": 0, "renamed": 0, "links": 0, "chmods": 0}
    for index in range(4, files, 45):
        path = base / file_path(index, dirs)
        if path.is_file():
            oracle.rewrite_bytes(path, content(seed + 1, index, variant=phase))
            counts["modified"] += 1
    added_total = max(24, files // 35)
    for offset in range(added_total):
        index = files + phase * 10_000 + offset
        path = base / file_path(index, dirs)
        oracle.write_bytes(path, content(seed + 2, index, variant=phase))
        counts["added"] += 1
    for index in range(17, files, 90):
        path = base / file_path(index, dirs)
        if path.exists() and not path.is_symlink():
            path.unlink()
            counts["deleted"] += 1
    for index in range(61, files, 130):
        source = base / file_path(index, dirs)
        if source.is_file() and not source.is_symlink():
            destination = source.with_name(source.name + f".moved{phase}")
            os.replace(source, destination)
            counts["renamed"] += 1
    for group in range(0, dirs, 9):
        (base / f"added-dir-{phase}-{group}" / "inner").mkdir(parents=True, exist_ok=True)
        counts["added"] += 1
    for group in (1, 3):
        empty = base / f"empty-dir-{group}"
        if empty.is_dir():
            os.rmdir(empty)
    if with_links:
        victim = base / file_path(91, dirs)
        if victim.exists() and not victim.is_symlink():
            victim.unlink()
            counts["links"] += int(oracle.try_symlink(f"phase-{phase}-link", victim))
        new_link = base / f"new-link-{phase}"
        if not new_link.exists():
            counts["links"] += int(oracle.try_symlink("g01/h0", new_link))
    if os.name == "posix":
        for index in (0, 45):
            path = base / file_path(index, dirs)
            if path.is_file():
                os.chmod(path, 0o640 if index == 0 else 0o600)
                counts["chmods"] += 1
    return counts


# ---------------------------------------------------------------------------
# randomised trees for correctness cases
# ---------------------------------------------------------------------------

RANDOM_DIRS = (
    "alpha",
    "alpha/inner",
    "beta",
    "beta/deep/leaf",
    "gamma-1",
    "数据 目录",
    "spaced dir",
)
RANDOM_EMPTY_DIRS = ("empty-dir", "empty-dir/nested", "alpha/empty-inside")


def _random_name(rng: random.Random, index: int) -> str:
    suffix = rng.choice(["", " with space", "-π", ".dat", "(copy)"])
    return f"f{index:03d}{suffix}.bin"


def build_random_tree(
    root: str | os.PathLike[str], seed: int, files: int = 90, with_links: bool = True
) -> dict[str, int]:
    """Create a small randomised tree with nested dirs, files and empty dirs."""
    base = Path(root)
    base.mkdir(parents=True, exist_ok=True)
    rng = random.Random(seed)
    for directory in RANDOM_DIRS:
        (base / directory).mkdir(parents=True, exist_ok=True)
    for directory in RANDOM_EMPTY_DIRS:
        (base / directory).mkdir(parents=True, exist_ok=True)
    choices = [d for d in RANDOM_DIRS if "deep" not in d]
    links = 0
    for index in range(files):
        directory = rng.choice(choices)
        name = _random_name(rng, index)
        path = base / directory / name
        if rng.random() < 0.18:
            data = content(seed, index % 9, variant=5)
        elif rng.random() < 0.2:
            data = b""
        else:
            data = content(seed, index + 7)
        oracle.write_bytes(path, data)
    if with_links:
        links += int(oracle.try_symlink("alpha", base / "link-dir"))
        links += int(oracle.try_symlink("does-not-exist", base / "link-broken"))
        links += int(oracle.try_symlink("beta", base / "link-loop-a"))
        links += int(oracle.try_symlink("link-loop-a", base / "link-loop-b"))
    return {"files": files, "symlinks": links}


def _leaf_files(base: Path) -> list[Path]:
    found: list[Path] = []
    for current, dirnames, filenames in os.walk(base):
        dirnames.sort()
        for name in sorted(filenames):
            path = Path(current) / name
            found.append(path)
    return found


def mutate_random_tree(
    root: str | os.PathLike[str],
    seed: int,
    round_no: int = 1,
    with_links: bool = True,
) -> dict[str, int]:
    """Apply one deterministic random mutation round to a random tree."""
    base = Path(root)
    rng = random.Random(seed * 7919 + round_no * 104_729)
    counts = {
        "modified": 0,
        "same_size": 0,
        "added": 0,
        "deleted": 0,
        "renamed": 0,
        "links": 0,
        "chmods": 0,
    }
    leaves = _leaf_files(base)
    regular = []
    for path in leaves:
        try:
            info = os.lstat(path)
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            regular.append(path)
    rng.shuffle(regular)
    for path in regular[: max(1, len(regular) // 8)]:
        if rng.random() < 0.5:
            old = path.read_bytes()
            data = bytes(byte ^ 0xA5 for byte in old)
            oracle.rewrite_bytes(path, data)
            counts["same_size"] += 1
        else:
            oracle.rewrite_bytes(path, content(seed, rng.randrange(10_000), variant=round_no + 3))
        counts["modified"] += 1
    for offset in range(6):
        directory = rng.choice(RANDOM_DIRS)
        path = base / directory / f"new-{round_no}-{offset}.bin"
        oracle.write_bytes(path, content(seed + 11, offset, variant=round_no))
        counts["added"] += 1
    for path in regular[-(3 + round_no) :]:
        if path.exists():
            path.unlink()
            counts["deleted"] += 1
    for path in regular[3 : 5 + round_no]:
        if path.is_file() and not path.is_symlink():
            destination = path.with_name(path.name + f".renamed{round_no}")
            os.replace(path, destination)
            counts["renamed"] += 1
    if with_links and regular:
        victim = regular[-1]
        if victim.exists() and not victim.is_symlink():
            victim.unlink()
            counts["links"] += int(oracle.try_symlink(f"rnd-{round_no}", victim))
    if with_links:
        link = base / f"round-link-{round_no}"
        if not link.exists():
            counts["links"] += int(oracle.try_symlink("alpha", link))
    (base / f"round-dir-{round_no}").mkdir(exist_ok=True)
    if os.name == "posix" and regular:
        target = regular[0]
        if target.exists():
            os.chmod(target, 0o600 if round_no % 2 else 0o644)
            counts["chmods"] += 1
    return counts
