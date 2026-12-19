"""Mechanical enforcement of `clio` file-size budgets, zero-byte `__init__.py`, and `ast-grep` AST invariants."""

import ast
import shutil
import subprocess
import sys
from pathlib import Path

PYTHON_MAX_LOC = 1100
TEST_MAX_LOC = 350


def _count_lines(path: Path) -> int:
    with path.open("rb") as fh:
        return sum(1 for _ in fh)


def _count_code_lines(path: Path) -> int:
    source = path.read_text(encoding="utf-8")
    total = len(source.splitlines())
    tree = ast.parse(source, filename=str(path))
    doc_lines: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef, ast.AsyncFunctionDef)):
            for stmt in node.body:
                if (
                    isinstance(stmt, ast.Expr)
                    and isinstance(stmt.value, ast.Constant)
                    and isinstance(stmt.value.value, str)
                ):
                    start = stmt.lineno
                    end = stmt.end_lineno or start
                    if not isinstance(node, ast.Module) and start == node.lineno:
                        start += 1
                    doc_lines.update(range(start, end + 1))
    return total - len(doc_lines)


def check_architecture(root: Path = Path(".")) -> int:
    """Validate code-LOC caps, zero-byte `__init__.py`, and `ast-grep scan` rules."""
    errors: list[str] = []

    for py_file in sorted((root / "src/clio").rglob("*.py")):
        if py_file.name == "_version.py":
            continue
        if py_file.name == "__init__.py":
            size = py_file.stat().st_size
            if size != 0:
                errors.append(f"{py_file}: `__init__.py` must be 0 bytes (found {size} bytes)")
            continue
        loc = _count_code_lines(py_file)
        if loc > PYTHON_MAX_LOC:
            errors.append(
                f"{py_file}: {loc} code LOC (excluding docstrings) exceeds Python module limit ({PYTHON_MAX_LOC} LOC)"
            )

    for test_file in sorted((root / "tests").rglob("*.py")):
        loc = _count_lines(test_file)
        if loc > TEST_MAX_LOC:
            errors.append(f"{test_file}: {loc} LOC exceeds test module limit ({TEST_MAX_LOC} LOC)")

    ast_grep = shutil.which("ast-grep")
    if ast_grep is None:
        errors.append("ast-grep CLI not found on PATH; install `ast-grep` to verify AST invariants")
    else:
        proc = subprocess.run([ast_grep, "scan"], cwd=root, capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            diag = (proc.stdout + proc.stderr).strip()
            errors.append(f"`ast-grep scan` failed:\n{diag}")

    if errors:
        for err in errors:
            print(f"arch-error: {err}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(check_architecture())
