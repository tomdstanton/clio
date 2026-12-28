r"""Unit tests for `clio.arg` and `clio.docstr` (`Arg`, `ParameterSpec`, PEP 649/695, and smart dataclass flattening)."""

import enum
import inspect
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Annotated, Any, Literal

import pytest

from clio.arg import Arg, ParameterSpec
from clio.cli import Cli
from clio.color import Colors
from clio.command import Command
from clio.docstr import DocstringParser

if TYPE_CHECKING:

    class UnresolvedFutureType:
        """Type defined only during static type checking to test runtime PEP 649 ForwardRef handling."""


type WorkerCount = Annotated[int, Arg(short="-w", metavar="N", env="PEP695_WORKERS")]
type OutputFormat = Literal["json", "tsv", "parquet"]
type TaggedValues[T] = Annotated[list[T], Arg(short="-t", help="Tagged items")]


def _reflow(text: str) -> str:
    return " ".join(Colors.strip_ansi(text).replace("│", " ").split())


def test_docstring_parser_google_and_numpy_mro_extraction() -> None:
    class BaseWorker:
        """Base worker summary.

        Args:
            source (str): Input source path
                with multiline continuation.
            threads (int): Thread pool size.
        """

        def __init__(self, source: str, threads: int = 4) -> None:
            pass

    class DerivedWorker(BaseWorker):
        """Derived worker summary.

        Parameters
        ----------
        threads : int
            Overridden thread count description.
        batch_size : int, optional
            Number of items per batch.

        Returns
        -------
        None
        """

        def __init__(self, source: str, threads: int = 8, batch_size: int = 32) -> None:
            super().__init__(source, threads=threads)

    desc, help_text = DocstringParser.parse_description(DerivedWorker)
    assert help_text == "Derived worker summary." and desc == "Derived worker summary."
    assert "Parameters" not in desc

    params = DocstringParser.parse_parameters(DerivedWorker)
    assert params["source"] == "Input source path with multiline continuation."
    assert params["threads"] == "Overridden thread count description."
    assert params["batch_size"] == "Number of items per batch."

    specs = DocstringParser.compile_callable(
        DerivedWorker.__init__, owner=DerivedWorker, doc_source=DerivedWorker
    ).specs
    assert [s.name for s in specs] == ["source", "threads", "batch_size"]
    assert specs[0].is_optional is False and specs[1].default == 8 and specs[1].is_optional is True


def test_parameter_spec_coercion_merge_and_schema() -> None:
    assert ParameterSpec.parse_bool("yes") is True
    assert ParameterSpec.parse_bool("off") is False
    with pytest.raises(ValueError, match="invalid boolean value"):
        ParameterSpec.parse_bool("maybe")

    class ColorEnum(enum.Enum):
        RED = "red"
        BLUE = "blue"

    a1 = Arg(short="-a", help="first", group="Network")
    a2 = Arg(short=("-a", "--alpha"), metavar="A", choices=("x", "y"), env="ENV_A", positional=False)
    merged = a1.merge(a2)
    assert merged.short_flags == ("-a", "--alpha")
    assert merged.metavar == "A" and merged.group == "Network" and merged.env == "ENV_A"

    assert ParameterSpec(name="untyped", annotation=inspect.Parameter.empty).type_label == "str"
    p_bool = ParameterSpec(name="flag", annotation=bool, default=False)
    assert p_bool.coerce_value("true") is True and p_bool.coerce_value("1") is True
    assert p_bool.coerce_value(None) is None

    assert ParameterSpec(name="nums", annotation=list[int]).coerce_value("1, 2, 3") == [1, 2, 3]
    p_list_lit = ParameterSpec(name="modes", annotation=list[Literal["a", "b"]])
    assert p_list_lit.coerce_value("a,b") == ["a", "b"]
    with pytest.raises(ValueError, match="Invalid choice"):
        p_list_lit.coerce_value(["a", "c"])

    assert ParameterSpec(name="tup", annotation=tuple[int, ...]).coerce_value([1, "2"]) == (1, 2)
    p_pair = ParameterSpec(name="pair", annotation=tuple[int, str])
    assert p_pair.coerce_value("7,ok") == (7, "ok")
    with pytest.raises(ValueError, match="Expected 2 values"):
        p_pair.coerce_value(["7"])

    assert ParameterSpec(name="st", annotation=set[str]).coerce_value("x,y") == {"x", "y"}
    p_lit = ParameterSpec(name="lit", annotation=Literal[1, 2])
    assert p_lit.coerce_value("2") == 2
    with pytest.raises(ValueError, match="Invalid choice"):
        p_lit.coerce_value("9")

    assert ParameterSpec._annotation_to_json_schema(int | str) == {"anyOf": [{"type": "integer"}, {"type": "string"}]}
    assert ParameterSpec._annotation_to_json_schema(dict[str, int]) == {"type": "object"}
    assert ParameterSpec._annotation_to_json_schema(float) == {"type": "number"}
    assert ParameterSpec._annotation_to_json_schema(ColorEnum) == {"type": "string", "enum": ["red", "blue"]}
    assert ParameterSpec._annotation_to_json_schema(tuple[int, str])["prefixItems"] == [
        {"type": "integer"},
        {"type": "string"},
    ]
    DocstringParser.clear_cache()


