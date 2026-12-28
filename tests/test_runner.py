r"""Unit tests for `clio.runner` (`TargetSpec`, `Runner`, `:Cls.method`, static namespaces, `App.CLI`, and `__main__`)."""

import asyncio
import json
import runpy
import sys
from pathlib import Path

import pytest

from clio.color import Colors
from clio.parser import CliError
from clio.runner import Runner, TargetSpec


def test_target_spec_parse_and_runner_cannot_be_instantiated() -> None:
    assert TargetSpec.parse("tools/ analyze.py : run_job ") == TargetSpec(
        module_or_path="tools/ analyze.py", symbol="run_job", is_file=True
    )
    assert TargetSpec.parse(r"C:\repo\script.py:my_fn") == TargetSpec(
        module_or_path=r"C:\repo\script.py", symbol="my_fn", is_file=True
    )
    assert TargetSpec.parse("pkg.submod:MyCls.method") == TargetSpec(
        module_or_path="pkg.submod", symbol="MyCls.method", is_file=False
    )
    assert TargetSpec.parse("pkg.submod") == TargetSpec(module_or_path="pkg.submod", symbol=None, is_file=False)

    for invalid_spec in ("", "   ", ":only_sym", "script.py:"):
        with pytest.raises(CliError):
            TargetSpec.parse(invalid_spec)

    with pytest.raises(TypeError, match="static namespace"):
        Runner()


def test_runner_external_script_and_class_native_dispatch(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)

    ext_script = tmp_path / "ext_tools.py"
    ext_script.write_text(
        '''"""External repository data utilities."""

import asyncio
from dataclasses import dataclass
from pathlib import Path
from typing import Any


@dataclass(frozen=True)
class ModelHyperParams:
    """Configuration schema without __call__."""

    lr: float = 1e-3
    layers: int = 12

    def describe(self, tag: str = "exp") -> dict[str, Any]:
        """Describe this config with an invocation tag."""
        return {"lr": self.lr, "layers": self.layers, "tag": tag}


@dataclass
class ExportTask:
    """Callable dataclass job with parameterized __call__."""

    dest: Path
    overwrite: bool = False

    def __call__(self, fmt: str = "json") -> dict[str, Any]:
        return {"dest": str(self.dest), "overwrite": self.overwrite, "fmt": fmt}


class MathOps:
    """Static namespace of pure math operations."""

    @staticmethod
    def add(a: int, b: int = 1) -> int:
        """Add two numbers."""
        return a + b


class ZeroArgCallable:
    """Plain zero-arg callable class."""

    def __call__(self, factor: int = 2) -> int:
        return factor * 21


class NeedsInitCallable:
    def __init__(self, secret: str) -> None:
        self.secret = secret

    def __call__(self) -> str:
        return self.secret


class PlainNotCallable:
    pass


CONSTANT_VALUE = 42


def summarize_records(input_path: Path, *, limit: int = 5, shout: bool = False) -> dict[str, Any]:
    """Summarize records from an input path."""
    label = input_path.name.upper() if shout else input_path.name
    return {"label": label, "limit": limit}


async def async_pipeline(items: list[str], *, multiplier: int = 2) -> list[str]:
    """Run an async batch transformation."""
    await asyncio.sleep(0)
    return [item * multiplier for item in items]


def failing_task(reason: str = "bad state") -> None:
    """Raise a standard ValueError without importing clio."""
    raise ValueError(reason)


if __name__ == "__main__":
    raise RuntimeError("__main__ block must NOT execute when loaded by clio.runner!")
''',
        encoding="utf-8",
    )

    # Single-function `--dry-run --json`, `--json`, and plain stdout
    assert Runner.main([f"{ext_script}:summarize_records", "--dry-run", "--json", "data.csv", "--limit", "10"]) is None
    dry_stdout = json.loads(capsys.readouterr().out)
    assert dry_stdout["ok"] is True and dry_stdout["dry_run"] is True
    assert dry_stdout["arguments"] == {"input_path": "data.csv", "limit": 10, "shout": False}

    assert Runner.main([f"{ext_script}:summarize_records", "--json", "notes.txt", "--shout"]) is None
    assert json.loads(capsys.readouterr().out)["result"] == {"label": "NOTES.TXT", "limit": 5}

    assert Runner.main([f"{ext_script}:summarize_records", "notes.txt", "--shout"]) is None
    assert json.loads(capsys.readouterr().out) == {"label": "NOTES.TXT", "limit": 5}

    # Async target via Runner.run synchronously and awaited inside a running event loop
    assert Runner.run(f"{ext_script}:async_pipeline", ["ab", "cd", "--multiplier", "3"]) == ["ababab", "cdcdcd"]

    async def _run_async_target() -> list[str]:
        return await Runner.run(f"{ext_script}:async_pipeline", ["x", "--multiplier", "4"])

    assert asyncio.run(_run_async_target()) == ["xxxx"]

    # Pure @dataclass hydration, fused callable @dataclass + __call__, and `:Cls.method` instance dispatch
    assert Runner.main([f"{ext_script}:ModelHyperParams", "--lr", "0.02", "--json"]) is None
    assert json.loads(capsys.readouterr().out)["result"] == {"lr": 0.02, "layers": 12}

    assert Runner.run(f"{ext_script}:ExportTask", ["out.bin", "--overwrite", "--fmt", "csv"]) == {
        "dest": "out.bin",
        "overwrite": True,
        "fmt": "csv",
    }
    assert Runner.run(f"{ext_script}:ModelHyperParams.describe", ["--lr", "0.05", "--tag", "v2"]) == {
        "lr": 0.05,
        "layers": 12,
        "tag": "v2",
    }

    # Static namespace class `:MathOps` + `ZeroArgCallable` + invalid symbols
    assert Runner.run(f"{ext_script}:MathOps", ["add", "40", "--b", "2"]) == 42
    assert Runner.main([f"{ext_script}:ZeroArgCallable", "--factor", "3"]) is None
    assert capsys.readouterr().out.strip() == "63"
    for bad_sym in ("NeedsInitCallable", "PlainNotCallable", "CONSTANT_VALUE"):
        with pytest.raises(CliError):
            Runner.build_cli(f"{ext_script}:{bad_sym}")

    # Trapped domain exception in `--json`
    with pytest.raises(SystemExit) as dom_exc:
        Runner.main([f"{ext_script}:failing_task", "--reason", "disk full", "--json"])
    assert dom_exc.value.code == 1
    assert json.loads(capsys.readouterr().out)["error"]["message"] == "disk full"

    # Whole-file discovery exposes callable @dataclass, static namespace, and functions
    mod_cli = Runner.build_cli(str(ext_script))
    discovered_names = [cmd.name for cmd in mod_cli.commands]
    assert discovered_names == ["exporttask", "mathops", "summarize_records", "async_pipeline", "failing_task"]
    assert mod_cli(["mathops", "add", "19", "--b", "23"]) == 42


