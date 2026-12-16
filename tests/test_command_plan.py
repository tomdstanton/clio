r"""Unit tests for `clio.command` and `clio.plan` (commands, namespaces, fused dataclasses, and methods)."""

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from typing import Annotated, Any, Literal, Never, final

import pytest

from clio.agent import AgentResult
from clio.arg import Arg
from clio.cli import Cli, CliConfig
from clio.color import Colors
from clio.command import BaseCommand, Command, CommandGroup, FunctionCommand
from clio.docstr import DocstringSpec
from clio.parser import ScanPlan
from clio.plan import CallPlan, CommandSpec


@dataclass(frozen=True, slots=True)
class SharedBranchOpts:
    shared_flag: bool = False


class LeafCommand(Command):
    """Execute a leaf action.

    Detailed multiline description for the leaf command.
    """

    aliases = ["lf"]

    def __call__(self, name: Annotated[str, Arg(short="-n")] = "world") -> None:
        if self.cli is not None:
            self.cli.msg(f"Running leaf for {name}")
        print(f"Hello, {name}!")


class ParentBranchCommand(CommandGroup):
    """Group of nested subcommands."""

    name = "branch"
    subcommands = [LeafCommand]


def test_command_hierarchy_specs_and_abc_enforcement(capsys: pytest.CaptureFixture[str]) -> None:
    cmd = LeafCommand()
    assert cmd.name == "leafcommand" and cmd.help_text == "Execute a leaf action."
    spec = LeafCommand.get_spec()
    assert isinstance(spec, CommandSpec) and isinstance(spec.call_plan, CallPlan)
    assert isinstance(spec.scan_plan, ScanPlan) and isinstance(spec.docstring_spec, DocstringSpec)

    received: dict[str, Any] = {}

    class InspectLeaf(Command):
        """Inspect inherited flags."""

        name = "inspect"

        def __call__(self, shared: SharedBranchOpts) -> None:
            assert self.cli is not None
            received.update(verbose=self.cli.verbose, shared_flag=shared.shared_flag)

    class CustomBranch(CommandGroup):
        """Custom nested branch."""

        name = "branch"
        subcommands = [InspectLeaf]

    with Cli(prog="mytool") as app:
        app.add_command(CustomBranch)
        app.run(["branch", "inspect", "-V", "--shared-flag"])
    assert received == {"verbose": True, "shared_flag": True} and app.verbose is True

    cli = Cli(prog="mytool", commands=[ParentBranchCommand])
    assert isinstance(cli.config, CliConfig)
    cli.run(["branch", "lf", "-n", "stateless"])
    assert "Hello, stateless!" in capsys.readouterr().out

    with pytest.raises(SystemExit) as exc_info:
        cli.run(["branch"])
    assert exc_info.value.code == 2
    assert "branch_subcommand" in capsys.readouterr().err

    class IncompleteCommand(Command):
        """Missing __call__."""

    with pytest.raises(TypeError, match="abstract"):
        IncompleteCommand()  # ty: ignore[abstract-class-instantiation]
    with pytest.raises(TypeError, match="abstract"):
        BaseCommand()  # ty: ignore[abstract-class-instantiation]
    with pytest.raises(TypeError, match="abstract"):
        Cli(prog="bad", commands=[IncompleteCommand])


def test_dataclass_command_injection_self_dc_and_pos_only(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)
    executed: list[Any] = []

    @dataclass(frozen=True, slots=True)
    class TrainJob:
        """Train a model."""

        name: str = field(default="train", init=False)
        dataset: Path
        epochs: int = 5
        tags: list[str] = field(default_factory=list)

        def __call__(self) -> None:
            executed.append(self)

    @dataclass(frozen=True, slots=True)
    class OptimizerSpec:
        lr: float = 0.001
        weight_decay: float = 0.01

    class TuneCommand(Command):
        """Tune hyperparameters."""

        name = "tune"

        def __call__(self, dataset: Path, opt: OptimizerSpec, *, dry_run: bool = False) -> None:
            executed.append((dataset, opt, dry_run))

    @dataclass
    class SelfDataclassCmd(Command):
        """Command class that is itself a @dataclass."""

        name: str = field(default="selfdc", init=False)
        item: str
        retries: int = 2

        def __call__(self) -> tuple[str, int]:
            return (self.item, self.retries)

    cli = Cli(prog="mltool", commands=[TrainJob, TuneCommand, SelfDataclassCmd], enable_agent_flags=True)
    cli.run(["train", "data/train.parquet", "--epochs", "20", "--tags", "v1", "fast"])
    assert executed[0] == TrainJob(dataset=Path("data/train.parquet"), epochs=20, tags=["v1", "fast"])

    cli.run(["tune", "data/val.parquet", "--lr", "0.05", "--dry-run"])
    assert executed[1] == (Path("data/val.parquet"), OptimizerSpec(lr=0.05, weight_decay=0.01), True)

    handled: list[OptimizerSpec] = []
    cli.add_command(Command.from_dataclass(OptimizerSpec, handler=handled.append, name="opt"))
    cli.run(["opt", "--lr", "0.1", "--weight-decay", "0.0"])
    assert handled == [OptimizerSpec(lr=0.1, weight_decay=0.0)]

    assert cli.run(["selfdc", "alpha", "--retries", "5"]) == ("alpha", 5)
    dry_self = cli.run(["--dry-run", "selfdc", "beta"])
    assert isinstance(dry_self, AgentResult) and dry_self.arguments == {"item": "beta", "retries": 2}
    capsys.readouterr()

    with pytest.raises(TypeError, match="Expected a @dataclass"):
        Command.from_dataclass(int)
    with pytest.raises(TypeError, match="is not callable"):
        Command.from_dataclass(OptimizerSpec)
    with pytest.raises(TypeError, match="must either define '__call__'"):
        Cli(prog="bad", commands=[OptimizerSpec])
    with pytest.raises(TypeError, match="Expected a BaseCommand"):
        Cli(prog="bad", commands=[123])  # ty: ignore[invalid-argument-type]


