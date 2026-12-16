---
title: Architecture
description: "100% class-encapsulated Python 3.14 architecture, acyclic module DAG, and structural invariants for clio."
author: Tom Stanton
icon: lucide/layers
---

# Architecture

`pyclio` (`clio`) follows a strict **`100%` class-encapsulated, zero-dependency Python `3.14+` architecture** enforced mechanically via `just arch` (`scripts/check_architecture.py` + `ast-grep scan`):

- **Zero-byte `__init__.py`**: `src/clio/__init__.py` remains `0` bytes; callers import concrete symbols directly from their defining submodule (`from clio.cli import Cli`, `from clio.arg import Arg`, `from clio.command import Command`, `from clio.spinner import Spinner`, `from clio.runner import Runner`).
- **100% Class Encapsulation**: Every function, command, constant, and lookup table in `src/clio/` lives inside a class (`@dataclass(frozen=True, slots=True)`, ABC, or `@final` static namespace class).
- **Strict Top-Level Acyclic DAG**: Zero function-local `import` statements and zero `if TYPE_CHECKING:` blocks.
- **Stateless Specification / Stateful Execution Split**: Expensive introspection (`annotationlib` PEP 649 `__annotate__`, PEP 695 `TypeAliasType`, docstring extraction, `ScanPlan`, and `CallPlan` compilation) happens lazily on the matched subcommand route only and is cached in immutable frozen slotted dataclasses.
- **File Budgets**: Every `src/clio/**/*.py` module stays `<= 1,100` LOC and every `tests/**/*.py` module stays `<= 350` LOC.

## Module Dependency DAG

```mermaid
flowchart TD
    color["clio.color"] --> agent["clio.agent"]
    color --> help["clio.help"]
    color --> markdown["clio.markdown"]
    color --> spinner["clio.spinner"]
    agent --> arg["clio.arg"]
    agent --> spinner
    agent --> cli["clio.cli"]
    arg --> docstr["clio.docstr"]
    arg --> parser["clio.parser"]
    docstr --> plan["clio.plan"]
    parser --> help
    parser --> plan
    help --> command["clio.command"]
    markdown --> command
    plan --> command
    command --> cli
    spinner --> cli
    cli --> runner["clio.runner"]
```
