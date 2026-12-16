r"""Unit tests for `clio.parser` (`ScanPlan`, `ParseError`) and `clio.help` (`HelpFormatter` boxed/unboxed)."""

import enum
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest

from clio.arg import Arg
from clio.cli import Cli
from clio.color import Colors
from clio.command import Command, CommandGroup
from clio.help import HelpFormatter
from clio.parser import OptionBinding, ParseError, ScanResult


class _LeafCmd(Command):
    """Execute a leaf action."""

    name = "leafcommand"
    aliases = ["lf"]

    def __call__(self, name: Annotated[str, Arg(short="-n")] = "world") -> str:
        return f"Hello, {name}!"


class _BranchGroup(CommandGroup):
    """Group of nested subcommands."""

    name = "branch"
    subcommands = [_LeafCmd]


def test_help_formatter_synopsis_sections_and_fuzzy_errors(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    cli = Cli(
        prog="mytool",
        description="Top level tool",
        epilog="Footer note.",
        version="1.2.3",
        formatter=HelpFormatter(max_width=80, col_width=26),
        commands=[_LeafCmd],
    )
    help_output = cli.format_help()
    assert "usage: mytool [options] [subcommand]" in help_output
    assert "Top level tool" in help_output
    assert "╭─ 🌎 Global options" in help_output
    assert "╭─ 💬 Commands" in help_output
    assert "leafcommand (lf)" in help_output
    assert "Footer note." in help_output

    with pytest.raises(SystemExit) as exc_info:
        cli.run(["leafcomman"])
    assert exc_info.value.code == 2
    stderr = capsys.readouterr().err
    assert "╭─ Error" in stderr
    assert "argument command: invalid choice: 'leafcomman'" in stderr
    assert "💡 Did you mean 'leafcommand'?" in stderr


def test_native_scanner_strict_semantics_tuples_negatives_and_bool_overrides(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.setenv("FORCE_CACHE_ENV", "true")

    class Priority(enum.Enum):
        LOW = 1
        HIGH = 2

    class ComputeCmd(Command):
        """Run numeric and tuple parsing checks."""

        name = "compute"

        def __call__(
            self,
            label: str,
            offset: Annotated[float, Arg(positional=True)] = 0.0,
            *,
            delta: float = 0.0,
            coords: tuple[float, float] = (0.0, 0.0),
            endpoint: tuple[str, int] = ("localhost", 8080),
            nums: Annotated[list[int], Arg(short="-n")] = [],  # noqa: B006
            cache: Annotated[bool, Arg(env="FORCE_CACHE_ENV")] = False,
            priority: Priority = Priority.LOW,
        ) -> dict[str, Any]:
            return {
                "label": label,
                "offset": offset,
                "delta": delta,
                "coords": coords,
                "endpoint": endpoint,
                "nums": nums,
                "cache": cache,
                "priority": priority,
            }

    cli = Cli(prog="calc", commands=[ComputeCmd])
    res = cli.run(
        [
            "compute",
            "--delta",
            "-9.5",
            "--coords",
            "-12.5",
            "-.25",
            "--endpoint",
            "db.local",
            "5432",
            "-n",
            "-1",
            "-2",
            "-n=3",
            "--no-cache",
            "--priority=HIGH",
            "--",
            "--dash-label",
            "-42.5",
        ]
    )
    assert res == {
        "label": "--dash-label",
        "offset": -42.5,
        "delta": -9.5,
        "coords": (-12.5, -0.25),
        "endpoint": ("db.local", 5432),
        "nums": [-1, -2, 3],
        "cache": False,
        "priority": Priority.HIGH,
    }
    assert cli.run(["compute", "plain", "-3.25"])["offset"] == -3.25
    assert cli.run(["compute", "item", "--cache=false"])["cache"] is False

    for bad, snippet in (
        (["compute", "item", "--no-cache=true"], "ignored explicit argument"),
        (["compute", "item", "--coords", "1.0"], "expected 2 arguments"),
        (["compute", "item", "-n5"], "Did you mean '-n'?"),
    ):
        with pytest.raises(SystemExit) as exc_info:
            cli.run(bad)
        assert exc_info.value.code == 2
        assert snippet in capsys.readouterr().err


def test_scanner_edge_cases_and_positional_tuples(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)

    class StageEnum(enum.Enum):
        DEV = "dev"
        PROD = "prod"

    class PositionalEdgesCmd(Command):
        """Exercise variadic + fixed-tuple positionals, env fallbacks, and long option wrapping.

        Args:
            sources: Source files list.
            pair: Fixed coordinate pair.
            very_long_descriptive_configuration_flag: Long help text designed to wrap across columns.
        """

        name = "posedges"

        def __call__(
            self,
            sources: list[str],
            pair: tuple[int, str],
            *,
            tags: set[str] = set(),  # noqa: B006
            stages: list[StageEnum] = [],  # noqa: B006
            flag_bool: Literal[True, False] = False,
            very_long_descriptive_configuration_flag: Annotated[str, Arg(env="LONG_CFG_ENV")] = "default",
            req_opt: list[int],
        ) -> dict[str, Any]:
            return {
                "sources": sources,
                "pair": pair,
                "tags": tags,
                "stages": stages,
                "flag_bool": flag_bool,
                "long_cfg": very_long_descriptive_configuration_flag,
                "req_opt": req_opt,
            }

    monkeypatch.setenv("LONG_CFG_ENV", "from-env")
    cmd = PositionalEdgesCmd()
    assert isinstance(cmd.get_scan_plan().flag_map["--stages"], OptionBinding)
    scan_res = cmd.get_scan_plan().parse(["f1", "7", "ok", "--req-opt", "1"], prog="posedges")
    assert isinstance(scan_res, ScanResult) and scan_res.values["pair"] == (7, "ok")
    assert ParseError("bad", usage="u", suggestions=("--x",), command_path="p").exit_code == 2

    help_str = cmd.format_help(prog_prefix="edge", formatter=HelpFormatter(max_width=65, col_width=24))
    assert "--very-long-descriptive-configuration-flag" in help_str
    assert "[env: LONG_CFG_ENV]" in " ".join(help_str.split())

    cli = Cli(prog="edge", commands=[PositionalEdgesCmd, _BranchGroup], enable_agent_flags=True)
    res = cli.run(
        ["posedges", "f1", "f2", "7", "ok", "--stages", "dev", "prod", "--flag-bool", "true", "--req-opt", "10", "20"]
    )
    assert res["sources"] == ["f1", "f2"] and res["pair"] == (7, "ok")
    assert res["stages"] == [StageEnum.DEV, StageEnum.PROD] and res["long_cfg"] == "from-env"

    for bad_args in (
        ["--unknown-root-flag"],
        ["--", "unknown_cmd"],
        ["branch", "--unknown-group-flag"],
        ["branch", "leafcomman"],
        ["posedges", "only_one", "--req-opt", "1"],
        ["posedges", "a", "7", "ok", "--req-opt"],
        ["posedges", "a", "7", "ok", "--req-opt="],
        ["posedges", "a", "7", "ok", "--req-opt", "1", "--stages", "invalid"],
    ):
        with pytest.raises(SystemExit) as exc_info:
            cli.run(bad_args)
        assert exc_info.value.code == 2
        capsys.readouterr()


def test_boxed_help_panels_arg_groups_and_auto_unboxing(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(Colors, "ENABLED", True)

    def deploy_cluster(
        bundle: Path,
        region: Annotated[str, Arg(group="Target")],
        host: Annotated[str, Arg(short="-H", group="Network")],
        port: Annotated[int, Arg(short="-p", env="APP_PORT", group="Network")] = 8443,
        token: Annotated[str, Arg(env="API_TOKEN", group="Auth", positional=False)] = "",
        mode: Literal["rolling", "canary"] = "rolling",
        dry_check: bool = False,
        labels: dict[str, str] = {},  # noqa: B006
        tags: list[int] = [],  # noqa: B006
        coords: tuple[float, float] = (0.0, 0.0),
    ) -> dict[str, Any]:
        """Deploy an artifact bundle to a remote cluster."""
        return {"bundle": str(bundle), "region": region, "host": host, "port": port, "mode": mode}

    app = Cli(
        prog="deployctl",
        version="2.0.0",
        command=deploy_cluster,
        formatter=HelpFormatter(max_width=88),
        enable_agent_flags=True,
    )
    boxed_help = Colors.strip_ansi(app.format_help())
    for expected in (
        "╭─ Positional arguments ",
        "╭─ Options ",
        "╭─ Target ",
        "╭─ Network ",
        "╭─ Auth ",
        "╭─ 🌎 Global options ",
        "╭─ 🤖 Agent options ",
        "{rolling|canary}",
        "KEY=VAL",
        "INT...",
        "FLOAT FLOAT",
    ):
        assert expected in boxed_help

    panel_lines = [ln for ln in app.format_help().splitlines() if Colors.strip_ansi(ln).startswith(("╭", "│", "╰"))]
    assert len(panel_lines) > 15 and len({Colors.display_width(ln) for ln in panel_lines}) == 1

    def mixed_group_fn(
        endpoint: Annotated[str, Arg(group="Connection")],
        timeout: Annotated[float, Arg(short="-t", group="Connection")] = 5.0,
    ) -> None:
        """Test mixed positional and option group."""

    md_deploy = app.to_markdown()
    assert "**Target**" in md_deploy and "**Network**" in md_deploy and "**Auth**" in md_deploy
    md_mixed = Cli(prog="mix", command=mixed_group_fn).to_markdown()
    assert "**Connection**" in md_mixed and "| Parameter | Type / Choices | Default | Description |" in md_mixed

    monkeypatch.setenv("CLIO_AGENT", "1")
    assert "╭─" not in Colors.strip_ansi(app.format_help())
    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    assert "╭─" not in Colors.strip_ansi(app.format_help())

    monkeypatch.setenv("TERM", "xterm-256color")
    unboxed_app = Cli(prog="deployctl", command=deploy_cluster, formatter=HelpFormatter(boxed=False, show_types=False))
    unboxed_help = Colors.strip_ansi(unboxed_app.format_help())
    assert "╭─" not in unboxed_help and "{rolling|canary}" not in unboxed_help

    with pytest.raises(SystemExit) as err_exc:
        unboxed_app.run(["bundle.tar", "us-east", "--hos", "api.internal"])
    assert err_exc.value.code == 2
    unboxed_err = Colors.strip_ansi(capsys.readouterr().err)
    assert "╭─ Error" not in unboxed_err and "Did you mean '--host'?" in unboxed_err
