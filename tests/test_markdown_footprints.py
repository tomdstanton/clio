r"""Unit tests for `clio.markdown` (`MarkdownWriter`, `to_markdown`) and frozen/slotted dataclass footprint invariants."""

import sys
from dataclasses import FrozenInstanceError, dataclass
from pathlib import Path
from typing import Annotated, ClassVar, Literal

from clio.agent import AgentErrorSpec, AgentMessage, AgentResult
from clio.arg import Arg, ParameterSpec
from clio.cli import Cli, CliConfig, PackageMeta
from clio.color import BoxStyle, Colors, Style
from clio.command import Command, CommandGroup
from clio.docstr import CompiledSpecs, DataclassBinding
from clio.help import HelpFormatter
from clio.markdown import MarkdownWriter
from clio.parser import OptionBinding, ScanPlan, ScanResult
from clio.plan import CallPlan, CommandSpec
from clio.progress import ProgressConfig
from clio.runner import TargetSpec
from clio.spinner import SpinnerConfig


def test_markdown_writer_primitives_and_edge_cases() -> None:
    """Verify MarkdownWriter GFM block builders, escaping, and empty no-op guards."""
    assert MarkdownWriter.escape_cell(None) == ""
    assert MarkdownWriter.escape_cell("") == ""
    assert MarkdownWriter.escape_cell("\x1b[31ma|b\nc\x1b[0m") == r"a\|b c"

    writer = (
        MarkdownWriter()
        .frontmatter({})
        .frontmatter({"name": "demo", "description": "Line 1\nLine 2"})
        .heading("Section", level=2)
        .paragraph(None)
        .paragraph("   ")
        .paragraph("Intro paragraph.")
        .bullets(["", "First item", "Second item"])
        .bullets([])
        .admonition("note", "Empty", ())
        .admonition("tip", "Fast Path", ("Zero sibling imports",))
        .raw(None)
        .raw("   ")
        .raw("> Blockquote")
        .table(("A", "B"), ())
        .table(
            ("Col A", "Col B"),
            [("x|y\nz", "42")],
            title="Metrics",
            alignments=("left", "right"),
            escape_cells=True,
        )
        .positional_table(())
        .option_table(())
        .command_table(())
        .rule()
    )
    rendered = str(writer)
    assert rendered == writer.render()
    assert rendered.startswith("---\nname: demo\ndescription: Line 1 Line 2\n---")
    assert "## Section" in rendered
    assert "- First item\n- Second item" in rendered
    assert '!!! tip "Fast Path"\n    Zero sibling imports' in rendered
    assert '!!! note "Empty"' not in rendered
    assert "> Blockquote" in rendered
    assert "**Metrics**\n\n| Col A | Col B |\n| :--- | ---: |\n| x\\|y z | 42 |" in rendered
    assert rendered.endswith("\n\n---")


def test_zero_dependency_markdown_documentation_generation() -> None:
    """Verify Cli.to_markdown() renders full nested trees and grouped parameter tables."""

    class LeafCommand(Command):
        """Greet a user."""

        name = "leafcommand"

        def __call__(self, name: str = "world") -> None:
            print(name)

    class ParentBranch(CommandGroup):
        """Parent group."""

        name = "branch"
        subcommands = [LeafCommand]

    class BuildCommand(Command):
        """Build project artifacts.

        Args:
            target: Target build directory.
            mode: Optimization profile.
            verbose: Print detailed logs.
        """

        name = "build"
        aliases = ["b"]

        def __call__(
            self,
            target: Annotated[Path, Arg(group="Target")],
            mode: Annotated[Literal["debug", "release"], Arg(short="-m", group="Profile")] = "release",
            verbose: Annotated[bool, Arg(short="-v")] = False,
        ) -> None:
            pass

    cli = Cli(
        prog="forge",
        description="Build automation toolkit.",
        version="1.2.3",
        epilog="Visit docs for examples.",
        commands=[BuildCommand, ParentBranch],
    )
    md = cli.to_markdown()
    assert "# `forge`" in md
    assert "`v1.2.3`" in md
    assert "Build automation toolkit." in md
    assert "| [`build`](#forge-build) | `b` | Build project artifacts. |" in md
    assert "## `forge build`" in md
    assert "**Target**" in md and "**Profile**" in md and "**Options**" in md
    assert "`-m`, `--mode`" in md
    assert "### `forge branch leafcommand`" in md
    assert "Visit docs for examples." in md

    def mixed_group_fn(
        endpoint: Annotated[str, Arg(group="Connection")],
        timeout: Annotated[float, Arg(short="-t", group="Connection")] = 5.0,
    ) -> None:
        """Test mixed positional and option group in Markdown."""

    md_mixed = Cli(prog="mix", command=mixed_group_fn).to_markdown()
    assert "**Connection**" in md_mixed
    assert "| Parameter | Type / Choices | Default | Description |" in md_mixed


