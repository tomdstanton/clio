r"""`pytest-benchmark` regression suite, footprint audit, and `docs/benchmarks.md` generator for `clio`."""

import io
import json
import platform
import subprocess
import sys
import tempfile
from collections.abc import Callable
from dataclasses import FrozenInstanceError, dataclass
from pathlib import Path
from typing import Annotated, Any, ClassVar

from clio.agent import AgentErrorSpec, AgentMessage, AgentResult, StreamIO
from clio.arg import Arg, ParameterSpec
from clio.cli import Cli, CliConfig, PackageMeta
from clio.color import BoxStyle, Colors, Style
from clio.command import Command, CommandGroup, DataclassCommand
from clio.docstr import CompiledSpecs, DataclassTree, DocstringParser, DocstringSpec
from clio.help import HelpFormatter
from clio.markdown import MarkdownWriter
from clio.parser import CliError, OptionBinding, ScanPlan, ScanResult
from clio.plan import CallPlan, CommandSpec, DataclassBinding
from clio.runner import TargetSpec
from clio.spinner import SpinnerConfig

DOCS_BENCHMARKS_PATH = Path(__file__).resolve().parents[1] / "docs" / "benchmarks.md"


@dataclass(frozen=True, slots=True)
class BenchmarkCase:
    """Immutable specification of a single `pytest-benchmark` micro-benchmark."""

    case_id: str
    name: str
    category: str
    description: str
    max_median_us: float


@dataclass(frozen=True, slots=True)
class BenchmarkMetric:
    """Immutable statistical summary extracted from `pytest-benchmark` JSON output."""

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
    """Aggregated benchmark suite report for Zensical Markdown rendering."""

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


@dataclass(frozen=True, slots=True)
class BenchEndpoint:
    """Network endpoint coordinates for recursive `@dataclass` unpacking."""

    host: str
    port: int = 8080


@dataclass(frozen=True, slots=True)
class BenchTlsOptions:
    """Optional TLS configuration for lazy `Dataclass | None = None` hydration."""

    cert: str
    verify: bool = True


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


