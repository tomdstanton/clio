r"""Unit tests for normalized CLI defaults, 4-column positional docs, docstring sections, and `examples` rendering."""

import datetime
import enum
import inspect
import ipaddress
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path
from typing import Annotated

import pytest

from clio.arg import Arg, ParameterSpec
from clio.cli import Cli
from clio.color import Colors
from clio.command import Command, CommandGroup
from clio.docstr import DocstringParser
from clio.help import HelpFormatter
from clio.markdown import MarkdownWriter
from clio.runner import Runner


class _CustomPath:
    def __init__(self, raw: str) -> None:
        self._raw = raw

    def __fspath__(self) -> str:
        return self._raw


class _ColorEnum(enum.Enum):
    RED = "crimson"
    CODE = 7


class _CustomObj:
    def __str__(self) -> str:
        return "custom-token"


def _spec(
    name: str, ann: object, default: object, *, optional: bool = True, positional: bool | None = None
) -> ParameterSpec:
    return ParameterSpec(
        name=name,
        annotation=ann,
        default=default,
        is_optional=optional,
        arg_meta=Arg(positional=positional) if positional is not None else None,
    )


def test_default_formatting_generalized_types_and_variadics() -> None:
    """Verify ParameterSpec default formatting unwraps PathLike, Enum, regex, bytes, scalars, and collections."""
    sample_uuid = uuid.UUID("12345678-1234-5678-1234-567812345678")
    cases: list[tuple[ParameterSpec, str, str | None]] = [
        (_spec("req", str, inspect.Parameter.empty, optional=False), "*required*", None),
        (_spec("opt_none", str | None, None), "`None`", None),
        (_spec("path", Path, Path("-")), "`'-'`", "-"),
        (_spec("pathlike", _CustomPath, _CustomPath("out.tsv")), "`'out.tsv'`", "out.tsv"),
        (_spec("enum_str", _ColorEnum, _ColorEnum.RED), "`'crimson'`", "crimson"),
        (_spec("enum_int", _ColorEnum, _ColorEnum.CODE), "`7`", "7"),
        (_spec("pattern", re.Pattern[str], re.compile(r"\d+")), r"`'\\d+'`", r"\d+"),
        (_spec("raw_bytes", bytes, b"hello"), "`'hello'`", "hello"),
        (_spec("raw_ba", bytearray, bytearray(b"\xff")), r"`b'\xff'`", r"b'\xff'"),
        (_spec("raw_mv", memoryview, memoryview(b"ok")), "`'ok'`", "ok"),
        (_spec("flag", bool, True), "`True`", "True"),
        (_spec("count", int, 42), "`42`", "42"),
        (_spec("ratio", float, 3.5), "`3.5`", "3.5"),
        (_spec("dec", Decimal, Decimal("1.25")), "`'1.25'`", "1.25"),
        (_spec("uid", uuid.UUID, sample_uuid), f"`'{sample_uuid}'`", str(sample_uuid)),
        (_spec("ip", ipaddress.IPv4Address, ipaddress.IPv4Address("127.0.0.1")), "`'127.0.0.1'`", "127.0.0.1"),
        (_spec("day", datetime.date, datetime.date(2026, 1, 2)), "`'2026-01-02'`", "2026-01-02"),
        (_spec("custom", _CustomObj, _CustomObj()), "`'custom-token'`", "custom-token"),
        (_spec("empty_tup", tuple[Path, ...], ()), "`None`", None),
        (_spec("empty_list", list[str], []), "`None`", None),
        (_spec("empty_set", set[str], set()), "`None`", None),
        (_spec("one_path", tuple[Path, ...], (Path("-"),)), "`'-'`", "-"),
        (_spec("many_paths", list[Path], [Path("a.fa"), Path("b.fa")]), "`'a.fa', 'b.fa'`", "a.fa, b.fa"),
        (_spec("seq_paths", Sequence[Path], (Path("x"), Path("y"))), "`'x', 'y'`", "x, y"),
        (_spec("sorted_set", frozenset[str], frozenset({"beta", "alpha"})), "`'alpha', 'beta'`", "alpha, beta"),
        (_spec("fixed_pair", tuple[str, int], ("localhost", 8080)), "`('localhost', 8080)`", "('localhost', 8080)"),
        (_spec("fixed_path_pair", tuple[Path, int], (Path("in.txt"), 2)), "`('in.txt', 2)`", "('in.txt', 2)"),
    ]
    for spec, expected_md, expected_help in cases:
        assert spec.format_markdown_default() == expected_md, f"md mismatch for {spec.name}"
        assert MarkdownWriter.spec_default(spec) == expected_md
        assert spec.format_help_default() == expected_help, f"help mismatch for {spec.name}"


