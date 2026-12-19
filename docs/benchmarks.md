---
title: Performance Benchmarks
description: "Interactive latency and memory footprint benchmarks for clio powered by pytest-benchmark and xy."
author: Tom Stanton
icon: lucide/chart-bar
---

# Performance Benchmarks

`clio` keeps startup and argument dispatch fast by separating one-time command compilation from runtime execution. Subcommands are indexed lazily without reading unused type hints, and each matched command compiles once into frozen, slotted specifications (`ScanPlan` and `CallPlan`) with zero third-party runtime dependencies.

All timings come from `pytest-benchmark` (`benchmarks/bench_clio.py`) and every interactive chart and table on this page is generated directly from the committed JSON snapshots in `docs/assets/benchmarks/`.

```python exec="on" session="benchmarks"
import sys
from pathlib import Path

if str(Path.cwd()) not in sys.path:
    sys.path.insert(0, str(Path.cwd()))
from benchmarks.charts import BenchmarkCharts

print(BenchmarkCharts.environment_admonition_md())
```

## Runtime, Compilation & Docs Latency

Benchmarks are split into two latency scales so fast microsecond hot paths are never dwarfed by one-time cold compilation. Hover over any bar to inspect exact values; click legend entries to show or hide Median vs P95 series.

```python exec="on" html="1" session="benchmarks"
print(BenchmarkCharts.hot_path_latency_html(include_bundle=True))
```

```python exec="on" html="1" session="benchmarks"
print(BenchmarkCharts.compile_and_docs_html())
```

```python exec="on" session="benchmarks"
print(BenchmarkCharts.metrics_table_md())
```

## Frozen Slotted Specification Footprint

Every configuration and compiled specification object in `clio` uses `@dataclass(frozen=True, slots=True)`. Eliminating per-instance `__dict__` allocation cuts shallow object memory roughly in half while preventing accidental state mutation across runs.

```python exec="on" html="1" session="benchmarks"
print(BenchmarkCharts.footprint_html())
```

```python exec="on" session="benchmarks"
print(BenchmarkCharts.footprints_table_md())
```

## Why `clio` Stays Fast vs. `clypi`, `cyclopts` & `typer`

| Dimension | `clio` (Python 3.14+) | `clypi` | `cyclopts` | `typer` |
| :--- | :--- | :--- | :--- | :--- |
| **Runtime Dependencies** | **0** (Python 3.14 standard library only) | `typing-extensions` | `attrs`, `rich`, `docstring-parser` | `click`, `rich`, `shellingham`, `typing-extensions` |
| **Annotation Handling** | **Deferred Python 3.14 annotations** (evaluated only on the matched route) | Class field evaluation across the command tree | `typing.get_type_hints` + `Annotated` inspection | `typing.get_type_hints` + Click `OptionInfo` |
| **Async & Spinners** | **Pay-only-when-used `async` + thread-backed `@Spinner`** (`CLIO_AGENT=1` / `--json` aware) | Always-async `asyncio.run()` + `asyncio` spinner | Sync-first (`rich` spinners external) | Sync-only unless manually wrapped |
| **Dispatch Overhead** | **Native `ScanPlan` + `CallPlan`** — no `argparse`, `Namespace`, or per-run signature inspection | Class hydration + event-loop startup | Runtime token coercion & binding | Click context stack + callback wrapper frames |
| **Help & Error Rendering** | Direct ANSI formatting (`HelpFormatter`), lazy typo suggestions on error only | Custom ANSI formatter | `rich` console layout & table rendering | `rich` traceback & box rendering |
| **Docs & Agent Native** | Binary UTF-8 `StreamIO`, zero-edit `clio script.py[:Cls.method]`, `to_markdown()`, `to_json_schema()`, `SKILL.md`, `--json` / `--dry-run` | Docs only | Sphinx / MkDocs plugin | `typer-cli` external package |

## Reproducing Locally

Run the `pytest-benchmark` regression gate on demand (or as part of `just ci`), refresh your local baseline, or regenerate the committed JSON assets in `docs/assets/benchmarks/`:

```bash
# Run pytest-benchmark regression gate (auto-saves baseline on first run; fails on >15% median regression)
just bench

# Refresh local baseline after intentional performance changes
just bench --save

# Refresh committed docs/assets/benchmarks/ JSON files from fresh pytest-benchmark measurements
just bench --update

# Preview the docs site locally with live interactive xy charts
just docs-serve
```
