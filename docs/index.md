---
title: Home
description: "Lightweight, zero-dependency, agent-native CLI framework for Python 3.14+."
author: Tom Stanton
icon: lucide/terminal
---

# clio

**Lightweight, zero-dependency, agent-native CLI framework for Python 3.14+.**

`clio` replaces `argparse` with a native **Stateless Specification / Stateful Execution** engine powered by `@dataclass(frozen=True, slots=True)` specifications (`ScanPlan`, `CallPlan`, `CommandSpec`, `HelpFormatter`) and Python 3.14's `annotationlib`.

---

## Key Features

- **Zero Runtime Dependencies**: Pure Python 3.14+ stdlib (`annotationlib`, `dataclasses`, `inspect`, `importlib.metadata`, `threading`) in a strict `100%` class-encapsulated acyclic module DAG with a `0`-byte `__init__.py`.
- **End-to-End PEP 649 & PEP 695 Introspection**: Preserves deferred `__annotate__` closures across command registration and `--help` (evaluating annotations *only* on the matched subcommand route), resolves nested `ForwardRef`s via `Format.FORWARDREF`, and supports reusable PEP 695 `type` aliases (`typing.TypeAliasType`).
- **Custom Scalar Parsers & Recursive `@dataclass` Unpacking**: Supply `Arg(parser=...)` on `Annotated[T, Arg(...)]` to parse custom types directly from CLI strings without auto-flattening, while `DocstringParser` recursively unpacks nested `@dataclass`es with minimal per-field collision auto-prefixing (`--src-host`, `--dst-host`), explicit `Arg(prefix=...)` + `UPPER_SNAKE_CASE` env prefixing, `Arg(group=...)` inheritance, `default_instance` preservation, and lazy `Dataclass | None = None` hydration.
- **Native `ScanPlan` Token Scanner & Boxed `HelpFormatter`**: Strict O(1) `--flag` / `-f` / `--flag=val` scanning, `--no-<flag>` and `--<flag>=true|false` boolean overrides, negative numeric literals (`-42`, `-1.5`), `--` end-of-options sentinel, variadic collections, fixed `tuple[T1, T2]` arity, boxed multi-column `--help` & `Arg(group="...")` panels (`Colors.box()` / `BoxStyle`, auto-unboxed under `CLIO_AGENT=1`), and red `╭─ Error ───╮` panels with fuzzy `difflib` suggestions.
- **Class-Native & Functional Dispatch**: Supports `Command` / `CommandGroup` subclasses (including `@dataclass` `Command` subclasses with parameterized `__call__`), `@dataclass`es with parameterized `__call__(self, ...)`, static namespace classes (`CommandGroup.from_namespace`), unbound instance methods (`:Cls.method` via `BoundMethodCommand` / `Command.from_method`), plain sync/`async def` functions, and embedded `App.CLI` discovery.
- **Pay-Only-When-Used `async` Execution & `@Spinner`**: Synchronous commands execute with zero event-loop overhead; `async def` commands run lazily via `Cli.run()` or natively on an active loop via `await Cli.run_async()`. Thread-backed [`Spinner`][clio.spinner.Spinner] works as `with`, `async with`, or directly as a `@Spinner("...")` sync/async decorator with `CLIO_AGENT=1` and `--json` awareness.
- **Zero-Edit Target Runner (`python -m clio` / `clio`)**: Wrap any Python function, `@dataclass`, static namespace class, `:Cls.method`, or whole module (`uv run clio path/to/script.py[:Cls.method] --dry-run --json`) without editing source files.
- **Agent-Native Schema, Markdown & Skill Support**: Export JSON Schemas ([`to_json_schema()`][clio.cli.Cli.to_json_schema]), GitHub-Flavored Markdown docs ([`to_markdown()`][clio.cli.Cli.to_markdown]), Agent [`SKILL.md`][clio.cli.Cli.to_skill_md] files, and binary-first UTF-8 `--json` / `--dry-run` envelopes ([`AgentResult`][clio.agent.AgentResult] and [`StreamIO`][clio.agent.StreamIO] with compact UTF-8 JSON bytes, binary-backed output capture, and protocol-based `.to_dict()`, `numbers.Integral`/`Real`, `bytes`/`memoryview`, and `.tolist()` serialization).

---

## Quick Start

### 1. Subclassing `Command` with PEP 695 `type` Aliases & `Spinner`

```python
import asyncio
from typing import Annotated

from clio.arg import Arg
from clio.cli import Cli
from clio.command import Command

type WorkerCount = Annotated[int, Arg(short="-w", metavar="N", env="WORKERS")]


class FetchCommand(Command):
    """Fetch artifacts concurrently from remote endpoints."""

    name = "fetch"

    async def __call__(
        self,
        urls: list[str],
        *,
        workers: WorkerCount = 4,
    ) -> list[str]:
        """Run concurrent fetch tasks.

        Args:
            urls: Target URLs to fetch.
            workers: Maximum parallel worker count.
        """
        assert self.cli is not None
        async with self.cli.spinner(f"Fetching {len(urls)} URLs ({workers} workers)") as sp:
            await asyncio.sleep(0.05)
            sp.succeed(f"Fetched {len(urls)} artifacts")
        return urls


cli = Cli(prog="artifactctl", version="0.1.0", commands=[FetchCommand], enable_agent_flags=True)
```

### 2. Zero-Ceremony `@dataclass(frozen=True, slots=True)` & `@Spinner` Decorator

```python
from dataclasses import dataclass

from clio.cli import Cli
from clio.spinner import Spinner


@dataclass(frozen=True, slots=True)
class ServeConfig:
    """Launch the HTTP server.

    Attributes:
        host: Bind address for incoming connections.
        port: TCP port to listen on.
        reload: Enable live file-watcher reload.
    """

    host: str
    port: int = 8080
    reload: bool = False

    @Spinner("Starting server")
    def __call__(self, workers: int = 1) -> dict[str, object]:
        return {"host": self.host, "port": self.port, "reload": self.reload, "workers": workers}


cli = Cli(prog="serve", command=ServeConfig, enable_agent_flags=True)
```

### 3. Zero-Edit Target Runner (`python -m clio` / `clio`)

Wrap any existing Python function, `@dataclass`, static namespace class, `:Cls.method`, or whole module without importing `clio` or modifying the target script:

```bash
# Validate arguments and emit a structured JSON envelope without side effects
uv run clio path/to/script.py:my_fn --dry-run --json --workers 8

# Hydrate a dataclass and invoke a specific instance method directly
uv run clio my_pkg.models:PipelineConfig.run --lr 0.01 --tag exp1 --json

# Auto-discover every public command, static namespace, and function in a module
uv run clio path/to/script.py --help
```

---

## Explore More

- [**Architecture**](architecture.md) — Class-encapsulated Python 3.14 DAG, zero-byte `__init__.py`, and structural invariants.
- [**Performance Benchmarks**](benchmarks.md) — Micro-benchmark latency tables, charts, and frozen slotted dataclass memory footprints.
- [**Python API**](reference/clio/index.md) — Complete `mkdocstrings[python]` API reference for all `clio` submodules.
- [**Roadmap**](roadmap.md) — Planned capabilities guided by user demand.
