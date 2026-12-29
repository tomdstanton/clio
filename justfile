# Pure-Python 3.14 task runner (`just`)
export TERMYNAL_PREPROCESSOR_PRIORITY := "30"

# Default: formatting check, lint, typecheck, and architectural invariants
default: lint arch

# Format Python sources, tests, scripts, and benchmarks with Ruff
fmt:
    .venv/bin/ruff format src tests scripts benchmarks
    .venv/bin/ruff check --fix src tests scripts benchmarks

# Check formatting without modifying files
fmt-check:
    .venv/bin/ruff format --check --no-cache src tests scripts benchmarks

# Run Ruff format check, Ruff linter, and ty static typechecker
lint:
    .venv/bin/ruff format --check --no-cache src tests scripts benchmarks
    .venv/bin/ruff check --no-cache src tests scripts benchmarks
    .venv/bin/ty check src tests scripts benchmarks

# Enforce LOC budgets, zero-byte `__init__.py`, and `ast-grep` structural AST rules
arch:
    .venv/bin/python scripts/check_architecture.py

# Strict documentation build check (`zensical build --clean --strict`)
docs-check:
    .venv/bin/zensical build --clean --strict

# Serve documentation locally with live reload
docs-serve:
    .venv/bin/zensical serve

# Run pytest test suite
test *ARGS:
    .venv/bin/pytest {{ARGS}}

# Run pytest-benchmark regression gate (`--save` refreshes baseline, `--update` refreshes `docs/assets/benchmarks/`)
bench *ARGS:
    .venv/bin/python benchmarks/bench_clio.py {{ARGS}}

# Full local CI verification gate
ci: lint arch docs-check test bench

