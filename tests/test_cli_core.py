r"""Unit tests for `clio.cli` (`Cli`, `PackageMeta`, single/hybrid routing, error trapping, and IO tracking)."""

import importlib.metadata
import json
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest

from clio.agent import AgentResult
from clio.arg import Arg
from clio.cli import Cli, PackageMeta
from clio.color import Colors
from clio.command import Command
from clio.parser import CliError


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
        cli_with_ver.run(["--version"])
    assert exc_info.value.code == 0 and "mytool 0.5.0" in capsys.readouterr().out

    cli_no_ver = Cli(prog="mytool", commands=[SimpleLeaf])
    with pytest.raises(SystemExit) as exc_info:
        cli_no_ver.run(["-v"])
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
        app.run(["--version"])
    assert ver_exc.value.code == 0 and f"pyclio {payload['version']}" in capsys.readouterr().out

    res = app.run(["info", "--json"])
    assert isinstance(res, AgentResult) and res.ok is True and res.messages == ()
    raw_json = json.loads(capsys.readouterr().out)
    assert raw_json["ok"] is True and raw_json["messages"] == [] and raw_json["result"]["name"] == "pyclio"


def test_importlib_metadata_auto_populates_cli(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = Cli.from_package("pytest", commands=[SimpleLeaf])
    assert app.config.prog == "pytest" and app.config.version is not None
    assert isinstance(app.config.package_meta, PackageMeta) and app.config.package_meta.name == "pytest"

    with pytest.raises(SystemExit) as exc_info:
        app.run(["--version"])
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
        cli.run(["fail", "--mode", "cli"])
    assert exc_info.value.code == 42 and "❌ Custom CLI failure" in capsys.readouterr().err

    with pytest.raises(SystemExit) as exc_info:
        cli.run(["fail", "--mode", "domain"])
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
    assert handle.closed and out_file.read_text() == "data"

    cli.verbose = False
    cli.msg("Hidden")
    assert list(cli.progress([1, 2], "Work")) == [1, 2] and capsys.readouterr().err == ""
    cli.verbose = True
    cli.msg("Visible")
    assert list(cli.progress((x for x in range(2)), "Stream")) == [0, 1]
    err = capsys.readouterr().err
    assert "Visible" in err and "Stream 1/?" in err and "Stream 2/?" in err


def test_single_command_hybrid_routing_and_empty_cli(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)

    class SingleEcho(Command):
        """Standalone echo utility."""

        name = "echo"

        def __call__(self, text: str, *, times: Annotated[int, Arg(short="-t")] = 1) -> str:
            return " ".join([text] * times)

    assert SingleEcho.run(["hi", "-t", "3"]) == "hi hi hi"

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
            single_cli.run(eager)
        assert e_exc.value.code == 0
        capsys.readouterr()

    dry = single_cli.run(["hello", "-t", "2", "--dry-run"])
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

    hybrid_cli = Cli(prog="svc", commands=[ServiceHybrid])
    assert hybrid_cli.run(["service", "--port", "9000"]) == "serving:9000"
    assert hybrid_cli.run(["service", "status"]) == "healthy"

    empty_cli = Cli(prog="empty")
    assert empty_cli.run([]) is None
    assert "usage: empty" in Colors.strip_ansi(capsys.readouterr().out)

    class CustomCli(Cli):
        """Custom CLI subclass docstring."""

    assert CustomCli(prog="custom", commands=[SimpleLeaf]).config.description == "Custom CLI subclass docstring."
