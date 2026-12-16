r"""Standalone performance benchmark runner and `docs/benchmarks.md` generator for `clio`."""

import platform
import statistics
import sys
import time
from collections.abc import Callable
from dataclasses import FrozenInstanceError, dataclass
from pathlib import Path
from typing import Annotated, ClassVar

from clio.arg import Arg, ParameterSpec
from clio.cli import Cli, CliConfig, PackageMeta
from clio.color import BoxStyle, Colors, Style
from clio.command import Command, CommandGroup, DataclassCommand
from clio.docstr import DocstringParser, DocstringSpec
from clio.help import HelpFormatter
from clio.markdown import MarkdownWriter
from clio.parser import CliError, OptionBinding, ScanPlan, ScanResult
from clio.plan import CallPlan, CommandSpec, DataclassBinding
from clio.runner import TargetSpec
from clio.spinner import SpinnerConfig

DOCS_BENCHMARKS_PATH = Path(__file__).resolve().parents[1] / "docs" / "benchmarks.md"


@dataclass(frozen=True, slots=True)
class BenchmarkCase:
    """Immutable specification of a single performance micro-benchmark."""

    case_id: str
    name: str
    category: str
    description: str
    iterations: int
    max_median_us: float


@dataclass(frozen=True, slots=True)
class BenchmarkMetric:
    """Immutable statistical summary of a completed benchmark case."""

    case: BenchmarkCase
    median_us: float
    mean_us: float
    min_us: float
    p95_us: float
    ops_per_sec: float


@dataclass(frozen=True, slots=True)
class ArchitectureFootprint:
    """Memory and immutability audit entry for a frozen slotted clio dataclass."""

    struct_name: str
    module_name: str
    role: str
    size_bytes: int
    is_frozen: bool
    has_slots: bool


@dataclass(frozen=True, slots=True)
class BenchmarkReport:
    """Aggregated benchmark suite report for CLI output and Zensical rendering."""

    python_version: str
    platform_label: str
    metrics: tuple[BenchmarkMetric, ...]
    footprints: tuple[ArchitectureFootprint, ...]


@dataclass(frozen=True, slots=True)
class BenchDeployConfig:
    """Deploy a service artifact to the target cluster.

    Args:
        host: Target cluster hostname.
        port: Target cluster port.
        tls: Enable TLS encryption.
    """

    name: ClassVar[str] = "config"

    host: str
    port: Annotated[int, Arg(short="-p", metavar="PORT")] = 8443
    tls: bool = False

    def __call__(self) -> None:
        """Execute the deployment configuration."""


class BenchDeployCommand(Command):
    """Deploy application services to an environment."""

    name = "deploy"

    def __call__(
        self,
        env: str,
        workers: Annotated[int, Arg(short="-w", metavar="N")] = 4,
        *,
        force: Annotated[bool, "Bypass pre-flight checks."] = False,
    ) -> None:
        """Execute the deployment command.

        Args:
            env: Target deployment environment name.
            workers: Number of parallel rollout workers.
        """


class BenchStatusCommand(Command):
    """Check cluster health status."""

    name = "status"

    def __call__(self, *, verbose: bool = False) -> None:
        """Return health check status code.

        Args:
            verbose: Print detailed node diagnostics.
        """


class BenchClusterGroup(CommandGroup):
    """Manage cluster operations."""

    name = "cluster"
    subcommands = [BenchStatusCommand]