# Prepend a git-cliff release entry to CHANGELOG.md and sync fallback version (no commit or tag)
changelog version:
    #!/usr/bin/env bash
    set -euo pipefail
    ver="{{version}}"
    ver="${ver#v}"
    if [[ ! "$ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$ ]]; then
        echo "ERROR: Invalid semantic version '$ver'." >&2
        exit 1
    fi
    if grep -Eq "^## \[${ver//./\\.}\]" CHANGELOG.md; then
        echo "ERROR: CHANGELOG.md already contains a section for '[$ver]'." >&2
        exit 1
    fi
    python3 - "$ver" <<'PY'
    import re, sys
    from pathlib import Path

    ver = sys.argv[1]
    pyp = Path("pyproject.toml")
    text, n = re.subn(
        r'^(fallback-version\s*=\s*")[^"]+(")',
        rf'\g<1>{ver}\g<2>',
        pyp.read_text(encoding="utf-8"),
        count=1,
        flags=re.MULTILINE,
    )
    if n != 1:
        sys.exit("ERROR: Expected one fallback-version entry in pyproject.toml.")
    pyp.write_text(text, encoding="utf-8")

    cargo = Path("rust/Cargo.toml")
    if cargo.is_file():
        ctext, cn = re.subn(
            r'^(version\s*=\s*")[^"]+(")',
            rf'\g<1>{ver}\g<2>',
            cargo.read_text(encoding="utf-8"),
            count=1,
            flags=re.MULTILINE,
        )
        if cn != 1:
            sys.exit("ERROR: Expected a package version entry in rust/Cargo.toml.")
        cargo.write_text(ctext, encoding="utf-8")
    PY
    if [ -f rust/Cargo.toml ]; then
        cargo metadata --manifest-path rust/Cargo.toml --format-version 1 >/dev/null
    fi
    uvx git-cliff --config cliff.toml --unreleased --tag "v$ver" --prepend CHANGELOG.md
    python3 - "$ver" <<'PY'
    import re, sys
    from pathlib import Path

    ver = sys.argv[1]
    text = Path("CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(
        rf"^## \[{re.escape(ver)}\][^\n]*\n(.*?)(?=^## \[|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if m is None or not m.group(1).strip():
        sys.exit(f"ERROR: git-cliff produced no entries for '## [{ver}]'. Ensure unreleased conventional commits exist.")
    if not text.endswith("\n"):
        Path("CHANGELOG.md").write_text(text + "\n", encoding="utf-8")
    PY

# Validate CHANGELOG.md, commit chore(release): v<version>, and create annotated tag v<version> locally (no push)
release version:
    #!/usr/bin/env bash
    set -euo pipefail
    ver="{{version}}"
    ver="${ver#v}"
    if [[ ! "$ver" =~ ^[0-9]+\.[0-9]+\.[0-9]+([.-][0-9A-Za-z.-]+)?$ ]]; then
        echo "ERROR: Invalid semantic version '$ver'." >&2
        exit 1
    fi
    if git rev-parse -q --verify "refs/tags/v$ver" >/dev/null; then
        echo "ERROR: Git tag 'v$ver' already exists." >&2
        exit 1
    fi
    python3 - <<'PY'
    import subprocess, sys

    allowed = {"CHANGELOG.md", "pyproject.toml", "rust/Cargo.toml", "rust/Cargo.lock"}
    out = subprocess.check_output(["git", "status", "--porcelain", "--untracked-files=no"], text=True)
    dirty = [line[3:].strip() for line in out.splitlines() if line.strip() and line[3:].strip() not in allowed]
    if dirty:
        sys.exit(f"ERROR: Working tree has unrelated modified tracked files: {', '.join(dirty)}")
    PY
    if ! grep -Eq "^## \[${ver//./\\.}\]" CHANGELOG.md; then
        just changelog "$ver"
    else
        python3 - "$ver" <<'PY'
    import re, sys
    from pathlib import Path

    ver = sys.argv[1]
    pyp = Path("pyproject.toml")
    text, n = re.subn(
        r'^(fallback-version\s*=\s*")[^"]+(")',
        rf'\g<1>{ver}\g<2>',
        pyp.read_text(encoding="utf-8"),
        count=1,
        flags=re.MULTILINE,
    )
    if n != 1:
        sys.exit("ERROR: Expected one fallback-version entry in pyproject.toml.")
    pyp.write_text(text, encoding="utf-8")

    cargo = Path("rust/Cargo.toml")
    if cargo.is_file():
        ctext, cn = re.subn(
            r'^(version\s*=\s*")[^"]+(")',
            rf'\g<1>{ver}\g<2>',
            cargo.read_text(encoding="utf-8"),
            count=1,
            flags=re.MULTILINE,
        )
        if cn != 1:
            sys.exit("ERROR: Expected a package version entry in rust/Cargo.toml.")
        cargo.write_text(ctext, encoding="utf-8")
    PY
        if [ -f rust/Cargo.toml ]; then
            cargo metadata --manifest-path rust/Cargo.toml --format-version 1 >/dev/null
        fi
    fi
    python3 - "$ver" <<'PY'
    import re, sys
    from pathlib import Path

    ver = sys.argv[1]
    text = Path("CHANGELOG.md").read_text(encoding="utf-8")
    m = re.search(
        rf"^## \[{re.escape(ver)}\][^\n]*\n(.*?)(?=^## \[|\Z)",
        text,
        flags=re.MULTILINE | re.DOTALL,
    )
    if m is None or not m.group(1).strip():
        sys.exit(f"ERROR: CHANGELOG.md is missing a non-empty '## [{ver}]' section.")
    PY
    files=(CHANGELOG.md pyproject.toml)
    [ -f rust/Cargo.toml ] && files+=(rust/Cargo.toml)
    [ -f rust/Cargo.lock ] && files+=(rust/Cargo.lock)
    git add "${files[@]}"
    if ! git diff --cached --quiet; then
        git commit -m "chore(release): v$ver"
    fi
    git tag -a "v$ver" -m "Release v$ver"
    echo "Created commit and tag v$ver. Review with 'git show v$ver', then publish with 'git push origin main --follow-tags'."
