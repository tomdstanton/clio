# clio

**Lightweight, zero-dependency, agent-native CLI framework for Python 3.14+.**

`clio` (`pyclio`) pairs a native `@dataclass(frozen=True, slots=True)` token scanner (`ScanPlan`) and pre-compiled dispatch engine (`CallPlan`) with Python 3.14's `annotationlib` (PEP 649 / PEP 749), PEP 695 `type` aliases, custom `Arg(parser=...)` coercers, recursive `@dataclass` unpacking (with collision auto-prefixing, `Arg(prefix=...)`, `Arg(group=...)` inheritance, and lazy `Dataclass | None = None` hydration), boxed multi-column `--help` and error panels (`HelpFormatter`, `Arg(group=...)`, `Colors.box()`), pay-only-when-used `async` commands, agent-aware terminal spinners (`@Spinner`), built-in JSON Schema / Markdown / `SKILL.md` generation, and a zero-edit target runner (`clio path/to/script.py[:Cls.method]`) for wrapping arbitrary Python functions, dataclasses, static namespaces, or modules without modifying source files.

## Installation

```bash
uv add pyclio
```

`clio` keeps `src/clio/__init__.py` empty (`0` bytes); import symbols directly from their defining submodule:

```python
from clio.arg import Arg
from clio.cli import Cli, PackageMeta
from clio.command import Command, CommandGroup
from clio.spinner import Spinner
```

## Development

```bash
just lint        # Ruff format/check + ty typecheck
just arch        # 0-byte __init__.py, LOC caps, and ast-grep scan
just docs-check  # Strict Zensical + llms.txt build
just test        # pytest suite (>=85% branch coverage)
just bench       # Standalone micro-benchmarks (pass --update for docs/benchmarks.md)
```