class BenchmarkSuite:
    """Execute `clio` lifecycle micro-benchmarks, audit frozen footprints, and render docs."""

    @staticmethod
    def measure_case(case: BenchmarkCase, fn: Callable[[], object], *, warmup: int = 25) -> BenchmarkMetric:
        """Run warmup and timed iterations for a single benchmark callable."""
        for _ in range(warmup):
            fn()

        samples_us: list[float] = []
        perf_counter = time.perf_counter_ns
        for _ in range(case.iterations):
            start_ns = perf_counter()
            fn()
            samples_us.append((perf_counter() - start_ns) / 1_000.0)

        samples_us.sort()
        median_us = statistics.median(samples_us)
        mean_us = statistics.fmean(samples_us)
        min_us = samples_us[0]
        p95_us = samples_us[min(len(samples_us) - 1, int(len(samples_us) * 0.95))]
        ops_per_sec = 1_000_000.0 / median_us if median_us > 0 else 0.0
        return BenchmarkMetric(
            case=case,
            median_us=median_us,
            mean_us=mean_us,
            min_us=min_us,
            p95_us=p95_us,
            ops_per_sec=ops_per_sec,
        )

    @staticmethod
    def collect_architecture_footprints() -> tuple[ArchitectureFootprint, ...]:
        """Audit all 16 core clio frozen slotted dataclasses for size and immutability."""
        arg_meta = Arg(short="-w", help="Number of parallel rollout workers.", metavar="N")
        param_spec = ParameterSpec(
            name="workers",
            annotation=int,
            default=4,
            docstring="Number of parallel rollout workers.",
            is_optional=True,
            arg_meta=arg_meta,
        )
        doc_spec = DocstringSpec(
            description="Deploy application services.",
            help_text="Deploy application services.",
            parameters={"workers": "Number of parallel rollout workers."},
            specs=(param_spec,),
        )
        opt_binding = OptionBinding(spec=param_spec, implicit_bool=None)
        scan_plan = ScanPlan.compile((param_spec,))
        scan_result = ScanResult(values={"workers": 8})
        help_fmt = HelpFormatter()
        dc_binding = DataclassBinding(
            param_name="config",
            dc_cls=BenchDeployConfig,
            field_map=(("host", "host"), ("port", "port"), ("tls", "tls")),
            is_positional_only=False,
        )
        call_plan = CallPlan(
            has_custom_call=True,
            is_async=False,
            pos_params=(),
            kw_params=("env", "workers", "force"),
            dc_bindings=(dc_binding,),
            self_dc_binding=None,
            has_var_kw=False,
            consumed_names=frozenset({"env", "workers", "force"}),
            simple_kw_names=("env", "workers", "force"),
        )
        cmd_spec = CommandSpec(
            name="deploy",
            aliases=(),
            description="Deploy application services.",
            help_text="Deploy application services.",
            docstring_spec=doc_spec,
            call_plan=call_plan,
            scan_plan=scan_plan,
        )
        pkg_meta = PackageMeta(
            name="clio",
            version="0.1.0",
            summary="Lightweight CLI framework.",
            author="Tom Stanton",
            license="GPL-3.0-only",
            homepage="https://github.com/tomdstanton/clio",
            repository="https://github.com/tomdstanton/clio",
            documentation="https://tomdstanton.github.io/clio/",
            urls={},
        )
        cli_cfg = CliConfig(
            prog="clio",
            description="Lightweight CLI framework.",
            epilog=None,
            version="0.1.0",
            formatter=help_fmt,
            package_meta=pkg_meta,
        )
        entries: list[tuple[object, str, str]] = [
            (arg_meta, "clio.arg", "Declarative Annotated[T, Arg(...)] CLI flag, parser, and env metadata"),
            (param_spec, "clio.arg", "Introspected parameter type, default, Arg metadata, and coercion"),
            (doc_spec, "clio.docstr", "Parsed docstring summary, body, and parameter map"),
            (opt_binding, "clio.parser", "Flag-to-ParameterSpec binding entry in ScanPlan"),
            (scan_plan, "clio.parser", "Pre-compiled O(1) strict CLI token scanner"),
            (scan_result, "clio.parser", "Immutable scanned parameter dictionary and mode flags"),
            (help_fmt, "clio.help", "Zero-dependency ANSI usage and multi-section help renderer"),
            (dc_binding, "clio.plan", "Pre-computed @dataclass field binding for CLI hydration"),
            (call_plan, "clio.plan", "Pre-compiled sync/async dispatch plan replacing inspect.signature()"),
            (cmd_spec, "clio.plan", "Cached command specification (name, help, ScanPlan, CallPlan)"),
            (pkg_meta, "clio.cli", "Extracted PEP 621 package metadata from importlib.metadata"),
            (cli_cfg, "clio.cli", "Immutable root CLI configuration and behavior flags"),
            (SpinnerConfig(), "clio.spinner", "Visual glyph frames, timing interval, and Style for Spinner"),
            (
                TargetSpec.parse("path/to/script.py:my_fn"),
                "clio.runner",
                "Parsed zero-edit file/module target specifier",
            ),
            (BoxStyle.ROUNDED, "clio.color", "Border glyph specification for boxed help and terminal panels"),
            (
                Style(fg=Colors.BRIGHT_CYAN, bold=True),
                "clio.color",
                "Composable ANSI SGR style sequence with pre-compiled prefix",
            ),
        ]

        footprints: list[ArchitectureFootprint] = []
        for instance, mod_name, role in entries:
            cls = type(instance)
            slots: tuple[str, ...] = getattr(cls, "__slots__", ())
            has_slots = bool(slots) and not hasattr(instance, "__dict__")
            is_frozen = False
            try:
                setattr(instance, slots[0], None)
            except FrozenInstanceError:
                is_frozen = True

            footprints.append(
                ArchitectureFootprint(
                    struct_name=cls.__name__,
                    module_name=mod_name,
                    role=role,
                    size_bytes=sys.getsizeof(instance),
                    is_frozen=is_frozen,
                    has_slots=has_slots,
                )
            )
        return tuple(footprints)

    @classmethod
    def run_all(cls) -> BenchmarkReport:
        """Execute all lifecycle micro-benchmarks and collect architecture footprints."""
        case_subclass = BenchmarkCase(
            case_id="cmd_subclass_def",
            name="Command Subclass Definition",
            category="Compile",
            description="Define a `Command` subclass (`__init_subclass__` with PEP 649 lazy `__annotate__`).",
            iterations=400,
            max_median_us=250.0,
        )

        def bench_subclass_def() -> type[Command]:
            class DynamicCommand(Command):
                """Dynamic benchmark command."""

                def __call__(self, name: str, count: Annotated[int, Arg(short="-c")] = 1) -> None:
                    """Run dynamic command."""

            return DynamicCommand

        case_cold_spec = BenchmarkCase(
            case_id="spec_compile_cold",
            name="Cold CommandSpec Compilation",
            category="Compile",
            description="Single-pass cold introspection (`annotationlib` + `ScanPlan.compile` + `CallPlan.compile`).",
            iterations=250,
            max_median_us=2000.0,
        )

        def bench_cold_spec() -> CommandSpec:
            DocstringParser.clear_cache()
            BenchDeployCommand._spec = None
            return BenchDeployCommand.get_spec()

        BenchDeployCommand.get_spec()

        case_warm_init = BenchmarkCase(
            case_id="cmd_init_warm",
            name="Warm Command Instantiation",
            category="Runtime",
            description="Instantiate a `Command` subclass when `CommandSpec` is already cached on the class.",
            iterations=2000,
            max_median_us=50.0,
        )

        def bench_warm_init() -> BenchDeployCommand:
            return BenchDeployCommand()

        case_dc_compile = BenchmarkCase(
            case_id="dataclass_binding_compile",
            name="DataclassCommand Spec Compilation",
            category="Compile",
            description="Wrap a `@dataclass(frozen=True, slots=True)` via `Command.from_dataclass()` with cached `DocstringSpec`.",
            iterations=300,
            max_median_us=2000.0,
        )

        def bench_dc_compile() -> DataclassCommand:
            return Command.from_dataclass(BenchDeployConfig, name="config")

        case_cli_build = BenchmarkCase(
            case_id="cli_build_tree",
            name="Lazy CLI Route Indexing",
            category="Build",
            description="Construct `Cli` and lazily index `Command`, `CommandGroup`, and `@dataclass` routes without evaluating `__annotate__`.",
            iterations=500,
            max_median_us=250.0,
        )

        def bench_cli_build() -> Cli:
            cli = Cli(prog="bench", description="Benchmark CLI", version="1.0.0")
            cli.add_command(BenchDeployCommand)
            cli.add_command(BenchClusterGroup)
            cli.add_command(BenchDeployConfig)
            return cli

        runtime_cli = bench_cli_build()

        case_cli_dispatch = BenchmarkCase(
            case_id="cli_run_dispatch",
            name="ScanPlan Parse & CallPlan Dispatch",
            category="Runtime",
            description="End-to-end `cli.run([...])` native `ScanPlan.parse()` and fast-path `CallPlan.invoke()` dispatch.",
            iterations=1000,
            max_median_us=250.0,
        )

        def bench_cli_dispatch() -> None:
            runtime_cli.run(["deploy", "production", "-w", "8", "--force"])

        case_cli_dataclass = BenchmarkCase(
            case_id="cli_run_dataclass",
            name="Frozen @dataclass CLI Hydration",
            category="Runtime",
            description="End-to-end `cli.run([...])` hydrating a `@dataclass(frozen=True, slots=True)` payload.",
            iterations=1000,
            max_median_us=250.0,
        )

        def bench_cli_dataclass() -> None:
            runtime_cli.run(["config", "api.internal", "-p", "9443", "--tls"])

        case_color_style = BenchmarkCase(
            case_id="color_style_render",
            name="Style Composition & ANSI Helpers",
            category="Runtime",
            description="Compose frozen `Style` objects, format text, and compute `Colors.visible_len()`.",
            iterations=1500,
            max_median_us=100.0,
        )
        base_style = Style(fg=Colors.BRIGHT_CYAN) | Style(bold=True)

        def bench_color_style() -> int:
            return Colors.visible_len(base_style("--workers"))

        case_to_markdown = BenchmarkCase(
            case_id="cli_to_markdown",
            name="Zero-Dependency Markdown Generation",
            category="Docs",
            description="Render complete CLI reference documentation via `cli.to_markdown()`.",
            iterations=300,
            max_median_us=2500.0,
        )

        def bench_to_markdown() -> str:
            return runtime_cli.to_markdown()

        case_boxed_help = BenchmarkCase(
            case_id="cli_format_help_boxed",
            name="Boxed Multi-Column ANSI Help",
            category="Docs",
            description="Render Unicode boxed multi-column `--help` panels via `HelpFormatter` and `Colors.box()`.",
            iterations=400,
            max_median_us=1500.0,
        )
        deploy_leaf = BenchDeployCommand()
        bench_fmt = HelpFormatter(boxed=True)

        def bench_boxed_help() -> str:
            return bench_fmt.format_help(
                "bench deploy",
                description=deploy_leaf.description,
                scan_plan=deploy_leaf.get_scan_plan(),
                agent_mode=False,
            )

        metrics = (
            cls.measure_case(case_subclass, bench_subclass_def),
            cls.measure_case(case_cold_spec, bench_cold_spec),
            cls.measure_case(case_warm_init, bench_warm_init),
            cls.measure_case(case_dc_compile, bench_dc_compile),
            cls.measure_case(case_cli_build, bench_cli_build),
            cls.measure_case(case_cli_dispatch, bench_cli_dispatch),
            cls.measure_case(case_cli_dataclass, bench_cli_dataclass),
            cls.measure_case(case_color_style, bench_color_style),
            cls.measure_case(case_to_markdown, bench_to_markdown),
            cls.measure_case(case_boxed_help, bench_boxed_help),
        )
        return BenchmarkReport(
            python_version=f"Python {platform.python_version()} ({platform.python_implementation()})",
            platform_label=f"{platform.system()} {platform.release()} ({platform.machine()})",
            metrics=metrics,
            footprints=cls.collect_architecture_footprints(),
        )

    @staticmethod
    def render_markdown(report: BenchmarkReport) -> str:
        """Render the BenchmarkReport into a Zensical-compatible Markdown page."""
        chart_labels = ", ".join(f'"{m.case.case_id}"' for m in report.metrics)
        chart_values = ", ".join(f"{m.median_us:.2f}" for m in report.metrics)
        max_y = max(max(m.median_us for m in report.metrics) * 1.15, 50.0)

        metric_rows = [
            (
                f"**{m.case.name}**<br><small>{m.case.description}</small>",
                f"`{m.case.category}`",
                f"`{m.median_us:.2f}`",
                f"`{m.mean_us:.2f}`",
                f"`{m.p95_us:.2f}`",
                f"`{m.min_us:.2f}`",
                f"`{m.ops_per_sec:,.0f}`",
                f"`<= {m.case.max_median_us:.0f}`",
            )
            for m in report.metrics
        ]
        footprint_rows = [
            (
                f"[`{fp.struct_name}`][{fp.module_name}.{fp.struct_name}]",
                f"`{fp.module_name}`",
                f"`{fp.size_bytes}`",
                "`Yes`" if fp.is_frozen else "`No`",
                "`Yes`" if fp.has_slots else "`No`",
                fp.role,
            )
            for fp in report.footprints
        ]
        comparison_rows = (
            (
                "**Runtime Dependencies**",
                "**0** (`stdlib` + `annotationlib` only)",
                "`typing-extensions`",
                "`attrs`, `rich`, `docstring-parser`",
                "`click`, `rich`, `shellingham`, `typing-extensions`",
            ),
            (
                "**Annotation Engine**",
                "**Native PEP 649 `__annotate__` + `Format.FORWARDREF` + PEP 695 `type`** (lazy on matched route only)",
                "Pydantic-style class field evaluation across tree",
                "`typing.get_type_hints` + `Annotated` inspection",
                "`typing.get_type_hints` + Click `OptionInfo`",
            ),
            (
                "**Async & Spinners**",
                "**Pay-only-when-used `async` + thread-backed `@Spinner`** (`CLIO_AGENT=1` / `--json` aware)",
                "Always-async `asyncio.run()` + `asyncio` spinner",
                "Sync-first (`rich` spinners external)",
                "Sync-only unless manually wrapped",
            ),
            (
                "**Dispatch Overhead**",
                "**Native `ScanPlan` + `CallPlan`** — zero `argparse` / `Namespace` / runtime `inspect`",
                "Class hydration + coroutine loop startup",
                "Runtime token coercion & binding",
                "Click context stack + callback wrapper frames",
            ),
            (
                "**Help & Error Rendering**",
                "Direct ANSI SGR (`HelpFormatter`), lazy `difflib` on error only",
                "Custom ANSI formatter",
                "`rich` console layout & table rendering",
                "`rich` traceback & box rendering",
            ),
            (
                "**Docs & Agent Native**",
                "Zero-edit `clio script.py[:Cls.method]`, `to_markdown()`, `to_json_schema()`, `SKILL.md`, `--json` / `--dry-run`",
                "Docs only",
                "Sphinx / MkDocs plugin",
                "`typer-cli` external package",
            ),
        )

        md = (
            MarkdownWriter()
            .heading("Performance & Architecture Benchmarks", level=1)
            .paragraph(
                "`clio` is engineered around a strict **Stateless Specification / Stateful Execution** split\n"
                "built natively on Python 3.14's `annotationlib` (PEP 649 / PEP 749) and a custom zero-`argparse`\n"
                "token scanner (`ScanPlan`). Expensive introspection (`annotationlib`, `inspect.signature`,\n"
                "PEP 695 `TypeAliasType` unwrapping, docstring parsing, `Annotated[T, Arg(...)]` extraction,\n"
                "and `@dataclass` field binding) happens **lazily on the matched command path only** and is\n"
                "cached in immutable `@dataclass(frozen=True, slots=True)` specifications."
            )
            .admonition(
                "info",
                "Benchmark Environment",
                (
                    f"- **Runtime**: `{report.python_version}`",
                    f"- **Platform**: `{report.platform_label}`",
                    "- **Suite**: `benchmarks/bench_clio.py` (run manually via `just bench`)",
                ),
            )
            .heading("Lifecycle Architecture", level=2)
            .code_block(
                "flowchart LR\n"
                '    A["Lazy Route Indexing\\n(Cli.add_command)"] --> B["O(depth) Subcommand Match\\n(Zero Sibling __annotate__)"]\n'
                '    B --> C["Single-Pass Spec Compile\\n(annotationlib + ScanPlan + CallPlan)"]\n'
                '    C --> D["O(1) Token Scan & Dispatch\\n(ScanPlan.parse + CallPlan.invoke)"]',
                lang="mermaid",
            )
            .heading("Micro-Benchmark Results", level=2)
            .table(
                (
                    "Benchmark",
                    "Category",
                    "Median (µs)",
                    "Mean (µs)",
                    "P95 (µs)",
                    "Min (µs)",
                    "Throughput (ops/s)",
                    "Budget (µs)",
                ),
                metric_rows,
                alignments=("left", "left", "right", "right", "right", "right", "right", "right"),
            )
            .heading("Median Latency Breakdown (µs)", level=3)
            .code_block(
                "xychart-beta\n"
                '    title "clio Lifecycle Median Latency (microseconds, lower is better)"\n'
                f"    x-axis [{chart_labels}]\n"
                f'    y-axis "Latency (us)" 0 --> {max_y:.0f}\n'
                f"    bar [{chart_values}]",
                lang="mermaid",
            )
            .heading("Frozen Slotted Specification Footprint", level=2)
            .paragraph(
                "Every specification and configuration object in `clio` uses `@dataclass(frozen=True, slots=True)`\n"
                "to eliminate per-instance `__dict__` allocation and prevent accidental state mutation across runs."
            )
            .table(
                ("Dataclass", "Module", "Shallow Size (Bytes)", "Frozen", "Slotted", "Architectural Role"),
                footprint_rows,
                alignments=("left", "left", "right", "center", "center", "left"),
            )
            .heading("Why `clio` Stays Fast vs. `clypi`, `cyclopts` & `typer`", level=2)
            .table(("Dimension", "`clio` (Python 3.14+)", "`clypi`", "`cyclopts`", "`typer`"), comparison_rows)
            .heading("Running & Updating Benchmarks", level=2)
            .paragraph(
                "Run the standalone benchmark suite on demand with `just bench` or regenerate `docs/benchmarks.md`:"
            )
            .code_block(
                "# Run standalone micro-benchmarks\n"
                "just bench\n\n"
                "# Regenerate docs/benchmarks.md with fresh measurements\n"
                "uv run python benchmarks/bench_clio.py --update",
                lang="bash",
            )
        )
        return f"{md.render()}\n"


