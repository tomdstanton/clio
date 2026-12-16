# Performance & Architecture Benchmarks

`clio` is engineered around a strict **Stateless Specification / Stateful Execution** split
built natively on Python 3.14's `annotationlib` (PEP 649 / PEP 749) and a custom zero-`argparse`
token scanner (`ScanPlan`). Expensive introspection (`annotationlib`, `inspect.signature`,
PEP 695 `TypeAliasType` unwrapping, docstring parsing, `Annotated[T, Arg(...)]` extraction,
and `@dataclass` field binding) happens **lazily on the matched command path only** and is
cached in immutable `@dataclass(frozen=True, slots=True)` specifications.

!!! info "Benchmark Environment"
    - **Runtime**: `Python 3.14.3 (CPython)`
    - **Platform**: `Darwin 25.5.0 (arm64)`
    - **Suite**: `benchmarks/bench_clio.py` (run manually via `just bench`)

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
| **Command Subclass Definition**<br><small>Define a `Command` subclass (`__init_subclass__` with PEP 649 lazy `__annotate__`).</small> | `Compile` | `4.33` | `4.87` | `6.08` | `3.88` | `230,787` | `<= 250` |
| **Cold CommandSpec Compilation**<br><small>Single-pass cold introspection (`annotationlib` + `ScanPlan.compile` + `CallPlan.compile`).</small> | `Compile` | `49.56` | `51.16` | `61.96` | `46.58` | `20,177` | `<= 2000` |
| **Warm Command Instantiation**<br><small>Instantiate a `Command` subclass when `CommandSpec` is already cached on the class.</small> | `Runtime` | `0.58` | `0.65` | `0.83` | `0.50` | `1,715,266` | `<= 50` |
| **DataclassCommand Spec Compilation**<br><small>Wrap a `@dataclass(frozen=True, slots=True)` via `Command.from_dataclass()` with cached `DocstringSpec`.</small> | `Compile` | `14.67` | `15.06` | `17.75` | `14.08` | `68,180` | `<= 2000` |
| **Lazy CLI Route Indexing**<br><small>Construct `Cli` and lazily index `Command`, `CommandGroup`, and `@dataclass` routes without evaluating `__annotate__`.</small> | `Build` | `4.71` | `5.09` | `6.38` | `4.50` | `212,359` | `<= 250` |
| **ScanPlan Parse & CallPlan Dispatch**<br><small>End-to-end `cli.run([...])` native `ScanPlan.parse()` and fast-path `CallPlan.invoke()` dispatch.</small> | `Runtime` | `11.38` | `11.80` | `15.12` | `10.92` | `87,912` | `<= 250` |
| **Frozen @dataclass CLI Hydration**<br><small>End-to-end `cli.run([...])` hydrating a `@dataclass(frozen=True, slots=True)` payload.</small> | `Runtime` | `11.17` | `11.86` | `15.00` | `10.96` | `89,550` | `<= 250` |
| **Style Composition & ANSI Helpers**<br><small>Compose frozen `Style` objects, format text, and compute `Colors.visible_len()`.</small> | `Runtime` | `0.17` | `0.19` | `0.25` | `0.12` | `5,988,024` | `<= 100` |
| **Zero-Dependency Markdown Generation**<br><small>Render complete CLI reference documentation via `cli.to_markdown()`.</small> | `Docs` | `38.08` | `39.86` | `49.62` | `37.33` | `26,258` | `<= 2500` |
| **Boxed Multi-Column ANSI Help**<br><small>Render Unicode boxed multi-column `--help` panels via `HelpFormatter` and `Colors.box()`.</small> | `Docs` | `37.65` | `38.21` | `43.29` | `36.12` | `26,564` | `<= 1500` |

### Median Latency Breakdown (µs)

```mermaid
xychart-beta
    title "clio Lifecycle Median Latency (microseconds, lower is better)"
    x-axis ["cmd_subclass_def", "spec_compile_cold", "cmd_init_warm", "dataclass_binding_compile", "cli_build_tree", "cli_run_dispatch", "cli_run_dataclass", "color_style_render", "cli_to_markdown", "cli_format_help_boxed"]
    y-axis "Latency (us)" 0 --> 57
    bar [4.33, 49.56, 0.58, 14.67, 4.71, 11.38, 11.17, 0.17, 38.08, 37.65]
```

## Frozen Slotted Specification Footprint

Every specification and configuration object in `clio` uses `@dataclass(frozen=True, slots=True)`
to eliminate per-instance `__dict__` allocation and prevent accidental state mutation across runs.

| Dataclass | Module | Shallow Size (Bytes) | Frozen | Slotted | Architectural Role |
| :--- | :--- | ---: | :---: | :---: | :--- |
| [`Arg`][clio.arg.Arg] | `clio.arg` | `96` | `Yes` | `Yes` | Declarative Annotated[T, Arg(...)] CLI flag, parser, and env metadata |
| [`ParameterSpec`][clio.arg.ParameterSpec] | `clio.arg` | `88` | `Yes` | `Yes` | Introspected parameter type, default, Arg metadata, and coercion |
| [`DocstringSpec`][clio.docstr.DocstringSpec] | `clio.docstr` | `64` | `Yes` | `Yes` | Parsed docstring summary, body, and parameter map |
| [`OptionBinding`][clio.parser.OptionBinding] | `clio.parser` | `48` | `Yes` | `Yes` | Flag-to-ParameterSpec binding entry in ScanPlan |
| [`ScanPlan`][clio.parser.ScanPlan] | `clio.parser` | `64` | `Yes` | `Yes` | Pre-compiled O(1) strict CLI token scanner |
| [`ScanResult`][clio.parser.ScanResult] | `clio.parser` | `72` | `Yes` | `Yes` | Immutable scanned parameter dictionary and mode flags |
| [`HelpFormatter`][clio.help.HelpFormatter] | `clio.help` | `96` | `Yes` | `Yes` | Zero-dependency ANSI usage and multi-section help renderer |
| [`DataclassBinding`][clio.plan.DataclassBinding] | `clio.plan` | `72` | `Yes` | `Yes` | Pre-computed @dataclass field binding for CLI hydration |
| [`CallPlan`][clio.plan.CallPlan] | `clio.plan` | `104` | `Yes` | `Yes` | Pre-compiled sync/async dispatch plan replacing inspect.signature() |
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
| **Docs & Agent Native** | Zero-edit `clio script.py[:Cls.method]`, `to_markdown()`, `to_json_schema()`, `SKILL.md`, `--json` / `--dry-run` | Docs only | Sphinx / MkDocs plugin | `typer-cli` external package |

## Running & Updating Benchmarks

Run the standalone benchmark suite on demand with `just bench` or regenerate `docs/benchmarks.md`:

```bash
# Run standalone micro-benchmarks
just bench

# Regenerate docs/benchmarks.md with fresh measurements
uv run python benchmarks/bench_clio.py --update
```