def test_plain_functions_lazy_annotations_and_dry_run(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)

    @dataclass(frozen=True, slots=True)
    class StepParams:
        lr: float = 0.01
        batch_size: int = 32

    def run_step(cfg: StepParams, /, *, epochs: int = 3, tag: str = "exp", **extra: Any) -> dict[str, Any]:
        """Run synchronous optimization step."""
        return {"lr": cfg.lr, "batch_size": cfg.batch_size, "epochs": epochs, "tag": tag, "extra": extra}

    async def async_score(values: list[float], *, scale: float = 2.0) -> float:
        """Compute scaled sum asynchronously."""
        await asyncio.sleep(0)
        return sum(values) * scale

    broken_evals = 0

    def _raise_if_eval() -> type[int]:
        nonlocal broken_evals
        broken_evals += 1
        raise RuntimeError("must stay lazy")

    def broken_sibling(x: _raise_if_eval()) -> int:  # ty: ignore[invalid-type-form]
        return x

    cli = Cli(prog="fnapp", commands=[run_step, async_score, broken_sibling], enable_agent_flags=True)
    assert broken_evals == 0 and "run_step" in cli.format_help() and broken_evals == 0
    assert cli.run(["run-step", "--lr", "0.05", "--epochs", "5"])["lr"] == 0.05
    assert cli.run(["async-score", "1.5", "2.5", "--scale", "3.0"]) == 12.0
    assert asyncio.run(cli.run_async(["async_score", "2.0", "4.0"])) == 12.0

    dry = cli.run(["--dry-run", "run-step", "--lr", "0.1"])
    assert isinstance(dry, AgentResult) and dry.arguments["cfg"] == StepParams(lr=0.1, batch_size=32)
    capsys.readouterr()

    fn_cmd = Command.from_function(run_step)
    assert isinstance(fn_cmd, FunctionCommand)
    assert fn_cmd._invoke_values({"lr": 0.3, "extra_k": 9})["extra"] == {"extra_k": 9}
    assert fn_cmd.resolve_arguments({"lr": 0.3, "extra_k": 9})["extra_k"] == 9
    assert fn_cmd(StepParams(lr=0.2, batch_size=8), epochs=1)["lr"] == 0.2
    with pytest.raises(TypeError):
        Command.from_function(StepParams)
    assert ParentBranchCommand()._is_executable() is False


def test_class_native_dispatch_namespace_fused_dataclass_and_bound_method(
    capsys: pytest.CaptureFixture[str],
) -> None:
    @final
    class MathOps:
        """Static namespace of math helpers."""

        def __new__(cls, *_args: object, **_kwargs: object) -> Never:
            raise TypeError("MathOps cannot be instantiated.")

        @staticmethod
        def add(a: int, b: int = 1) -> int:
            """Add two integers."""
            return a + b

        @classmethod
        def scale(cls, val: float, *, factor: float = 2.0) -> float:
            """Scale a floating-point value."""
            return val * factor

    @dataclass(frozen=True, slots=True)
    class WindowScanner:
        """Configurable scanner with parameterized __call__ and overlapping optional override."""

        threshold: float = 0.5
        both_strands: bool = True

        def __call__(
            self,
            query: str,
            *,
            limit: int = 10,
            threshold: float | None = None,
            mode: Literal["fast", "exact"] = "fast",
        ) -> dict[str, Any]:
            eff_th = self.threshold if threshold is None else threshold
            return {
                "query": query,
                "limit": limit,
                "threshold": eff_th,
                "both_strands": self.both_strands,
                "mode": mode,
            }

        def score(self, text: str, *, boost: float = 1.0) -> float:
            """Score text using configured threshold."""
            return len(text) * self.threshold * boost

    assert BaseCommand.is_static_namespace(MathOps) is True
    assert BaseCommand.is_static_namespace(WindowScanner) is False

    app = Cli(prog="suite", commands=[MathOps, WindowScanner], enable_agent_flags=True)
    assert app.run(["mathops", "add", "3", "--b", "4"]) == 7
    assert app.run(["mathops", "scale", "2.5", "--factor", "4.0"]) == 10.0

    # Fused @dataclass + parameterized __call__ (with duplicate optional override deduplicated!)
    scan_res = app.run(["windowscanner", "motifA", "--threshold", "0.25", "--no-both-strands", "--limit", "5"])
    assert scan_res == {
        "query": "motifA",
        "limit": 5,
        "threshold": 0.25,
        "both_strands": False,
        "mode": "fast",
    }
    dry_scan = app.run(["windowscanner", "motifB", "--dry-run"])
    assert isinstance(dry_scan, AgentResult) and dry_scan.arguments["threshold"] == 0.5
    capsys.readouterr()

    # Fused unbound method Command.from_method(Cls, "score")
    score_cmd = Command.from_method(WindowScanner, "score")
    score_cli = Cli(prog="score", command=score_cmd)
    assert score_cli.run(["abcd", "--threshold", "0.5", "--boost", "3.0"]) == 6.0