def test_all_specs_are_frozen_and_slotted() -> None:
    """Verify all 20 public clio specification dataclasses are frozen and slotted, and Cli uses __slots__."""

    @dataclass(frozen=True, slots=True)
    class SampleCfg:
        name: ClassVar[str] = "cfg"
        host: str = "localhost"

    agent_msg = AgentMessage(level="stdout", text="ok")
    agent_err = AgentErrorSpec(message="bad flag", exit_code=2, suggestions=("--workers",))
    agent_res = AgentResult(ok=True, command="deploy", result={"ok": True}, messages=(agent_msg,))
    arg_meta = Arg(short="-w", help="Workers.", metavar="N")
    param_spec = ParameterSpec(
        name="workers",
        annotation=int,
        default=4,
        docstring="Workers.",
        is_optional=True,
        arg_meta=arg_meta,
    )
    opt_binding = OptionBinding(spec=param_spec, implicit_bool=None)
    scan_plan = ScanPlan.compile((param_spec,))
    scan_result = ScanResult(values={"workers": 8})
    help_fmt = HelpFormatter()
    dc_binding = DataclassBinding(
        param_name="config",
        dc_cls=SampleCfg,
        field_map=(("host", "host"),),
        is_positional_only=False,
    )
    compiled_specs = CompiledSpecs(specs=(param_spec,), kw_params=("workers",), dc_bindings=(dc_binding,))
    call_plan = CallPlan(
        has_custom_call=True,
        is_async=False,
        pos_params=(),
        kw_params=("workers",),
        dc_bindings=(dc_binding,),
        self_dc_binding=None,
        has_var_kw=False,
        consumed_names=frozenset({"workers"}),
        simple_kw_names=("workers",),
    )
    cmd_spec = CommandSpec(
        name="deploy",
        aliases=(),
        description="Deploy.",
        help_text="Deploy.",
        specs=(param_spec,),
        call_plan=call_plan,
        scan_plan=scan_plan,
    )
    pkg_meta = PackageMeta(name="clio", version="0.1.0", summary="CLI framework.", urls={})
    cli_cfg = CliConfig(prog="clio", version="0.1.0", formatter=help_fmt, package_meta=pkg_meta)

    instances: tuple[tuple[object, str], ...] = (
        (agent_msg, "clio.agent"),
        (agent_err, "clio.agent"),
        (agent_res, "clio.agent"),
        (arg_meta, "clio.arg"),
        (param_spec, "clio.arg"),
        (dc_binding, "clio.docstr"),
        (compiled_specs, "clio.docstr"),
        (opt_binding, "clio.parser"),
        (scan_plan, "clio.parser"),
        (scan_result, "clio.parser"),
        (help_fmt, "clio.help"),
        (call_plan, "clio.plan"),
        (cmd_spec, "clio.plan"),
        (pkg_meta, "clio.cli"),
        (cli_cfg, "clio.cli"),
        (ProgressConfig(), "clio.progress"),
        (SpinnerConfig(), "clio.spinner"),
        (TargetSpec.parse("path/to/script.py:my_fn"), "clio.runner"),
        (BoxStyle.ROUNDED, "clio.color"),
        (Style(fg=Colors.BRIGHT_CYAN, bold=True), "clio.color"),
    )

    assert len(instances) == 20
    assert not hasattr(Cli(prog="slotcheck"), "__dict__")
    for instance, expected_mod in instances:
        cls = type(instance)
        assert cls.__module__ == expected_mod
        slots: tuple[str, ...] = getattr(cls, "__slots__", ())
        assert slots and not hasattr(instance, "__dict__"), f"{cls.__name__} must use slots=True"
        is_frozen = False
        try:
            setattr(instance, slots[0], None)
        except FrozenInstanceError:
            is_frozen = True
        assert is_frozen, f"{cls.__name__} must use frozen=True"
        assert sys.getsizeof(instance) <= 176, f"{cls.__name__} shallow size unexpectedly large"
