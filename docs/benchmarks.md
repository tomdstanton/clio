# Performance & Architecture Benchmarks

`clio` is engineered around a strict **Stateless Specification / Stateful Execution** split
built natively on Python 3.14's `annotationlib` (PEP 649 / PEP 749) and a custom zero-`argparse`
token scanner (`ScanPlan`). Expensive introspection (`annotationlib`, `inspect.signature`,
PEP 695 `TypeAliasType` unwrapping, docstring parsing, `Annotated[T, Arg(...)]` extraction,
and recursive `@dataclass` field binding) happens **lazily on the matched command path only** and is
cached in immutable `@dataclass(frozen=True, slots=True)` specifications.

!!! info "Benchmark Environment"
    - **Runtime**: `Python 3.14.3 (CPython)`
    - **Platform**: `Darwin 25.5.0 (arm64)`
    - **Suite**: `benchmarks/bench_clio.py` (`pytest-benchmark` regression gate via `just bench`)

## Lifecycle Architecture

```mermaid
flowchart LR
    A["Lazy Route Indexing\n(Cli.add_command)"] --> B["O(depth) Subcommand Match\n(Zero Sibling __annotate__)"]
    B --> C["Single-Pass Spec Compile\n(annotationlib + ScanPlan + CallPlan)"]
    C --> D["O(1) Token Scan & Dispatch\n(ScanPlan.parse + CallPlan.invoke)"]
```

## Micro-Benchmark Results

| Benchmark | Category | Median (µs) | Mean (µs) | P95 (µs) | Min (µs) | Throughput (ops/s) | Budget (µs) |
| :--- | :--- | ---: | ---: | ---: | ---: | ---: | ---: |
| **Command Subclass Definition**<br><small>Define a `Command` subclass (`__init_subclass__` with PEP 649 lazy `__annotate__`).</small> | `Compile` | `4.63` | `5.09` | `6.35` | `4.16` | `196,512` | `<= 100` |
| **Cold CommandSpec Compilation**<br><small>Single-pass cold introspection (`annotationlib` + `ScanPlan.compile` + `CallPlan.compile`).</small> | `Compile` | `109.79` | `114.72` | `138.41` | `106.16` | `8,717` | `<= 750` |
| **Warm Command Instantiation**<br><small>Instantiate a `Command` subclass when `CommandSpec` is already cached on the class.</small> | `Runtime` | `1.14` | `1.25` | `1.59` | `1.10` | `802,342` | `<= 25` |
| **DataclassCommand Spec Compilation**<br><small>Wrap a `@dataclass(frozen=True, slots=True)` via `Command.from_dataclass()` with cached `DocstringSpec`.</small> | `Compile` | `45.35` | `49.47` | `52.25` | `44.31` | `20,214` | `<= 400` |
| **Lazy CLI Route Indexing**<br><small>Construct `Cli` and lazily index `Command`, `CommandGroup`, and `@dataclass` routes without evaluating `__annotate__`.</small> | `Build` | `4.92` | `5.00` | `5.36` | `4.86` | `200,059` | `<= 100` |
| **ScanPlan Parse & CallPlan Dispatch**<br><small>End-to-end `cli.run([...])` native `ScanPlan.parse()` and fast-path `CallPlan.invoke()` dispatch.</small> | `Runtime` | `12.87` | `13.03` | `13.79` | `12.67` | `76,733` | `<= 150` |
| **Frozen @dataclass CLI Hydration**<br><small>End-to-end `cli.run([...])` hydrating a `@dataclass(frozen=True, slots=True)` payload.</small> | `Runtime` | `12.02` | `12.11` | `12.71` | `11.79` | `82,602` | `<= 150` |
| **Recursive @dataclass Unpacking**<br><small>End-to-end `cli.run([...])` hydrating nested `@dataclass`es with auto-prefixing and optional `| None` lazy hydration.</small> | `Runtime` | `16.05` | `17.65` | `27.06` | `15.46` | `56,650` | `<= 250` |
| **Binary UTF-8 StreamIO JSON Emit**<br><small>Single-pass C `JSONEncoder` serialization of `AgentResult` (`@dataclass` + UTF-8 + captured TSV) to `io.BytesIO`.</small> | `Agent I/O` | `9.67` | `10.27` | `11.50` | `9.37` | `97,396` | `<= 250` |
| **Style Composition & ANSI Helpers**<br><small>Compose frozen `Style` objects, format text, and compute `Colors.visible_len()`.</small> | `Runtime` | `0.15` | `0.15` | `0.16` | `0.15` | `6,470,004` | `<= 25` |
| **Zero-Dependency Markdown Generation**<br><small>Render complete CLI reference documentation via `cli.to_markdown()`.</small> | `Docs` | `38.10` | `38.66` | `40.82` | `37.74` | `25,869` | `<= 600` |
| **Boxed Multi-Column ANSI Help**<br><small>Render Unicode boxed multi-column `--help` panels via `HelpFormatter` and `Colors.box()`.</small> | `Docs` | `26.43` | `27.20` | `28.89` | `26.16` | `36,761` | `<= 500` |