@dataclass(frozen=True, slots=True)
class RunBenchmarks:
    """Run `clio` micro-benchmarks and optionally regenerate `docs/benchmarks.md`.

    Args:
        update: Overwrite `docs/benchmarks.md` with fresh benchmark measurements.
        enforce_budgets: Exit non-zero if any benchmark exceeds its median microsecond budget.
    """

    update: Annotated[bool, Arg(short="-u")] = False
    enforce_budgets: Annotated[bool, Arg(short="-e")] = False

    def __call__(self) -> dict[str, object]:
        """Execute the benchmark suite and print summary measurements."""
        report = BenchmarkSuite.run_all()
        for metric in report.metrics:
            status = "OK" if metric.median_us <= metric.case.max_median_us else "OVER"
            print(
                f"{metric.case.case_id:26s} median={metric.median_us:7.2f} us  "
                f"p95={metric.p95_us:7.2f} us  budget<={metric.case.max_median_us:6.0f} us  [{status}]"
            )
        if self.update:
            rendered = BenchmarkSuite.render_markdown(report)
            DOCS_BENCHMARKS_PATH.parent.mkdir(parents=True, exist_ok=True)
            DOCS_BENCHMARKS_PATH.write_text(rendered, encoding="utf-8")
            print(f"Updated {DOCS_BENCHMARKS_PATH}")
        if self.enforce_budgets:
            failures = [m for m in report.metrics if m.median_us > m.case.max_median_us]
            if failures:
                details = "; ".join(
                    f"{m.case.case_id}: {m.median_us:.2f} us > {m.case.max_median_us:.0f} us" for m in failures
                )
                raise CliError(f"Benchmark budget exceeded: {details}", exit_code=1)
        return {"cases": len(report.metrics), "footprints": len(report.footprints), "updated": self.update}


if __name__ == "__main__":
    Cli(prog="bench-clio", command=RunBenchmarks, enable_agent_flags=True).run()
