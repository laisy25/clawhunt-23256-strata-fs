"""Deterministic, fully synthetic workload for the STRATA benchmark.

The generator is protected: the hidden acceptance workload uses the same shape
with different seeds and larger sizes, plus extra mutations.  No real data is
ever used; every byte is produced from a fixed seed.
"""

from __future__ import annotations

import os
import random
import shutil
from pathlib import Path

SHARED_POOL = 8


def _shared_blob(seed: int, pool: int) -> bytes:
    """One of a small pool of repeated contents (exercises deduplication)."""
    base = f"strata-shared:{seed}:{pool}:".encode("ascii")
    return base * (10 + pool)


def file_content(seed: int, index: int) -> bytes:
    """Deterministic content for a generated file index."""
    rng = random.Random((seed << 20) ^ (index * 2_654_435_761))
    if index % 19 == 0:
        return b""
    if index % 6 == 0:
        return _shared_blob(seed, index % SHARED_POOL)
    size = 240 + rng.randrange(0, 2600)
    return rng.randbytes(size)


def file_path(index: int, dirs: int) -> str:
    """Deterministic relative path for a generated file index."""
    group = index % max(1, dirs)
    sub = (index // max(1, dirs)) % 2
    return f"g{group:02d}/h{sub}/f{index:04d}.bin"


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


def rewrite(path: Path, data: bytes) -> None:
    """Rewrite a file and make sure its mtime_ns advances (normal write)."""
    before = path.stat().st_mtime_ns if path.exists() else 0
    _write(path, data)
    after = path.stat().st_mtime_ns
    target = max(after, before + 2_000_000)
    if target != after:
        os.utime(path, ns=(target, target))


def try_symlink(target: str, link: Path) -> bool:
    """Create a symlink when the platform allows it; report whether it worked."""
    try:
        link.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(target, link)
        return True
    except OSError:
        return False


def remove_tree(root: Path) -> None:
    """Remove a generated tree, clearing read-only bits on Windows first."""
    if not root.exists():
        return
    if os.name != "posix":
        for current, _dirs, files in os.walk(root):
            for name in files:
                try:
                    os.chmod(os.path.join(current, name), 0o666)
                except OSError:
                    pass
    shutil.rmtree(root, ignore_errors=True)


def build_tree(
    root: str | os.PathLike[str],
    seed: int = 23256,
    files: int = 2000,
    dirs: int = 24,
    with_links: bool = True,
) -> dict[str, int]:
    """Create a deterministic source tree below ``root`` and return its counts."""
    base = Path(root)
    base.mkdir(parents=True, exist_ok=True)
    links = 0
    for index in range(files):
        path = base / file_path(index, dirs)
        _write(path, file_content(seed, index))
    for group in range(dirs):
        (base / f"g{group:02d}" / "h0").mkdir(parents=True, exist_ok=True)
        (base / f"g{group:02d}" / "h1").mkdir(parents=True, exist_ok=True)
    for index in range(3):
        (base / f"empty-dir-{index}").mkdir(parents=True, exist_ok=True)
    if with_links:
        links += int(try_symlink("g00/h0", base / "link-to-dir"))
        links += int(try_symlink("g00/h0", base / "broken-link"))
    return {"files": files, "dirs": dirs * 2 + 3, "symlinks": links}


def mutate_tree(
    root: str | os.PathLike[str],
    seed: int = 23257,
    files: int = 2000,
    dirs: int = 24,
    with_links: bool = True,
) -> dict[str, int]:
    """Apply one deterministic round of normal edits to a generated tree.

    Edits: rewrite ~2% of files (new content), add files, delete files, rename
    files, add/remove empty directories, flip one file to a symlink and (on
    POSIX) change permission bits on a few files.
    """
    base = Path(root)
    modified = added = deleted = renamed = links = chmods = 0
    for index in range(0, files, 50):
        rewrite(base / file_path(index, dirs), file_content(seed, index))
        modified += 1
    new_count = max(20, files // 40)
    for offset in range(new_count):
        index = files + offset
        _write(base / file_path(index, dirs), file_content(seed + 1, index))
        added += 1
    for index in range(25, files, 80):
        target = base / file_path(index, dirs)
        if target.exists():
            target.unlink()
            deleted += 1
    for index in range(40, files, 160):
        source = base / file_path(index, dirs)
        if source.exists():
            destination = source.with_name(source.name + ".renamed")
            os.replace(source, destination)
            renamed += 1
    for group in range(0, dirs, 8):
        (base / f"added-dir-{group}" / "nested").mkdir(parents=True, exist_ok=True)
        added += 1
    for group in (1, 9):
        empty = base / f"empty-dir-{group}"
        if empty.is_dir():
            shutil.rmtree(empty, ignore_errors=True)
    if with_links:
        victim = base / file_path(77, dirs)
        if victim.exists():
            victim.unlink()
            links += int(try_symlink("now-a-link", victim))
    if os.name == "posix":
        for index in (0, 50, 100):
            path = base / file_path(index, dirs)
            if path.exists():
                os.chmod(path, 0o640 if index else 0o600)
                chmods += 1
    return {
        "modified": modified,
        "added": added,
        "deleted": deleted,
        "renamed": renamed,
        "symlinks": links,
        "chmods": chmods,
    }