def test_positional_four_column_markdown_and_optional_help_defaults(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify 4-column Markdown positional tables and optional positional [default: ...] in --help."""
    monkeypatch.setattr(Colors, "ENABLED", False)

    def pipe_cmd(
        source: Annotated[Path, Arg(help="Required input file.")],
        inputs: Annotated[tuple[Path, ...], Arg(positional=True, help="Extra stream inputs.")] = (Path("-"),),
        target: Annotated[str, Arg(positional=True, help="Optional target label.")] = "stdout",
        *,
        fmt: Annotated[str, Arg(short="-f", help="Required output format.")],
    ) -> None:
        """Stream and transform input files."""

    cli = Cli(prog="stream", command=pipe_cmd)
    md = cli.to_markdown()
    assert "| Argument | Type / Choices | Default | Description |" in md
    assert "| `source` | `pathlib.Path` | *required* | Required input file. |" in md
    assert "| `inputs` | `tuple[pathlib.Path, ...]` | `'-'` | Extra stream inputs. |" in md
    assert "| `target` | `str` | `'stdout'` | Optional target label. |" in md
    assert "PosixPath" not in md

    for boxed in (True, False):
        help_txt = Cli(prog="stream", command=pipe_cmd, formatter=HelpFormatter(boxed=boxed)).format_help()
        assert "[default: -]" in help_txt
        assert "[default: stdout]" in help_txt
        assert "PosixPath" not in help_txt
        pos_block = help_txt.split("Options")[0]
        assert "[required]" not in pos_block
        assert "[required]" in help_txt.split("Options")[1]


def test_docstring_section_parser_google_numpy_fences_and_precedence() -> None:
    """Verify Google/NumPy section extraction, fenced code-block safety, MRO precedence, and suppression."""
    DocstringParser.clear_cache()

    def google_fn(x: int = 1) -> int:
        return x

    google_fn.__doc__ = (
        "Run a streaming pipeline.\n\nArgs:\n    x: Batch size.\n\nNotes:\n    Input is read lazily.\n\n"
        "Tips:\n    Pipe directly from `gzip -dc`.\n\nImportant:\n    Requires UTF-8 input.\n\n"
        "Caution:\n    Overwrites existing output files.\n\nExamples:\n    ```bash\n"
        "    # Note: keep this colon inside the fence\n    Args:\n    mytool run input.tsv\n    ```\n\n"
        "See Also:\n    `mytool inspect` for schema checks.\n\nReferences:\n    RFC 8259.\n"
    )
    with pytest.raises(TypeError, match="cannot be instantiated"):
        DocstringParser()

    g_desc, _ = DocstringParser.parse_description(google_fn)
    g_sec = DocstringParser.parse_sections(google_fn)
    assert g_desc == "Run a streaming pipeline."
    assert g_sec["notes"] == "Input is read lazily."
    assert g_sec["tips"] == "Pipe directly from `gzip -dc`."
    assert g_sec["important"] == "Requires UTF-8 input."
    assert g_sec["warnings"] == "Overwrites existing output files."
    assert (
        "# Note: keep this colon inside the fence" in g_sec["examples"]
        and "Args:\nmytool run input.tsv" in g_sec["examples"]
    )
    assert g_sec["see_also"] == "`mytool inspect` for schema checks." and g_sec["references"] == "RFC 8259."

    def numpy_fn(x: int = 1) -> int:
        return x

    numpy_fn.__doc__ = (
        "NumPy documented command.\n\nParameters\n----------\nx : int\n    Input number.\n\n"
        "Notes\n-----\nUses deterministic ordering.\n\nWarnings\n--------\nExperimental flag.\n\n"
        "Examples\n--------\n~~~\nNotes:\nnp-tool 42\n~~~\n\nReferences\n----------\nKnuth TAOCP.\n"
    )
    np_desc, _ = DocstringParser.parse_description(numpy_fn)
    np_sec = DocstringParser.parse_sections(numpy_fn)
    assert np_desc == "NumPy documented command." and np_sec["notes"] == "Uses deterministic ordering."
    assert np_sec["warnings"] == "Experimental flag." and "Notes:\nnp-tool 42" in np_sec["examples"]
    assert np_sec["references"] == "Knuth TAOCP."

    class PrecedenceCmd(Command):
        def __call__(self) -> None:
            pass

    PrecedenceCmd.__doc__ = "Class summary.\n\nNotes:\n    Class note wins.\n\nExamples:\n    prec --fast\n"
    PrecedenceCmd.__call__.__doc__ = (
        "Call summary.\n\nNotes:\n    Call note ignored.\n\nWarnings:\n    Fallback warn.\n"
    )
    cmd_spec = PrecedenceCmd.get_spec()
    assert cmd_spec.sections["notes"] == "Class note wins."
    assert cmd_spec.sections["warnings"] == "Fallback warn."
    assert cmd_spec.examples == "prec --fast"

    assert DocstringParser.normalize_section_key("Caution:") == "warnings"
    assert DocstringParser.normalize_section_key("See-Also") == "see_also"
    assert DocstringParser.normalize_section_key("Unknown") is None
    assert DocstringParser.normalize_examples(None) == ""
    assert DocstringParser.normalize_examples(["  "]) == ""
    assert DocstringParser.normalize_examples(["cmd a", "cmd b"]) == "```bash\ncmd a\ncmd b\n```"

    merged = DocstringParser.merge_sections(
        {"Notes": "Base note", "Examples": "base cmd"},
        overrides={"Notes": "", "Tips": "New tip"},
        examples="",
    )
    assert dict(merged) == {"tips": "New tip"}


def test_first_class_examples_and_sections_rendering_and_suppression(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify first-class examples/sections across Cli, Command adapters, Markdown ordering, --help, and Runner."""
    monkeypatch.setattr(Colors, "ENABLED", False)

    class SearchCmd(Command):
        """Search indexed records."""

        name = "search"
        examples = ["# Search stdin", "mytool search -q term"]
        sections = {"notes": "Streams matches incrementally.", "see_also": "`mytool index`"}

        def __call__(self, query: Annotated[str, Arg(short="-q")] = "all") -> str:
            return query

    @dataclass
    class IndexJob:
        """Build a search index."""

        path: Path = Path(".")

        def __call__(self) -> str:
            return str(self.path)

    IndexJob.__doc__ = "Build a search index.\n\nNotes:\n    Creates an index file.\n"

    class Helpers:
        """Helper namespace."""

        @staticmethod
        def ping() -> str:
            """Ping endpoint."""
            return "pong"

    @dataclass
    class Worker:
        """Worker class."""

        prefix: str = "ok"

        def run(self, name: str = "job") -> str:
            """Run worker task."""
            return f"{self.prefix}:{name}"

    dc_cmd = Command.from_dataclass(IndexJob, examples=["mytool index data/"])
    fn_cmd = Command.from_function(lambda x=1: x, name="inc", sections={"tips": "Fast path."})
    ns_group = CommandGroup.from_namespace(
        Helpers, examples=["mytool helpers ping"], sections={"notes": "Static group."}
    )
    bm_cmd = Command.from_method(
        Worker, "run", examples=["mytool run --name alpha"], sections={"important": "Idempotent."}
    )
    assert "mytool index data/" in dc_cmd.to_markdown() and '!!! note "Notes"' in dc_cmd.to_markdown()
    assert '!!! tip "Tips"' in fn_cmd.to_markdown()
    assert '!!! note "Notes"' in ns_group.to_markdown() and "mytool helpers ping" in ns_group.to_markdown()
    assert '!!! important "Important"' in bm_cmd.to_markdown() and "mytool run --name alpha" in bm_cmd.to_markdown()

    cli = Cli(
        prog="mytool",
        description="Fast record toolkit.",
        epilog="See website for guides.",
        commands=[SearchCmd, dc_cmd],
        examples=["# Run a quick search", "mytool search -q hello"],
        sections={
            "notes": "Works over standard Unix pipes.",
            "warnings": "Alpha CLI surface.",
            "see_also": "Related tooling.",
            "references": "Internal spec v1.",
        },
    )
    assert cli.config.examples == "```bash\n# Run a quick search\nmytool search -q hello\n```"

    md = cli.to_markdown()
    markers = [
        "Fast record toolkit.",
        '!!! note "Notes"\n    Works over standard Unix pipes.',
        '!!! warning "Warnings"\n    Alpha CLI surface.',
        "```text\nusage: mytool",
        "**Commands**",
        "**Examples**\n\n```bash\n# Run a quick search\nmytool search -q hello\n```",
        "**See Also**\n\nRelated tooling.",
        "**References**\n\nInternal spec v1.",
        "## `mytool search`",
        "See website for guides.",
    ]
    positions = [md.index(m) for m in markers]
    assert positions == sorted(positions)
    assert '!!! note "Notes"\n    Streams matches incrementally.' in md[positions[8] :]

    for boxed in (True, False):
        fmt = HelpFormatter(boxed=boxed)
        help_root = Cli(
            prog="mytool",
            commands=[SearchCmd],
            examples="# Comment line\n```bash\nmytool search -q hi\n```",
            formatter=fmt,
        ).format_help()
        assert "📖 Examples" in help_root and "# Comment line" in help_root
        assert "mytool search -q hi" in help_root and "```" not in help_root
        sub_help = SearchCmd().format_help(prog_prefix="mytool", formatter=fmt)
        assert "📖 Examples" in sub_help and "mytool search -q term" in sub_help

    single_default = Cli(prog="s", command=SearchCmd)
    assert "mytool search -q term" in single_default.to_markdown() and "📖 Examples" in single_default.format_help()

    single_suppressed = Cli(prog="s", command=SearchCmd, examples="", sections={"notes": ""})
    sup_md = single_suppressed.to_markdown()
    assert "**Examples**" not in sup_md and '!!! note "Notes"' not in sup_md and "**See Also**" in sup_md
    assert "📖 Examples" not in single_suppressed.format_help()

    cmd_inst = SearchCmd()
    cmd_inst.examples = ""
    assert "examples" not in cmd_inst.resolved_sections()

    class SubCli(Cli):
        pass

    SubCli.__doc__ = "Subclassed app.\n\nNotes:\n    Inherited CLI note.\n"
    sub_cli = SubCli(prog="sub", command=SearchCmd)
    assert "Inherited CLI note." in sub_cli.to_markdown()

    # Runner examples panel + whole-module docstring section extraction
    runner_help = Runner.format_help(HelpFormatter(boxed=False))
    assert "📖 Examples" in runner_help and "clio path/to/script.py:my_fn" in runner_help

    mod_file = tmp_path / "mod_sections.py"
    mod_file.write_text(
        '"""Module tools.\n\nNotes:\n    Module-level note.\n\nExamples:\n    mod_sections ping\n"""\n\n'
        "def ping() -> str:\n    return 'pong'\n",
        encoding="utf-8",
    )
    mod_cli = Runner.build_cli(str(mod_file))
    mod_md = mod_cli.to_markdown()
    assert '!!! note "Notes"\n    Module-level note.' in mod_md
    assert "**Examples**\n\nmod_sections ping" in mod_md
