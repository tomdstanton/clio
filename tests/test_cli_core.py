r"""Unit tests for `clio.cli` (`Cli`, `PackageMeta`, single/hybrid routing, error trapping, and IO tracking)."""

import asyncio
import importlib.metadata
import io
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest

from clio.agent import AgentResult, StreamIO
from clio.arg import Arg
from clio.cli import Cli, PackageMeta
from clio.color import Colors
from clio.command import Command
from clio.parser import CliError, ScanPlan


class CustomDomainError(Exception):
    """Dummy domain exception for testing `catch_exceptions`."""


class SimpleLeaf(Command):
    """Run simple leaf."""

    name = "leaf"

    def __call__(self, name: str = "world") -> str:
        return f"hi {name}"


def test_version_flag_and_package_meta_emit_resolution(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cli_with_ver = Cli(prog="mytool", version="0.5.0", commands=[SimpleLeaf])
    with pytest.raises(SystemExit) as exc_info:
        cli_with_ver(["--version"])
    assert exc_info.value.code == 0 and "mytool 0.5.0" in capsys.readouterr().out

    cli_no_ver = Cli(prog="mytool", commands=[SimpleLeaf])
    with pytest.raises(SystemExit) as exc_info:
        cli_no_ver(["-v"])
    assert exc_info.value.code == 2
    capsys.readouterr()

    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    payload = PackageMeta.emit("pyclio")
    out = Colors.strip_ansi(capsys.readouterr().out)
    assert payload["name"] == "pyclio" and payload["version"] and payload["summary"]
    assert "╭─ pyclio v" in out and payload["summary"] in out

    monkeypatch.setenv("CLIO_AGENT", "1")
    PackageMeta.emit("pyclio")
    agent_out = Colors.strip_ansi(capsys.readouterr().out)
    assert "╭─" not in agent_out and agent_out.startswith("pyclio v")
    monkeypatch.delenv("CLIO_AGENT", raising=False)

    @dataclass(frozen=True, slots=True)
    class Info:
        """Display package metadata."""

        def __call__(self) -> dict[str, Any]:
            return PackageMeta.emit("pyclio")

    app = Cli(prog="pyclio", commands=[Info], enable_agent_flags=True)
    with pytest.raises(SystemExit) as ver_exc:
        app(["--version"])
    assert ver_exc.value.code == 0 and f"pyclio {payload['version']}" in capsys.readouterr().out

    res = app(["info", "--json"])
    assert isinstance(res, AgentResult) and res.ok is True and res.messages == ()
    raw_json = json.loads(capsys.readouterr().out)
    assert raw_json["ok"] is True and raw_json["messages"] == [] and raw_json["result"]["name"] == "pyclio"


def test_importlib_metadata_auto_populates_cli(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = Cli(package="pytest", commands=[SimpleLeaf])
    assert app.config.prog == "pytest" and app.config.version is not None
    assert isinstance(app.config.package_meta, PackageMeta) and app.config.package_meta.name == "pytest"
    assert PackageMeta.emit("nonexistent-package-xyz-999")["version"] == ""
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc_info:
        app(["--version"])
    assert exc_info.value.code == 0 and f"pytest {app.config.version}" in capsys.readouterr().out

    assert PackageMeta.resolve("nonexistent-package-xyz-999") is None
    assert PackageMeta.resolve("") is None

    PackageMeta._CACHE.pop("clio_import_alias", None)
    monkeypatch.setattr(importlib.metadata, "packages_distributions", lambda: {"clio_import_alias": ["pyclio"]})
    alias_meta = PackageMeta.resolve("clio_import_alias")
    assert isinstance(alias_meta, PackageMeta) and alias_meta.name == "pyclio"


def test_error_trapping_signals_files_and_logging(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    class FailingCommand(Command):
        """Raise CliError or CustomDomainError."""

        name = "fail"

        def __call__(self, mode: Literal["cli", "domain"] = "cli") -> None:
            if mode == "cli":
                raise CliError("Custom CLI failure", exit_code=42)
            raise CustomDomainError("Database connection dropped")

    cli = Cli(prog="mytool", catch_exceptions=(CustomDomainError,), commands=[FailingCommand])
    with pytest.raises(SystemExit) as exc_info:
        cli(["fail", "--mode", "cli"])
    assert exc_info.value.code == 42 and "❌ Custom CLI failure" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_info:
        cli(["fail", "--mode", "domain"])
    assert exc_info.value.code == 1 and "❌ Database connection dropped" in capsys.readouterr().err

    for exc_cls, snippet in (
        (KeyboardInterrupt, "🛑 Cancelled by user."),
        (PermissionError, "🔒 Permission denied:"),
        (FileNotFoundError, "📄 File not found:"),
    ):
        with pytest.raises(SystemExit) as sig_exc:
            with Cli(prog="mytool"):
                raise exc_cls("detail")
        assert sig_exc.value.code == 1 and snippet in capsys.readouterr().err

    out_file = tmp_path / "output.txt"
    with Cli(prog="mytool") as app:
        handle = app.open_file(out_file, mode="w")
        handle.write("data")
        assert app.open_file("-", mode="w") is sys.stdout
        assert app.open_file("stdout", mode="wb") is sys.stdout.buffer
        assert app.open_file("-", mode="wb") is sys.stdout.buffer
        assert app.open_file("-", mode="r") is sys.stdin
        assert app.open_file("-", mode="rb") is sys.stdin.buffer
        assert app.open_file("stdin", mode="rb") is sys.stdin.buffer
    assert handle.closed and out_file.read_text() == "data"

    cli.verbose = False
    cli.msg("Hidden")
    assert list(cli.progress("Work", [1, 2])) == [1, 2] and capsys.readouterr().err == ""
    cli.verbose = True
    cli.msg("Visible")
    assert list(cli.progress("Stream", (x for x in range(2)))) == [0, 1]
    err = capsys.readouterr().err
    assert "Visible" in err and "Stream" not in err


def test_single_command_hybrid_routing_and_empty_cli(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.setenv("COLUMNS", "100")

    class SingleEcho(Command):
        """Standalone echo utility."""

        name = "echo"

        def __call__(self, text: str, *, times: Annotated[int, Arg(short="-t")] = 1) -> str:
            return " ".join([text] * times)

    assert Cli(command=SingleEcho)(["hi", "-t", "3"]) == "hi hi hi"

    single_cli = Cli(
        prog="echoctl",
        version="3.1.0",
        epilog="Single mode epilog.",
        command=SingleEcho,
        enable_agent_flags=True,
    )
    assert "usage: echoctl [options] TEXT" in single_cli.format_help()
    assert "# `echoctl`" in single_cli.to_markdown()
    assert single_cli.to_json_schema()["commands"]["echo"]["required"] == ["text"]
    assert "name: echoctl" in single_cli.to_skill_md()

    for eager in (["--help"], ["--version"], ["--schema"], ["--help-md"], ["--skill"]):
        with pytest.raises(SystemExit) as e_exc:
            single_cli(eager)
        assert e_exc.value.code == 0
        capsys.readouterr()

    dry = single_cli(["hello", "-t", "2", "--dry-run"])
    assert isinstance(dry, AgentResult) and dry.arguments == {"text": "hello", "times": 2}
    capsys.readouterr()

    with pytest.raises(ValueError, match="Cannot specify both"):
        Cli(command=SingleEcho, commands=[SimpleLeaf])
    with pytest.raises(ValueError, match="Cannot add subcommands"):
        single_cli.add_command(SimpleLeaf)

    class ServiceStatus(Command):
        """Inspect status."""

        name = "status"

        def __call__(self) -> str:
            return "healthy"

    class ServiceHybrid(Command):
        """Run service or subcommand."""

        name = "service"
        subcommands = [ServiceStatus]

        def __call__(self, port: int = 8080) -> str:
            return f"serving:{port}"

    hybrid_cli = Cli(prog="svc").add_command(ServiceHybrid, SimpleLeaf)
    assert hybrid_cli(["service", "--port", "9000"]) == "serving:9000"
    assert hybrid_cli(["service", "status"]) == "healthy"
    assert hybrid_cli(["leaf", "--name", "cli"]) == "hi cli"

    empty_cli = Cli(prog="empty")
    assert empty_cli([]) is None
    assert "usage: empty" in Colors.strip_ansi(capsys.readouterr().out)

    class CustomCli(Cli):
        """Custom CLI subclass docstring."""

    assert CustomCli(prog="custom", commands=[SimpleLeaf]).config.description == "Custom CLI subclass docstring."


def test_tty_guards_declarative_and_dynamic(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.setenv("COLUMNS", "100")

    class FakeTTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    dash = Path("-")

    @dataclass(frozen=True, slots=True)
    class ExportOpts:
        archive: Annotated[Path, Arg(block_tty="stdout")] = dash

    class PipeCmd(Command):
        """Process binary stream stages."""

        name = "pipe"

        def __call__(
            self,
            inputs: Annotated[tuple[Path, ...] | list[Path], Arg(positional=True, block_tty="stdin")] = (dash,),
            *,
            output: Annotated[Path, Arg(short="-o", block_tty="stdout")] = dash,
            export: ExportOpts | None = None,
        ) -> dict[str, Any]:
            return {"inputs": list(inputs), "output": output, "export": export}

    class TsvCmd(Command):
        """Emit text TSV or guarded compressed stream."""

        name = "tsv"

        async def __call__(
            self,
            *,
            output: Annotated[Path, Arg(short="-o")] = dash,
            compress: bool = False,
            fail_stdin: bool = False,
        ) -> str:
            if fail_stdin:
                print("before-fail")
                self.guard_tty("stdin", "-", label="input")
            if compress:
                self.guard_tty("stdout", output, label="-o/--output")
            return f"{output}:{compress}"

    cli = Cli(prog="biotool", commands=[PipeCmd, TsvCmd], enable_agent_flags=True)
    assert StreamIO.is_tty(FakeTTY()) is True and StreamIO.is_tty(io.StringIO()) is False

    fake_out = FakeTTY()
    monkeypatch.setattr(sys, "stdin", FakeTTY())
    monkeypatch.setattr(sys, "stdout", fake_out)
    assert StreamIO.is_tty("stdin") is True and StreamIO.is_tty("stdout") is True

    # Eager flags and --dry-run bypass TTY guards even on live TTYs
    for argv in (["pipe", "--help"], ["pipe", "--schema"]):
        with pytest.raises(SystemExit) as eager_exc:
            cli(argv)
        assert eager_exc.value.code == 0
    dry_res = cli(["pipe", "--dry-run", "--json"])
    assert isinstance(dry_res, AgentResult) and dry_res.dry_run is True

    # Explicit non-sentinel paths succeed even on TTYs, and inactive optional dataclass does not block
    assert cli(["pipe", "a.bacz", "-o", "out.bacz"]) == {
        "inputs": [Path("a.bacz")],
        "output": Path("out.bacz"),
        "export": None,
    }

    # Stdin TTY guard blocks default "-" (exit 2 + usage)
    with pytest.raises(SystemExit) as in_exc:
        cli(["pipe", "-o", "out.bacz"])
    in_err = " ".join(capsys.readouterr().err.replace("│", " ").split())
    assert in_exc.value.code == 2 and "cannot read piped input" in in_err

    # Stdout TTY guard blocks default "-" and "/dev/stdout"
    for out_argv in (["pipe", "a.bacz"], ["pipe", "a.bacz", "-o", "/dev/stdout"]):
        with pytest.raises(SystemExit) as out_exc:
            cli(out_argv)
        err_txt = " ".join(capsys.readouterr().err.replace("│", " ").split())
        assert out_exc.value.code == 2 and "refusing to write binary output" in err_txt and "-o <OUTPUT>" in err_txt

    # Under --json: stdin guard emits JSON ParseError; stdout guard is skipped because stdout is captured
    fake_out.seek(0)
    fake_out.truncate(0)
    with pytest.raises(SystemExit) as json_in_exc:
        cli(["pipe", "--json"])
    json_err = json.loads(fake_out.getvalue())
    assert json_in_exc.value.code == 2 and json_err["ok"] is False and json_err["error"]["exit_code"] == 2
    monkeypatch.setattr(sys, "stdin", io.StringIO("data"))
    json_out_res = cli(["pipe", "a.bacz", "--json"])
    assert isinstance(json_out_res, AgentResult) and json_out_res.ok is True

    # Dynamic self.guard_tty & ScanPlan.guard_tty inside sync and async commands
    async def _run_async_tsv(argv: list[str]) -> Any:
        return await cli(argv)

    with pytest.raises(SystemExit) as dyn_exc:
        asyncio.run(_run_async_tsv(["tsv", "--compress"]))
    dyn_out_err = " ".join(capsys.readouterr().err.replace("│", " ").split())
    assert dyn_exc.value.code == 2 and "refusing to write binary output" in dyn_out_err
    assert asyncio.run(_run_async_tsv(["tsv", "--compress", "--json"])).ok is True

    monkeypatch.setattr(sys, "stdin", FakeTTY())
    fake_out.seek(0)
    fake_out.truncate(0)
    with pytest.raises(SystemExit) as dyn_in_exc:
        cli(["tsv", "--fail-stdin", "--json"])
    dyn_err = json.loads(fake_out.getvalue())
    assert dyn_in_exc.value.code == 2 and dyn_err["messages"] == [{"level": "stdout", "text": "before-fail"}]
    ScanPlan.guard_tty("stdout", Path("out.bin"))