def test_pep649_lazy_annotate_and_pep695_aliases(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.setenv("PEP695_WORKERS", "12")
    monkeypatch.setenv("CLIO_TEST_TOKEN", "secret-token-42")
    annotate_evals = 0

    def _track() -> type[int]:
        nonlocal annotate_evals
        annotate_evals += 1
        return int

    class TrackedCmd(Command):
        """Command whose PEP 649 __annotate__ tracks evaluation count."""

        name = "tracked"
        aliases = ["tr"]

        def __call__(self, value: _track()) -> int:  # ty: ignore[invalid-type-form]
            return value + 1

    class SafeCmd(Command):
        """Safe sibling command."""

        name = "safe"

        def __call__(self, count: int = 1) -> int:
            return count * 2

    lazy_cli = Cli(prog="lazytool", commands=[TrackedCmd, SafeCmd])
    assert annotate_evals == 0
    assert "Command whose PEP 649 __annotate__ tracks evaluation count." in _reflow(lazy_cli.format_help())
    assert lazy_cli(["safe", "--count", "4"]) == 8 and annotate_evals == 0
    assert lazy_cli(["tracked", "10"]) == 11 and annotate_evals == 1
    assert lazy_cli(["tr", "20"]) == 21 and annotate_evals == 1

    captured: dict[str, Any] = {}
    type OptionalPair[T] = tuple[T, T] | None

    class PipelineCmd(Command):
        """Run pipeline with PEP 695 aliases and forward refs.

        Args:
            workers: Docstring fallback description for workers.
        """

        name = "pipe"

        def __call__(
            self,
            stage: Annotated[LaterStageConfig, "Deferred stage config"],
            host: Annotated[str, Arg(positional=True, metavar="HOST"), "Bind hostname"] = "127.0.0.1",
            workers: WorkerCount = 4,
            fmt: OutputFormat = "json",
            tags: TaggedValues[int] = [],  # noqa: B006
            bounds: OptionalPair[float] = None,
            level: LaterLevelEnum | None = None,
            token: Annotated[str, Arg(short="-k", env="CLIO_TEST_TOKEN", help="Auth token")] = "",
            context: UnresolvedFutureType | None = None,
        ) -> None:
            captured.update(
                stage=stage,
                host=host,
                workers=workers,
                fmt=fmt,
                tags=tags,
                bounds=bounds,
                level=level,
                token=token,
                context=context,
            )

    @dataclass(frozen=True, slots=True)
    class LaterStageConfig:
        batch_size: int = 64

    class LaterLevelEnum(enum.Enum):
        LOW = "low"
        HIGH = "high"

    cli = Cli(prog="srv", commands=[PipelineCmd])
    cli(
        [
            "pipe",
            "--fmt",
            "parquet",
            "-t",
            "10",
            "20",
            "--bounds",
            "-1.5",
            "2.5",
            "--level",
            "high",
            "--batch-size",
            "128",
        ]
    )
    assert captured == {
        "stage": LaterStageConfig(batch_size=128),
        "host": "127.0.0.1",
        "workers": 12,
        "fmt": "parquet",
        "tags": [10, 20],
        "bounds": (-1.5, 2.5),
        "level": LaterLevelEnum.HIGH,
        "token": "secret-token-42",
        "context": None,
    }
    cli(["pipe", "0.0.0.0", "-w=32", "-k", "override"])
    assert captured["host"] == "0.0.0.0" and captured["workers"] == 32 and captured["token"] == "override"
    pipe_props = cli.to_json_schema()["commands"]["pipe"]["properties"]
    assert pipe_props["fmt"]["enum"] == ["json", "tsv", "parquet"]
    assert pipe_props["tags"]["items"] == {"type": "integer"}
    assert pipe_props["level"]["enum"] == ["low", "high"]
    md = cli.to_markdown()
    assert "`-w`, `--workers`" in md and "[env: PEP695_WORKERS]" in md and "Bind hostname" in md


def test_arg_parser_and_smart_dataclass_flattening() -> None:
    class OpaqueMatrix:
        def __init__(self, rows: int, cols: int) -> None:
            self.rows = rows
            self.cols = cols

        def area(self) -> int:
            return self.rows * self.cols

    @dataclass(frozen=True, slots=True)
    class PairPoint:
        x: int
        y: int

        @classmethod
        def parse(cls, raw: str) -> PairPoint:
            a, b = raw.split(":", 1)
            return cls(int(a), int(b))

    @dataclass(frozen=True, slots=True)
    class NonCliContainer:
        """All fields are non-CLI opaque containers; must NOT flatten into flags."""

        matrix: OpaqueMatrix = field(default_factory=lambda: OpaqueMatrix(1, 1))

    @dataclass(frozen=True, slots=True)
    class ConfigWithOptionalOpaque:
        """CLI-coercible options plus an optional opaque field; flattens coercible fields only."""

        lr: float = 0.01
        extra: OpaqueMatrix | None = None

    assert DocstringParser.is_flattenable_dataclass(PairPoint) is True
    assert DocstringParser.is_flattenable_dataclass(NonCliContainer) is False
    assert DocstringParser.is_flattenable_dataclass(ConfigWithOptionalOpaque) is True

    default_cfg = ConfigWithOptionalOpaque(lr=0.25)

    def run_custom(
        pt: Annotated[PairPoint, Arg(parser=PairPoint.parse, help="x:y pair")],
        box: Annotated[NonCliContainer, Arg(parser=lambda s: NonCliContainer(OpaqueMatrix(int(s), int(s))))],
        cfg: ConfigWithOptionalOpaque = default_cfg,
    ) -> tuple[PairPoint, int, float]:
        """Exercise Arg(parser=...) bypassing flattening and default_instance preservation."""
        return (pt, box.matrix.rows, cfg.lr)

    specs = DocstringParser.compile_callable(run_custom).specs
    assert [s.name for s in specs] == ["pt", "box", "lr"]
    assert specs[2].default == 0.25

    app = Cli(prog="custom", command=run_custom)
    assert app(["3:4", "5"]) == (PairPoint(3, 4), 5, 0.25)
    assert app(["1:2", "9", "--lr", "0.5"]) == (PairPoint(1, 2), 9, 0.5)


def test_block_tty_arg_merge_schema_and_optional_dash_positionals() -> None:
    assert Arg(block_tty="stdin").merge(Arg(short="-i")).block_tty == "stdin"
    assert Arg(block_tty="stdin").merge(Arg(block_tty="stdout")).block_tty == "stdout"
    dash = Path("-")

    def compact(
        inp: Annotated[Path, Arg(positional=True, block_tty="stdin")] = dash,
    ) -> Path:
        return inp

    def search(
        database: Path,
        inputs: Annotated[tuple[Path, ...] | list[Path], Arg(positional=True, block_tty="stdin")] = (dash,),
    ) -> tuple[Path, tuple[Path, ...] | list[Path]]:
        return (database, inputs)

    compact_cli = Cli(prog="pipe", commands=[compact, search])
    search_schema = compact_cli.to_json_schema()["commands"]["search"]["properties"]["inputs"]
    assert search_schema["type"] == "array" and search_schema["x-clio-block-tty"] == "stdin"

    assert compact_cli(["compact"]) == Path("-")
    assert compact_cli(["compact", "-"]) == Path("-")
    assert compact_cli(["compact", "in.bacz"]) == Path("in.bacz")
    assert compact_cli(["search", "db.bacz"]) == (Path("db.bacz"), (Path("-"),))
    assert compact_cli(["search", "db.bacz", "-"]) == (Path("db.bacz"), (Path("-"),))
    assert compact_cli(["search", "db.bacz", "a.bacz", "b.bacz"]) == (
        Path("db.bacz"),
        (Path("a.bacz"), Path("b.bacz")),
    )
