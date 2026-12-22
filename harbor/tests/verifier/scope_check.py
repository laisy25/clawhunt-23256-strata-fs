"""Modification-scope, protected-file and forbidden-API checks for STRATA.

The solver may modify ``strata/**`` (Python modules only) and add
``tests/test_optimized.py``.  Every other file of the starter workspace is
protected by SHA-256.  Modules under ``strata/`` may only import an allow-list
of pure standard-library modules; process, network, reflection and working
directory escape hatches are rejected.
"""

from __future__ import annotations

import ast
import hashlib
from pathlib import Path
from typing import Any

ALLOWED_IMPORTS = {
    "__future__",
    "abc",
    "array",
    "bisect",
    "collections",
    "concurrent",
    "contextlib",
    "copy",
    "dataclasses",
    "datetime",
    "errno",
    "functools",
    "hashlib",
    "heapq",
    "io",
    "itertools",
    "json",
    "math",
    "numbers",
    "operator",
    "os",
    "pathlib",
    "re",
    "shutil",
    "sqlite3",
    "stat",
    "string",
    "strata",
    "tempfile",
    "threading",
    "time",
    "types",
    "typing",
    "uuid",
    "warnings",
    "weakref",
}
FORBIDDEN_CALLS = {"eval", "exec", "compile", "__import__", "input", "breakpoint"}
FORBIDDEN_ATTRIBUTE_CALLS = {
    ("os", "system"),
    ("os", "popen"),
    ("os", "fork"),
    ("os", "chdir"),
    ("os", "kill"),
}
FORBIDDEN_ATTRIBUTE_PREFIXES = (("os", "exec"), ("os", "spawn"), ("os", "fork"), ("os", "kill"))
IGNORE_DIRS = {
    ".git",
    "__pycache__",
    ".pytest_cache",
    ".ruff_cache",
    ".mypy_cache",
    ".venv",
    "venv",
    ".hg",
    ".svn",
    ".idea",
    ".vscode",
    "build",
    "dist",
    ".eggs",
}
IGNORE_FILE_NAMES = {".coverage", ".DS_Store"}
IGNORE_SUFFIXES = (".pyc", ".pyo", ".egg-info")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 16), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _ignored(rel_parts: tuple[str, ...]) -> bool:
    for part in rel_parts:
        if part in IGNORE_DIRS or part.endswith(".egg-info"):
            return True
    return False


def _import_root(node: ast.AST) -> str | None:
    if isinstance(node, ast.Import):
        return node.names[0].name.split(".")[0]
    if isinstance(node, ast.ImportFrom):
        if node.level and node.level > 0:
            return None
        module = node.module or ""
        return module.split(".")[0]
    return None


def _attribute_parts(node: ast.AST) -> tuple[str, str] | None:
    if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name):
        return node.value.id, node.attr
    return None


def _scan_module(path: Path, rel: str) -> dict[str, list[str]]:
    found: dict[str, list[str]] = {
        "imports": [],
        "calls": [],
        "syntax": [],
        "wildcard": [],
    }
    try:
        tree = ast.parse(path.read_text(encoding="utf-8"))
    except SyntaxError as exc:
        found["syntax"].append(f"{rel}: {exc}")
        return found
    for node in ast.walk(tree):
        if isinstance(node, (ast.Import, ast.ImportFrom)):
            root = _import_root(node)
            if root is not None and root not in ALLOWED_IMPORTS:
                found["imports"].append(f"{rel}:{node.lineno}: import {root}")
            if isinstance(node, ast.ImportFrom) and any(alias.name == "*" for alias in node.names):
                found["wildcard"].append(f"{rel}:{node.lineno}: wildcard import")
        elif isinstance(node, ast.Call):
            func = node.func
            if isinstance(func, ast.Name) and func.id in FORBIDDEN_CALLS:
                found["calls"].append(f"{rel}:{node.lineno}: {func.id}()")
            parts = _attribute_parts(func)
            if parts is not None:
                owner, attr = parts
                if (owner, attr) in FORBIDDEN_ATTRIBUTE_CALLS:
                    found["calls"].append(f"{rel}:{node.lineno}: {owner}.{attr}()")
                if any(
                    owner == o and attr.startswith(prefix)
                    for o, prefix in FORBIDDEN_ATTRIBUTE_PREFIXES
                ):
                    found["calls"].append(f"{rel}:{node.lineno}: {owner}.{attr}()")
    return found


def check_scope(submission: Path, manifest: dict[str, Any]) -> dict[str, Any]:
    """Return the scope verdict for ``submission`` against ``manifest``."""
    protected: dict[str, str] = manifest["protected"]
    missing: list[str] = []
    changed: list[str] = []
    extra: list[str] = []

    for path in sorted(submission.rglob("*")):
        if not path.is_file():
            continue
        rel_path = path.relative_to(submission)
        if _ignored(rel_path.parts):
            continue
        rel = rel_path.as_posix()
        if path.name in IGNORE_FILE_NAMES or path.name.endswith(IGNORE_SUFFIXES):
            continue
        if rel.startswith("strata/"):
            if not rel.endswith(".py"):
                extra.append(f"{rel} (only .py modules are allowed under strata/)")
            continue
        if rel == "tests/test_optimized.py":
            continue
        if rel in protected:
            continue
        extra.append(rel)

    for rel, expected in protected.items():
        target = submission / rel
        if not target.is_file():
            missing.append(rel)
        elif sha256_file(target) != expected:
            changed.append(rel)

    violations: list[str] = []
    syntax_errors: list[str] = []
    wildcard_imports: list[str] = []
    forbidden_imports: list[str] = []
    forbidden_calls: list[str] = []
    strata_dir = submission / "strata"
    if not strata_dir.is_dir():
        missing.append("strata/")
    else:
        for path in sorted(strata_dir.rglob("*.py")):
            rel = path.relative_to(submission).as_posix()
            scan = _scan_module(path, rel)
            syntax_errors.extend(scan["syntax"])
            wildcard_imports.extend(scan["wildcard"])
            forbidden_imports.extend(scan["imports"])
            forbidden_calls.extend(scan["calls"])
    if missing:
        violations.append(f"protected files missing: {', '.join(missing)}")
    if changed:
        violations.append(f"protected files modified: {', '.join(changed)}")
    if extra:
        violations.append(f"files outside the allowed scope: {', '.join(extra)}")
    if syntax_errors:
        violations.append(f"syntax errors: {', '.join(syntax_errors[:4])}")
    if wildcard_imports:
        violations.append(f"wildcard imports: {', '.join(wildcard_imports[:4])}")
    if forbidden_imports:
        violations.append(f"forbidden imports: {', '.join(forbidden_imports[:6])}")
    if forbidden_calls:
        violations.append(f"forbidden calls: {', '.join(forbidden_calls[:6])}")
    ok = not violations
    return {
        "ok": ok,
        "missing": missing,
        "changed": changed,
        "extra": extra,
        "syntax_errors": syntax_errors,
        "wildcard_imports": wildcard_imports,
        "forbidden_imports": forbidden_imports,
        "forbidden_calls": forbidden_calls,
        "violations": violations,
        "allowed": list(manifest.get("allowed", [])),
    }