class BenchSyncCommand(Command):
    """Synchronize data between two endpoints."""

    name = "sync"

    def __call__(
        self,
        src: BenchEndpoint,
        dst: BenchEndpoint,
        *,
        tls: BenchTlsOptions | None = None,
    ) -> tuple[BenchEndpoint, BenchEndpoint, BenchTlsOptions | None]:
        """Run recursive dataclass sync."""
        return (src, dst, tls)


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
    """Canonical registry of `clio` benchmarks, footprint audits, and docs rendering."""

    CASES: ClassVar[tuple[BenchmarkCase, ...]] = (
        BenchmarkCase(
            case_id="cmd_subclass_def",
            name="Command Subclass Definition",
            category="Compile",
            description="Define a `Command` subclass (`__init_subclass__` with PEP 649 lazy `__annotate__`).",
            max_median_us=100.0,
        ),
        BenchmarkCase(
            case_id="spec_compile_cold",
            name="Cold CommandSpec Compilation",
            category="Compile",
            description="Single-pass cold introspection (`annotationlib` + `ScanPlan.compile` + `CallPlan.compile`).",
            max_median_us=750.0,
        ),
        BenchmarkCase(
            case_id="cmd_init_warm",
            name="Warm Command Instantiation",
            category="Runtime",
            description="Instantiate a `Command` subclass when `CommandSpec` is already cached on the class.",
            max_median_us=25.0,
        ),
        BenchmarkCase(
            case_id="dataclass_binding_compile",
            name="DataclassCommand Spec Compilation",
            category="Compile",
            description="Wrap a `@dataclass(frozen=True, slots=True)` via `Command.from_dataclass()` with cached `DocstringSpec`.",
            max_median_us=400.0,
        ),
        BenchmarkCase(
            case_id="cli_build_tree",
            name="Lazy CLI Route Indexing",
            category="Build",
            description="Construct `Cli` and lazily index `Command`, `CommandGroup`, and `@dataclass` routes without evaluating `__annotate__`.",
            max_median_us=100.0,
        ),
        BenchmarkCase(
            case_id="cli_run_dispatch",
            name="ScanPlan Parse & CallPlan Dispatch",
            category="Runtime",
            description="End-to-end `cli.run([...])` native `ScanPlan.parse()` and fast-path `CallPlan.invoke()` dispatch.",
            max_median_us=150.0,
        ),
        BenchmarkCase(
            case_id="cli_run_dataclass",
            name="Frozen @dataclass CLI Hydration",
            category="Runtime",
            description="End-to-end `cli.run([...])` hydrating a `@dataclass(frozen=True, slots=True)` payload.",
            max_median_us=150.0,
        ),
        BenchmarkCase(
            case_id="recursive_dataclass_unpack",
            name="Recursive @dataclass Unpacking",
            category="Runtime",
            description="End-to-end `cli.run([...])` hydrating nested `@dataclass`es with auto-prefixing and optional `| None` lazy hydration.",
            max_median_us=250.0,
        ),
        BenchmarkCase(
            case_id="stream_io_json_encode",
            name="Binary UTF-8 StreamIO JSON Emit",
            category="Agent I/O",
            description="Single-pass C `JSONEncoder` serialization of `AgentResult` (`@dataclass` + UTF-8 + captured TSV) to `io.BytesIO`.",
            max_median_us=250.0,
        ),
        BenchmarkCase(
            case_id="color_style_render",
            name="Style Composition & ANSI Helpers",
            category="Runtime",
            description="Compose frozen `Style` objects, format text, and compute `Colors.visible_len()`.",
            max_median_us=25.0,
        ),
        BenchmarkCase(
            case_id="cli_to_markdown",
            name="Zero-Dependency Markdown Generation",
            category="Docs",
            description="Render complete CLI reference documentation via `cli.to_markdown()`.",
            max_median_us=600.0,
        ),
        BenchmarkCase(
            case_id="cli_format_help_boxed",
            name="Boxed Multi-Column ANSI Help",
            category="Docs",
            description="Render Unicode boxed multi-column `--help` panels via `HelpFormatter` and `Colors.box()`.",
            max_median_us=500.0,
        ),
    )
    CASE_MAP: ClassVar[dict[str, BenchmarkCase]] = {c.case_id: c for c in CASES}

    @classmethod
    def run_case(cls, benchmark: Any, case_id: str, fn: Callable[[], object]) -> None:
        """Execute a single case under `pytest-benchmark` and assert its hard ceiling budget."""
        case = cls.CASE_MAP[case_id]
        benchmark.group = case.category
        benchmark.extra_info["case_id"] = case.case_id
        benchmark.extra_info["name"] = case.name
        benchmark.extra_info["category"] = case.category
        benchmark.extra_info["description"] = case.description
        benchmark.extra_info["max_median_us"] = case.max_median_us
        benchmark(fn)
        if benchmark.stats is not None:
            median_us = benchmark.stats.stats.median * 1_000_000.0
            assert median_us <= case.max_median_us, (
                f"{case.case_id} median {median_us:.2f} us exceeded ceiling budget {case.max_median_us:.0f} us"
            )

    @staticmethod
    def build_sample_cli() -> Cli:
        """Construct the standard multi-command benchmark CLI."""
        cli = Cli(prog="bench", description="Benchmark CLI", version="1.0.0")
        cli.add_command(BenchDeployCommand)
        cli.add_command(BenchClusterGroup)
        cli.add_command(BenchDeployConfig)
        return cli

    @staticmethod
    def collect_architecture_footprints() -> tuple[ArchitectureFootprint, ...]:
        """Audit all 21 core clio frozen slotted dataclasses for size and immutability."""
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
        dc_tree = DataclassTree(param_name="config", dc_cls=BenchDeployConfig, field_map=(("host", "host"),))
        compiled_specs = CompiledSpecs(specs=(param_spec,), kw_params=("workers",), dc_trees=(dc_tree,))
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
        agent_msg = AgentMessage(level="stdout", text="id\tseq\nctg_1\tACGT")
        agent_err = AgentErrorSpec(message="invalid flag", exit_code=2, suggestions=("--workers",))
        agent_res = AgentResult(ok=True, command="deploy", result={"ok": True}, messages=(agent_msg,))
        entries: list[tuple[object, str, str]] = [
            (agent_msg, "clio.agent", "Immutable captured diagnostic or stdout/stderr message"),
            (agent_err, "clio.agent", "Structured error payload for `--json` and agent execution modes"),
            (agent_res, "clio.agent", "Binary-first structured `--json` and `--dry-run` execution envelope"),
            (arg_meta, "clio.arg", "Declarative Annotated[T, Arg(...)] CLI flag, parser, and env metadata"),
            (param_spec, "clio.arg", "Introspected parameter type, default, Arg metadata, and coercion"),
            (dc_tree, "clio.docstr", "Disambiguated recursive `@dataclass` blueprint with prefix/optional metadata"),
            (compiled_specs, "clio.docstr", "Unified compiled parameter specs and unpacked `@dataclass` trees"),
            (doc_spec, "clio.docstr", "Parsed docstring summary, body, and parameter map"),
            (opt_binding, "clio.parser", "Flag-to-ParameterSpec binding entry in ScanPlan"),
            (scan_plan, "clio.parser", "Pre-compiled O(1) strict CLI token scanner"),
            (scan_result, "clio.parser", "Immutable scanned parameter dictionary and mode flags"),
            (help_fmt, "clio.help", "Zero-dependency ANSI usage and multi-section help renderer"),
            (dc_binding, "clio.plan", "Pre-computed recursive @dataclass field binding for CLI hydration"),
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
    def report_from_json(cls, json_path: Path) -> BenchmarkReport:
        """Construct a `BenchmarkReport` from `pytest-benchmark`'s `--benchmark-json` output."""
        payload = json.loads(json_path.read_text(encoding="utf-8"))
        by_id: dict[str, dict[str, Any]] = {}
        for entry in payload.get("benchmarks", ()):
            extra = entry.get("extra_info") or {}
            case_id = extra.get("case_id")
            if isinstance(case_id, str):
                by_id[case_id] = entry

        metrics: list[BenchmarkMetric] = []
        for case in cls.CASES:
            entry = by_id[case.case_id]
            stats = entry["stats"]
            data = sorted(stats.get("data") or ())
            if data:
                p95_us = data[min(len(data) - 1, int(len(data) * 0.95))] * 1_000_000.0
            else:
                p95_us = (stats["q3"] + stats["stddev"]) * 1_000_000.0
            metrics.append(
                BenchmarkMetric(
                    case=case,
                    median_us=stats["median"] * 1_000_000.0,
                    mean_us=stats["mean"] * 1_000_000.0,
                    min_us=stats["min"] * 1_000_000.0,
                    p95_us=p95_us,
                    ops_per_sec=stats["ops"],
                )
            )

        return BenchmarkReport(
            python_version=f"Python {platform.python_version()} ({platform.python_implementation()})",
            platform_label=f"{platform.system()} {platform.release()} ({platform.machine()})",
            metrics=tuple(metrics),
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
                "Binary UTF-8 `StreamIO`, zero-edit `clio script.py[:Cls.method]`, `to_markdown()`, `to_json_schema()`, `SKILL.md`, `--json` / `--dry-run`",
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
                "and recursive `@dataclass` field binding) happens **lazily on the matched command path only** and is\n"
                "cached in immutable `@dataclass(frozen=True, slots=True)` specifications."
            )
            .admonition(
                "info",
                "Benchmark Environment",
                (
                    f"- **Runtime**: `{report.python_version}`",
                    f"- **Platform**: `{report.platform_label}`",
                    "- **Suite**: `benchmarks/bench_clio.py` (`pytest-benchmark` regression gate via `just bench`)",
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
                "Run the `pytest-benchmark` regression gate on demand (or as part of `just ci`), refresh your local "
                "baseline, or regenerate `docs/benchmarks.md`:"
            )
            .code_block(
                "# Run pytest-benchmark regression gate (auto-saves baseline on first run; fails on >15% median regression)\n"
                "just bench\n\n"
                "# Refresh local baseline after intentional performance changes\n"
                "just bench --save\n\n"
                "# Regenerate docs/benchmarks.md from fresh pytest-benchmark measurements\n"
                "just bench --update",
                lang="bash",
            )
        )
        return f"{md.render()}\n"


class TestClioBenchmarks:
    """`pytest-benchmark` suite enforcing both relative regression checks and hard ceiling budgets."""

    def test_cmd_subclass_def(self, benchmark: Any) -> None:
        def _run() -> type[Command]:
            class DynamicCommand(Command):
                """Dynamic benchmark command."""

                def __call__(self, name: str, count: Annotated[int, Arg(short="-c")] = 1) -> None:
                    """Run dynamic command."""

            return DynamicCommand

        BenchmarkSuite.run_case(benchmark, "cmd_subclass_def", _run)

    def test_spec_compile_cold(self, benchmark: Any) -> None:
        def _run() -> CommandSpec:
            DocstringParser.clear_cache()
            BenchDeployCommand._spec = None
            return BenchDeployCommand.get_spec()

        BenchmarkSuite.run_case(benchmark, "spec_compile_cold", _run)
        BenchDeployCommand.get_spec()

    def test_cmd_init_warm(self, benchmark: Any) -> None:
        BenchDeployCommand.get_spec()
        BenchmarkSuite.run_case(benchmark, "cmd_init_warm", BenchDeployCommand)

    def test_dataclass_binding_compile(self, benchmark: Any) -> None:
        def _run() -> DataclassCommand:
            return Command.from_dataclass(BenchDeployConfig, name="config")

        BenchmarkSuite.run_case(benchmark, "dataclass_binding_compile", _run)

    def test_cli_build_tree(self, benchmark: Any) -> None:
        BenchmarkSuite.run_case(benchmark, "cli_build_tree", BenchmarkSuite.build_sample_cli)

    def test_cli_run_dispatch(self, benchmark: Any) -> None:
        runtime_cli = BenchmarkSuite.build_sample_cli()
        BenchmarkSuite.run_case(
            benchmark,
            "cli_run_dispatch",
            lambda: runtime_cli.run(["deploy", "production", "-w", "8", "--force"]),
        )

    def test_cli_run_dataclass(self, benchmark: Any) -> None:
        runtime_cli = BenchmarkSuite.build_sample_cli()
        BenchmarkSuite.run_case(
            benchmark,
            "cli_run_dataclass",
            lambda: runtime_cli.run(["config", "api.internal", "-p", "9443", "--tls"]),
        )

    def test_recursive_dataclass_unpack(self, benchmark: Any) -> None:
        sync_cli = Cli(prog="syncbench", commands=[BenchSyncCommand])
        BenchmarkSuite.run_case(
            benchmark,
            "recursive_dataclass_unpack",
            lambda: sync_cli.run(["sync", "--src-host", "db1", "--dst-host", "db2", "--cert", "ca.pem"]),
        )

    def test_stream_io_json_encode(self, benchmark: Any) -> None:
        buf = io.BytesIO()
        sample_env = AgentResult(
            ok=True,
            command="sync",
            result={
                "config": BenchDeployConfig(host="api.internal", port=9443, tls=True),
                "note": "café 🚀",
                "items": [{"id": i, "score": 0.95} for i in range(16)],
            },
            messages=(AgentMessage(level="stdout", text="id\tseq\nctg_1\tACGT"),),
        )

        def _run() -> None:
            buf.seek(0)
            buf.truncate(0)
            StreamIO.write_json(sample_env, buf)

        BenchmarkSuite.run_case(benchmark, "stream_io_json_encode", _run)

    def test_color_style_render(self, benchmark: Any) -> None:
        base_style = Style(fg=Colors.BRIGHT_CYAN) | Style(bold=True)
        BenchmarkSuite.run_case(benchmark, "color_style_render", lambda: Colors.visible_len(base_style("--workers")))

    def test_cli_to_markdown(self, benchmark: Any) -> None:
        runtime_cli = BenchmarkSuite.build_sample_cli()
        BenchmarkSuite.run_case(benchmark, "cli_to_markdown", runtime_cli.to_markdown)

    def test_cli_format_help_boxed(self, benchmark: Any) -> None:
        deploy_leaf = BenchDeployCommand()
        bench_fmt = HelpFormatter(boxed=True)
        BenchmarkSuite.run_case(
            benchmark,
            "cli_format_help_boxed",
            lambda: bench_fmt.format_help(
                "bench deploy",
                description=deploy_leaf.description,
                scan_plan=deploy_leaf.get_scan_plan(),
                agent_mode=False,
            ),
        )

    def test_architecture_footprints(self) -> None:
        footprints = BenchmarkSuite.collect_architecture_footprints()
        assert len(footprints) == 21
        for fp in footprints:
            assert fp.is_frozen and fp.has_slots, f"{fp.module_name}.{fp.struct_name} must be frozen & slotted"


@dataclass(frozen=True, slots=True)
class RunBenchmarks:
    """Run `clio` `pytest-benchmark` regression gate and optionally update `docs/benchmarks.md`.

    Args:
        save: Record and overwrite the baseline in `storage` without comparing against prior baselines.
        update: Regenerate `docs/benchmarks.md` from fresh `pytest-benchmark` JSON measurements.
        fail_pct: Maximum allowed median regression percentage relative to the saved baseline.
        storage: Directory storing `pytest-benchmark` baseline JSON snapshots.
    """

    save: Annotated[bool, Arg(short="-s")] = False
    update: Annotated[bool, Arg(short="-u")] = False
    fail_pct: Annotated[int, Arg(metavar="PCT")] = 15
    storage: Path = Path(".benchmarks")

    def __call__(self) -> dict[str, object]:
        """Execute `pytest-benchmark` serially with regression checks and optional docs update."""
        storage_dir = self.storage.resolve()
        storage_dir.mkdir(parents=True, exist_ok=True)

        cmd: list[str] = [
            sys.executable,
            "-m",
            "pytest",
            str(Path(__file__).resolve()),
            "-o",
            "addopts=-q --tb=short",
            "--benchmark-enable",
            "--benchmark-warmup=on",
            "--benchmark-warmup-iterations=50",
            "--benchmark-disable-gc",
            "--benchmark-min-time=0.0005",
            "--benchmark-max-time=0.15",
            "--benchmark-min-rounds=25",
            f"--benchmark-storage={storage_dir.as_uri()}",
        ]

        mode = "save"
        if self.save:
            for old in storage_dir.rglob("*_baseline.json"):
                old.unlink()
            cmd.append("--benchmark-save=baseline")
        else:
            baselines = sorted(storage_dir.rglob("*_baseline.json"))
            if baselines:
                baseline_id = baselines[-1].name.split("_", 1)[0]
                cmd.extend(
                    (
                        f"--benchmark-compare={baseline_id}",
                        f"--benchmark-compare-fail=median:{self.fail_pct}%",
                    )
                )
                mode = f"compare:{baseline_id} (median<={self.fail_pct}%)"
            else:
                cmd.append("--benchmark-save=baseline")
                mode = "bootstrap-save"

        with tempfile.TemporaryDirectory() as tmp_dir:
            json_out = Path(tmp_dir) / "bench.json"
            if self.update:
                cmd.append(f"--benchmark-json={json_out}")
            proc = subprocess.run(cmd, check=False)
            if proc.returncode != 0:
                raise CliError(f"Benchmark regression gate failed ({mode})", exit_code=proc.returncode)
            if self.update:
                report = BenchmarkSuite.report_from_json(json_out)
                rendered = BenchmarkSuite.render_markdown(report)
                DOCS_BENCHMARKS_PATH.parent.mkdir(parents=True, exist_ok=True)
                DOCS_BENCHMARKS_PATH.write_text(rendered, encoding="utf-8")
                StreamIO.write(f"Updated {DOCS_BENCHMARKS_PATH}")

        return {"cases": len(BenchmarkSuite.CASES), "mode": mode, "updated": self.update}


if __name__ == "__main__":
    Cli(prog="bench-clio", command=RunBenchmarks, enable_agent_flags=True).run()
