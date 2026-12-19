r"""`pytest-benchmark` regression suite, footprint audit, and `docs/assets/benchmarks/` exporter for `clio`."""

import dataclasses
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
from clio.parser import CliError, OptionBinding, ScanPlan, ScanResult
from clio.plan import CallPlan, CommandSpec, DataclassBinding
from clio.runner import TargetSpec
from clio.spinner import SpinnerConfig


@dataclass(frozen=True, slots=True)
class BenchmarkCase:
    """Immutable specification of a single `pytest-benchmark` micro-benchmark."""

    case_id: str
    name: str
    short_label: str
    category: str
    description: str
    max_median_us: float


@dataclass(frozen=True, slots=True)
class ArchitectureFootprint:
    """Memory and immutability audit entry for a frozen slotted clio dataclass."""

    struct_name: str
    module_name: str
    role: str
    size_bytes: int
    unslotted_size_bytes: int
    is_frozen: bool
    has_slots: bool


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
    """Canonical registry of `clio` benchmarks, footprint audits, and docs asset exporting."""

    ASSETS_DIR: ClassVar[Path] = Path(__file__).resolve().parents[1] / "docs" / "assets" / "benchmarks"
    CASES: ClassVar[tuple[BenchmarkCase, ...]] = (
        BenchmarkCase(
            case_id="cmd_subclass_def",
            name="Command Subclass Definition",
            short_label="Command Subclass Def",
            category="Compile",
            description="Define a `Command` subclass with deferred type annotations.",
            max_median_us=100.0,
        ),
        BenchmarkCase(
            case_id="spec_compile_cold",
            name="Cold CommandSpec Compilation",
            short_label="Cold CommandSpec Compile",
            category="Compile",
            description="Single-pass cold introspection (annotations + `ScanPlan.compile` + `CallPlan.compile`).",
            max_median_us=750.0,
        ),
        BenchmarkCase(
            case_id="cmd_init_warm",
            name="Warm Command Instantiation",
            short_label="Warm Command Init",
            category="Runtime",
            description="Instantiate a `Command` subclass when `CommandSpec` is already cached on the class.",
            max_median_us=25.0,
        ),
        BenchmarkCase(
            case_id="dataclass_binding_compile",
            name="DataclassCommand Spec Compilation",
            short_label="DataclassCommand Compile",
            category="Compile",
            description="Wrap a `@dataclass(frozen=True, slots=True)` via `Command.from_dataclass()` with cached `DocstringSpec`.",
            max_median_us=400.0,
        ),
        BenchmarkCase(
            case_id="cli_build_tree",
            name="Lazy CLI Route Indexing",
            short_label="Lazy CLI Route Index",
            category="Build",
            description="Construct `Cli` and lazily index `Command`, `CommandGroup`, and `@dataclass` routes without inspecting unused commands.",
            max_median_us=100.0,
        ),
        BenchmarkCase(
            case_id="cli_run_dispatch",
            name="ScanPlan Parse & CallPlan Dispatch",
            short_label="ScanPlan + CallPlan Run",
            category="Runtime",
            description="End-to-end `cli.run([...])` native `ScanPlan.parse()` and fast-path `CallPlan.invoke()` dispatch.",
            max_median_us=150.0,
        ),
        BenchmarkCase(
            case_id="cli_run_dataclass",
            name="Frozen @dataclass CLI Hydration",
            short_label="Frozen @dataclass Run",
            category="Runtime",
            description="End-to-end `cli.run([...])` building a `@dataclass(frozen=True, slots=True)` command payload.",
            max_median_us=150.0,
        ),
        BenchmarkCase(
            case_id="recursive_dataclass_unpack",
            name="Recursive @dataclass Unpacking",
            short_label="Recursive @dataclass Run",
            category="Runtime",
            description="End-to-end `cli.run([...])` building nested `@dataclass` parameters with auto-prefixing and optional `| None` activation.",
            max_median_us=250.0,
        ),
        BenchmarkCase(
            case_id="stream_io_json_encode",
            name="Binary UTF-8 StreamIO JSON Emit",
            short_label="Binary StreamIO JSON",
            category="Agent I/O",
            description="Single-pass C `JSONEncoder` serialization of `AgentResult` (`@dataclass` + UTF-8 + captured TSV) to `io.BytesIO`.",
            max_median_us=250.0,
        ),
        BenchmarkCase(
            case_id="color_style_render",
            name="Style Composition & ANSI Helpers",
            short_label="Style & ANSI Helpers",
            category="Runtime",
            description="Compose frozen `Style` objects, format text, and compute `Colors.visible_len()`.",
            max_median_us=25.0,
        ),
        BenchmarkCase(
            case_id="cli_to_markdown",
            name="Zero-Dependency Markdown Generation",
            short_label="Markdown Docs Render",
            category="Docs",
            description="Render complete CLI reference documentation via `cli.to_markdown()`.",
            max_median_us=600.0,
        ),
        BenchmarkCase(
            case_id="cli_format_help_boxed",
            name="Boxed Multi-Column ANSI Help",
            short_label="Boxed Multi-Column Help",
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
        benchmark.extra_info["short_label"] = case.short_label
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
        unslotted_size_cache: dict[int, int] = {}
        for instance, mod_name, role in entries:
            cls = type(instance)
            slots: tuple[str, ...] = getattr(cls, "__slots__", ())
            has_slots = bool(slots) and not hasattr(instance, "__dict__")
            is_frozen = False
            try:
                setattr(instance, slots[0], None)
            except FrozenInstanceError:
                is_frozen = True

            n_fields = len(slots)
            if n_fields not in unslotted_size_cache:
                probe_cls = dataclasses.make_dataclass(
                    f"_UnslottedProbe{n_fields}",
                    [(f"f{i}", object) for i in range(n_fields)],
                )
                probe_inst = probe_cls(*(None,) * n_fields)
                unslotted_size_cache[n_fields] = sys.getsizeof(probe_inst) + sys.getsizeof(probe_inst.__dict__)

            footprints.append(
                ArchitectureFootprint(
                    struct_name=cls.__name__,
                    module_name=mod_name,
                    role=role,
                    size_bytes=sys.getsizeof(instance),
                    unslotted_size_bytes=unslotted_size_cache[n_fields],
                    is_frozen=is_frozen,
                    has_slots=has_slots,
                )
            )
        return tuple(footprints)

    @classmethod
    def export_assets(cls, json_path: Path, assets_dir: Path | None = None) -> Path:
        """Write committed `pytest_benchmark.json` and `summary.json` files for Zensical `xy` charts."""
        out_dir = cls.ASSETS_DIR if assets_dir is None else assets_dir
        out_dir.mkdir(parents=True, exist_ok=True)

        bench_payload = json.loads(json_path.read_text(encoding="utf-8"))
        (out_dir / "pytest_benchmark.json").write_text(
            json.dumps(bench_payload, indent=2) + "\n",
            encoding="utf-8",
        )

        summary_payload = {
            "python_version": f"Python {platform.python_version()} ({platform.python_implementation()})",
            "platform": f"{platform.system()} {platform.release()} ({platform.machine()})",
            "cases": [dataclasses.asdict(case) for case in cls.CASES],
            "footprints": [dataclasses.asdict(fp) for fp in cls.collect_architecture_footprints()],
        }
        (out_dir / "summary.json").write_text(
            json.dumps(summary_payload, indent=2) + "\n",
            encoding="utf-8",
        )
        return out_dir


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
    """Run `clio` `pytest-benchmark` regression gate and optionally export `docs/assets/benchmarks/` JSON files.

    Args:
        save: Record and overwrite the baseline in `storage` without comparing against prior baselines.
        update: Export fresh `pytest_benchmark.json` and `summary.json` into `docs/assets/benchmarks/`.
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
                out_dir = BenchmarkSuite.export_assets(json_out)
                StreamIO.write(f"Updated benchmark assets in {out_dir}")

        return {"cases": len(BenchmarkSuite.CASES), "mode": mode, "updated": self.update}


if __name__ == "__main__":
    Cli(prog="bench-clio", command=RunBenchmarks, enable_agent_flags=True).run()