def test_runner_packages_embedded_cli_flags_and_dunder_main(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)

    # Package hierarchy with relative imports
    pkg_dir = tmp_path / "sample_pkg"
    pkg_dir.mkdir()
    (pkg_dir / "__init__.py").write_text(
        '"""Sample package root."""\n\ndef root_ping(name: str = "world") -> str:\n    return f"hello {name}"\n',
        encoding="utf-8",
    )
    (pkg_dir / "constants.py").write_text("OFFSET = 100\n", encoding="utf-8")
    (pkg_dir / "ops.py").write_text(
        "from .constants import OFFSET\n\ndef add_offset(val: int) -> int:\n    return val + OFFSET\n",
        encoding="utf-8",
    )
    assert Runner.run(f"{pkg_dir / 'ops.py'}:add_offset", ["23"]) == 123
    assert Runner.run(str(pkg_dir), ["root-ping", "--name", "clio"]) == "hello clio"
    monkeypatch.chdir(tmp_path)
    assert Runner.run("sample_pkg.ops:add_offset", ["7"]) == 107

    # Static class `App.CLI` discovery in BOTH `:App` and whole-module mode
    embedded_file = tmp_path / "embedded_app.py"
    embedded_file.write_text(
        "from typing import ClassVar, final\n"
        "from dataclasses import dataclass\n"
        "from clio.cli import Cli\n\n"
        "@dataclass(frozen=True, slots=True)\n"
        "class Greet:\n"
        "    who: str = 'agent'\n"
        "    def __call__(self) -> str:\n"
        "        return f'hi {self.who}'\n\n"
        "@final\n"
        "class App:\n"
        "    CLI: ClassVar[Cli] = Cli(prog='embedded', commands=[Greet], enable_agent_flags=False)\n",
        encoding="utf-8",
    )
    assert Runner.main([str(embedded_file), "greet", "--who", "tom", "--json"]) is None
    assert json.loads(capsys.readouterr().out)["result"] == "hi tom"
    assert Runner.main([f"{embedded_file}:App", "greet", "--who", "clio", "--json"]) is None
    assert json.loads(capsys.readouterr().out)["result"] == "hi clio"

    # Runner CLI flags, error formatting (JSON, CLIO_AGENT=1, boxed, dumb), and `python -m clio`
    assert Runner.main([]) is None and "usage: clio" in capsys.readouterr().out
    with pytest.raises(SystemExit) as h_exc:
        Runner.main(["--help"])
    assert h_exc.value.code == 0 and "TARGET" in capsys.readouterr().out

    with pytest.raises(SystemExit) as v_exc:
        Runner.main(["--version"])
    assert v_exc.value.code == 0 and capsys.readouterr().out.startswith("clio ")

    with pytest.raises(SystemExit) as bad_opt:
        Runner.main(["--versio", "--json"])
    assert bad_opt.value.code == 2 and "--version" in json.loads(capsys.readouterr().out)["error"]["suggestions"]

    with pytest.raises(SystemExit) as sym_exc:
        Runner.main([f"{pkg_dir / 'ops.py'}:add_offse", "--json"])
    assert sym_exc.value.code == 2 and "add_offset" in json.loads(capsys.readouterr().out)["error"]["suggestions"]

    monkeypatch.setenv("CLIO_AGENT", "1")
    with pytest.raises(SystemExit):
        Runner.main([f"{tmp_path / 'missing.py'}:fn"])
    assert "❌ Error:" in capsys.readouterr().err

    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    with pytest.raises(SystemExit):
        Runner.main([f"{pkg_dir / 'ops.py'}:add_offse"])
    runner_err = capsys.readouterr().err
    assert "Error" in runner_err and "add_offset" in runner_err

    monkeypatch.setenv("TERM", "dumb")
    with pytest.raises(SystemExit):
        Runner.main([f"{pkg_dir / 'ops.py'}:add_offse"])
    assert "Did you mean" in capsys.readouterr().err
    monkeypatch.setenv("TERM", "xterm-256color")

    monkeypatch.setattr(sys, "argv", ["clio", f"{pkg_dir / 'ops.py'}:add_offset", "5", "--json"])
    runpy.run_module("clio", run_name="__main__")
    dunder_out = json.loads(capsys.readouterr().out)
    assert dunder_out["ok"] is True and dunder_out["result"] == 105