### Median Latency Breakdown (µs)

```mermaid
xychart-beta
    title "clio Lifecycle Median Latency (microseconds, lower is better)"
    x-axis ["cmd_subclass_def", "spec_compile_cold", "cmd_init_warm", "dataclass_binding_compile", "cli_build_tree", "cli_run_dispatch", "cli_run_dataclass", "recursive_dataclass_unpack", "stream_io_json_encode", "color_style_render", "cli_to_markdown", "cli_format_help_boxed"]
    y-axis "Latency (us)" 0 --> 126
    bar [4.63, 109.79, 1.14, 45.35, 4.92, 12.87, 12.02, 16.05, 9.67, 0.15, 38.10, 26.43]
```

## Frozen Slotted Specification Footprint

Every specification and configuration object in `clio` uses `@dataclass(frozen=True, slots=True)`
to eliminate per-instance `__dict__` allocation and prevent accidental state mutation across runs.

| Dataclass | Module | Shallow Size (Bytes) | Frozen | Slotted | Architectural Role |
| :--- | :--- | ---: | :---: | :---: | :--- |
| [`AgentMessage`][clio.agent.AgentMessage] | `clio.agent` | `48` | `Yes` | `Yes` | Immutable captured diagnostic or stdout/stderr message |
| [`AgentErrorSpec`][clio.agent.AgentErrorSpec] | `clio.agent` | `64` | `Yes` | `Yes` | Structured error payload for `--json` and agent execution modes |
| [`AgentResult`][clio.agent.AgentResult] | `clio.agent` | `88` | `Yes` | `Yes` | Binary-first structured `--json` and `--dry-run` execution envelope |
| [`Arg`][clio.arg.Arg] | `clio.arg` | `112` | `Yes` | `Yes` | Declarative Annotated[T, Arg(...)] CLI flag, parser, and env metadata |
| [`ParameterSpec`][clio.arg.ParameterSpec] | `clio.arg` | `88` | `Yes` | `Yes` | Introspected parameter type, default, Arg metadata, and coercion |
| [`DataclassTree`][clio.docstr.DataclassTree] | `clio.docstr` | `96` | `Yes` | `Yes` | Disambiguated recursive `@dataclass` blueprint with prefix/optional metadata |
| [`CompiledSpecs`][clio.docstr.CompiledSpecs] | `clio.docstr` | `104` | `Yes` | `Yes` | Unified compiled parameter specs and unpacked `@dataclass` trees |
| [`DocstringSpec`][clio.docstr.DocstringSpec] | `clio.docstr` | `64` | `Yes` | `Yes` | Parsed docstring summary, body, and parameter map |
| [`OptionBinding`][clio.parser.OptionBinding] | `clio.parser` | `48` | `Yes` | `Yes` | Flag-to-ParameterSpec binding entry in ScanPlan |
| [`ScanPlan`][clio.parser.ScanPlan] | `clio.parser` | `72` | `Yes` | `Yes` | Pre-compiled O(1) strict CLI token scanner |
| [`ScanResult`][clio.parser.ScanResult] | `clio.parser` | `80` | `Yes` | `Yes` | Immutable scanned parameter dictionary and mode flags |
| [`HelpFormatter`][clio.help.HelpFormatter] | `clio.help` | `96` | `Yes` | `Yes` | Zero-dependency ANSI usage and multi-section help renderer |
| [`DataclassBinding`][clio.plan.DataclassBinding] | `clio.plan` | `96` | `Yes` | `Yes` | Pre-computed recursive @dataclass field binding for CLI hydration |
| [`CallPlan`][clio.plan.CallPlan] | `clio.plan` | `120` | `Yes` | `Yes` | Pre-compiled sync/async dispatch plan replacing inspect.signature() |
| [`CommandSpec`][clio.plan.CommandSpec] | `clio.plan` | `88` | `Yes` | `Yes` | Cached command specification (name, help, ScanPlan, CallPlan) |
| [`PackageMeta`][clio.cli.PackageMeta] | `clio.cli` | `104` | `Yes` | `Yes` | Extracted PEP 621 package metadata from importlib.metadata |
| [`CliConfig`][clio.cli.CliConfig] | `clio.cli` | `96` | `Yes` | `Yes` | Immutable root CLI configuration and behavior flags |
| [`SpinnerConfig`][clio.spinner.SpinnerConfig] | `clio.spinner` | `72` | `Yes` | `Yes` | Visual glyph frames, timing interval, and Style for Spinner |
| [`TargetSpec`][clio.runner.TargetSpec] | `clio.runner` | `56` | `Yes` | `Yes` | Parsed zero-edit file/module target specifier |
| [`BoxStyle`][clio.color.BoxStyle] | `clio.color` | `80` | `Yes` | `Yes` | Border glyph specification for boxed help and terminal panels |
| [`Style`][clio.color.Style] | `clio.color` | `120` | `Yes` | `Yes` | Composable ANSI SGR style sequence with pre-compiled prefix |

