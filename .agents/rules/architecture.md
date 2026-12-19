---
trigger: always_on
description: Strict clio 100% class-encapsulated, zero-dependency stdlib, and DAG architectural invariants.
---
<!-- --8<-- [start:docs] -->

# `clio` Architectural Invariants

- **100% class-encapsulated modules — zero floating functions or module globals**:
  - Every function, helper, command, lookup table, and constant in `src/clio/` (excluding `hatch-vcs` `_version.py`) MUST live inside a class (`@dataclass(frozen=True, slots=True)` or a `@final` static namespace class).
  - Never emit module-level `def`s, module-level variable assignments/LUTs, or `global`-mutating callback hooks.
  - Own static constants and lookup tables as `ClassVar` attributes directly on their owning class.
- **Zero third-party runtime dependencies**:
  - Keep `src/clio/` strictly Python `3.14+` standard library (`annotationlib`, `dataclasses`, `inspect`, `importlib.metadata`, `threading`, `asyncio`, etc.) with `dependencies = []` in `pyproject.toml`.
- **Module DAG, explicit submodule imports, & file budgets**:
  - Keep `src/clio/__init__.py` `0` bytes (zero `__all__`, shims, or re-exports); import concrete symbols directly from their defining module (`from clio.cli import Cli`, `from clio.arg import Arg`, `from clio.command import Command`, `from clio.spinner import Spinner`).
  - Zero `if TYPE_CHECKING:` blocks and zero function-local imports anywhere in `src/clio/`.
  - Keep every `src/clio/**/*.py <= 1,100` code LOC (excluding docstrings) and every `tests/**/*.py <= 350` LOC (after `ruff format`).
  - Enforce all file budgets and `sgconfig.yml` AST rules via `just arch` (`scripts/check_architecture.py` + `ast-grep scan`) and `just ci`.