## Why `clio` Stays Fast vs. `clypi`, `cyclopts` & `typer`

| Dimension | `clio` (Python 3.14+) | `clypi` | `cyclopts` | `typer` |
| :--- | :--- | :--- | :--- | :--- |
| **Runtime Dependencies** | **0** (`stdlib` + `annotationlib` only) | `typing-extensions` | `attrs`, `rich`, `docstring-parser` | `click`, `rich`, `shellingham`, `typing-extensions` |
| **Annotation Engine** | **Native PEP 649 `__annotate__` + `Format.FORWARDREF` + PEP 695 `type`** (lazy on matched route only) | Pydantic-style class field evaluation across tree | `typing.get_type_hints` + `Annotated` inspection | `typing.get_type_hints` + Click `OptionInfo` |
| **Async & Spinners** | **Pay-only-when-used `async` + thread-backed `@Spinner`** (`CLIO_AGENT=1` / `--json` aware) | Always-async `asyncio.run()` + `asyncio` spinner | Sync-first (`rich` spinners external) | Sync-only unless manually wrapped |
| **Dispatch Overhead** | **Native `ScanPlan` + `CallPlan`** — zero `argparse` / `Namespace` / runtime `inspect` | Class hydration + coroutine loop startup | Runtime token coercion & binding | Click context stack + callback wrapper frames |
| **Help & Error Rendering** | Direct ANSI SGR (`HelpFormatter`), lazy `difflib` on error only | Custom ANSI formatter | `rich` console layout & table rendering | `rich` traceback & box rendering |
| **Docs & Agent Native** | Binary UTF-8 `StreamIO`, zero-edit `clio script.py[:Cls.method]`, `to_markdown()`, `to_json_schema()`, `SKILL.md`, `--json` / `--dry-run` | Docs only | Sphinx / MkDocs plugin | `typer-cli` external package |

## Running & Updating Benchmarks

Run the `pytest-benchmark` regression gate on demand (or as part of `just ci`), refresh your local baseline, or regenerate `docs/benchmarks.md`:

```bash
# Run pytest-benchmark regression gate (auto-saves baseline on first run; fails on >15% median regression)
just bench

# Refresh local baseline after intentional performance changes
just bench --save

# Regenerate docs/benchmarks.md from fresh pytest-benchmark measurements
just bench --update
```
