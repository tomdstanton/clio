r"""Unit tests for `clio.agent` (`StreamIO`, `AgentResult`, `AgentMessage`, `AgentErrorSpec`) and agent CLI flags."""

import base64
import contextlib
import enum
import io
import json
import numbers
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

import pytest

from clio.agent import AgentErrorSpec, AgentMessage, AgentResult, StreamIO
from clio.arg import Arg
from clio.cli import Cli
from clio.color import Colors
from clio.command import Command, CommandGroup
from clio.parser import CliError


class LeafCmd(Command):
    """Greet a user."""

    name = "leafcommand"

    def __call__(self, name: str = "world") -> None:
        print(f"Hello, {name}!")


class BranchGroup(CommandGroup):
    """Parent group."""

    name = "branch"
    subcommands = [LeafCmd]


def test_schema_and_skill_generation() -> None:
    class DeployCommand(Command):
        """Deploy service to target environment.

        Args:
            target: Path to deployment manifest.
            env: Target environment name.
            replicas: Number of replicas to provision.
        """

        name = "deploy"
        aliases = ["dp"]

        def __call__(
            self,
            target: Path,
            env: Literal["staging", "prod"] = "staging",
            replicas: Annotated[int, Arg(short="-r", env="DEPLOY_REPLICAS")] = 2,
        ) -> dict[str, Any]:
            return {"target": target, "env": env, "replicas": replicas}

    cli = Cli(
        prog="cloudctl",
        description="Cloud control plane CLI.",
        version="2.0.0",
        commands=[DeployCommand, BranchGroup],
        enable_agent_flags=True,
    )

    schema = cli.to_json_schema()
    assert schema["prog"] == "cloudctl" and schema["version"] == "2.0.0"
    assert "tools" not in schema
    deploy_schema = schema["commands"]["deploy"]
    assert deploy_schema["required"] == ["target"]
    assert deploy_schema["x-clio-aliases"] == ["dp"]
    assert deploy_schema["properties"]["target"]["format"] == "path"
    assert deploy_schema["properties"]["env"]["enum"] == ["staging", "prod"]
    assert deploy_schema["properties"]["replicas"]["type"] == "integer"
    assert deploy_schema["properties"]["replicas"]["x-clio-env"] == "DEPLOY_REPLICAS"
    assert "-r" in deploy_schema["properties"]["replicas"]["x-clio-flags"]
    assert "leafcommand" in schema["commands"]["branch"]["subcommands"]

    skill_md = cli.to_skill_md()
    assert skill_md.startswith("---\nname: cloudctl\n")
    for token in ("CLIO_AGENT=1", "--json", "--dry-run", "--schema", "--help-md"):
        assert token in skill_md
    assert "--mcp" not in skill_md


def test_clio_agent_env_mode_concise_errors_and_no_spinners(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.setenv("CLIO_AGENT", "1")

    class WorkCommand(Command):
        """Run work items."""

        name = "work"

        def __call__(self, count: int = 2) -> None:
            assert self.cli is not None
            for _ in self.cli.progress(range(count), "Working"):
                pass

    cli = Cli(prog="agenttool", commands=[WorkCommand])
    assert cli.agent_mode is True

    with pytest.raises(SystemExit) as exc_info:
        cli.run(["work", "--coun", "5"])
    assert exc_info.value.code == 2
    stderr = capsys.readouterr().err
    assert "Did you mean '--count'?" in stderr
    assert "Run 'agenttool work --help' for full help." in stderr
    assert "🌎 Global options" not in stderr

    cli.run(["-V", "work", "--count", "3"])
    stderr_progress = capsys.readouterr().err
    assert "Working (3)" in stderr_progress and "\r" not in stderr_progress


def test_opt_in_agent_flags_json_dry_run_and_introspection(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)
    executed: list[Any] = []

    @dataclass(frozen=True, slots=True)
    class BuildResult:
        artifact: Path
        replicas: int

    class BuildCommand(Command):
        """Build an artifact."""

        name = "build"

        def __call__(
            self,
            target: Path,
            *,
            mode: Literal["fast", "slow"] = "fast",
            replicas: int = 2,
            fail: bool = False,
        ) -> BuildResult:
            assert self.cli is not None
            self.cli.msg("Starting build")
            print("build-stdout-line")
            print("build-stderr-line", file=sys.stderr)
            for _ in self.cli.progress([1, 2], "Steps"):
                pass
            if fail:
                raise CliError("Build failed cleanly", exit_code=9)
            executed.append((target, replicas, mode))
            return BuildResult(artifact=target, replicas=replicas)

    cli = Cli(prog="builder", version="1.0.0", commands=[BuildCommand], enable_agent_flags=True)

    dry_res = cli.run(["build", "dist/app.whl", "--replicas", "4", "--dry-run"])
    assert isinstance(dry_res, AgentResult) and dry_res.ok is True and dry_res.dry_run is True
    assert executed == []
    dry_payload = json.loads(capsys.readouterr().out)
    assert dry_payload["arguments"] == {"target": "dist/app.whl", "mode": "fast", "replicas": 4, "fail": False}

    ok_res = cli.run(["-V", "build", "dist/app.whl", "--replicas", "3", "--json"])
    assert isinstance(ok_res, AgentResult) and len(executed) == 1
    ok_payload = json.loads(capsys.readouterr().out)
    assert ok_payload["ok"] is True and ok_payload["command"] == "build"
    assert ok_payload["result"] == {"artifact": "dist/app.whl", "replicas": 3}
    assert {"level": "info", "text": "Starting build"} in ok_payload["messages"]
    assert {"level": "stdout", "text": "build-stdout-line"} in ok_payload["messages"]
    assert {"level": "stderr", "text": "build-stderr-line"} in ok_payload["messages"]
    assert any(m.level == "info" and "Steps (2)" in m.text for m in ok_res.messages)
    assert ok_res.messages[0] == AgentMessage(level="info", text="Starting build")

    err_spec = AgentErrorSpec(message="bad", exit_code=2, usage="usage: x", suggestions=("--y",))
    assert err_spec.to_dict() == {"message": "bad", "exit_code": 2, "usage": "usage: x", "suggestions": ["--y"]}

    with pytest.raises(SystemExit) as fail_exc:
        cli.run(["build", "dist/app.whl", "--fail", "--json"])
    assert fail_exc.value.code == 9
    assert json.loads(capsys.readouterr().out)["error"] == {"message": "Build failed cleanly", "exit_code": 9}

    with pytest.raises(SystemExit) as flag_exc:
        cli.run(["build", "dist/app.whl", "--mod", "fast", "--json"])
    assert flag_exc.value.code == 2
    assert "--mode" in json.loads(capsys.readouterr().out)["error"]["suggestions"]

    with pytest.raises(SystemExit) as choice_exc:
        cli.run(["build", "dist/app.whl", "--mode", "fas", "--json"])
    assert choice_exc.value.code == 2
    assert "fast" in json.loads(capsys.readouterr().out)["error"]["suggestions"]

    for eager, expected in (
        (["--schema"], '"prog":"builder"'),
        (["build", "--schema"], '"title":"build"'),
        (["--help-md"], "# `builder`"),
        (["build", "--help-md"], "## `builder build`"),
        (["--skill"], "name: builder"),
        (["build", "--skill"], "name: builder-build"),
    ):
        with pytest.raises(SystemExit) as e_exc:
            cli.run(eager)
        assert e_exc.value.code == 0 and expected in capsys.readouterr().out


def test_agent_result_serialize_protocol_precedence() -> None:
    class ColorEnum(enum.Enum):
        RED = "red"

    class IntCode(enum.IntEnum):
        OK = 200

    class CustomInt(numbers.Integral):
        def __init__(self, v: int) -> None:
            self._v = v

        def __int__(self) -> int:
            return self._v

        __add__ = __radd__ = __neg__ = __pos__ = __abs__ = __mul__ = __rmul__ = __truediv__ = __rtruediv__ = __pow__ = (
            __rpow__
        ) = __trunc__ = __floor__ = __ceil__ = __round__ = __floordiv__ = __rfloordiv__ = __mod__ = __rmod__ = (
            __lt__
        ) = __le__ = __eq__ = __lshift__ = __rlshift__ = __rshift__ = __rrshift__ = __and__ = __rand__ = __xor__ = (
            __rxor__
        ) = __or__ = __ror__ = __invert__ = lambda self, *a: NotImplemented  # type: ignore[assignment]

    class CustomReal(numbers.Real):
        def __init__(self, v: float) -> None:
            self._v = v

        def __float__(self) -> float:
            return self._v

        __add__ = __radd__ = __neg__ = __pos__ = __abs__ = __mul__ = __rmul__ = __truediv__ = __rtruediv__ = __pow__ = (
            __rpow__
        ) = __trunc__ = __floor__ = __ceil__ = __round__ = __floordiv__ = __rfloordiv__ = __mod__ = __rmod__ = (
            __lt__
        ) = __le__ = __eq__ = lambda self, *a: NotImplemented  # type: ignore[assignment]

    @dataclass
    class DataclassWithToDict:
        raw: int = 1

        def to_dict(self) -> dict[str, Any]:
            return {"custom": self.raw * 10, "color": ColorEnum.RED}

    @dataclass
    class PlainDC:
        path: Path

    class ArrayLike:
        def tolist(self) -> list[int]:
            return [1, 2, 3]

    class FallbackObj:
        def __str__(self) -> str:
            return "fallback-str"

    assert AgentResult.serialize(None) is None
    assert AgentResult.serialize(True) is True
    assert AgentResult.serialize(ColorEnum.RED) == "red"
    assert AgentResult.serialize(IntCode.OK) == 200
    assert AgentResult.serialize(CustomInt(7)) == 7 and type(AgentResult.serialize(CustomInt(7))) is int
    assert AgentResult.serialize(CustomReal(2.5)) == 2.5 and type(AgentResult.serialize(CustomReal(2.5))) is float
    assert AgentResult.serialize(Path("a/b.txt")) == "a/b.txt"
    assert AgentResult.serialize(DataclassWithToDict(3)) == {"custom": 30, "color": "red"}
    assert AgentResult.serialize(PlainDC(Path("x.bin"))) == {"path": "x.bin"}
    assert AgentResult.serialize({"k": (1, {2})}) == {"k": [1, [2]]}
    assert AgentResult.serialize(b"hello") == "hello"
    assert AgentResult.serialize(bytearray(b"world")) == "world"
    assert AgentResult.serialize(memoryview(b"mv")) == "mv"
    raw_bin = b"\xff\xfe\x00"
    assert AgentResult.serialize(raw_bin) == base64.b64encode(raw_bin).decode("ascii")
    assert AgentResult.serialize(ArrayLike()) == [1, 2, 3]
    assert AgentResult.serialize(FallbackObj()) == "fallback-str"


def test_binary_stream_io_and_output_capture(
    capsysbinary: pytest.CaptureFixture[bytes],
    tmp_path: Path,
) -> None:
    with pytest.raises(TypeError):
        StreamIO()

    raw_env = AgentResult(ok=True, command="t", result={"msg": "café 🚀"}).to_json()
    assert isinstance(raw_env, bytes) and raw_env.endswith(b"\n")
    assert '"msg":"café 🚀"'.encode() in raw_env
    assert b"\n  " in AgentResult(ok=True, command="t").to_json(indent=2)

    mem = io.BytesIO()
    StreamIO.write_json({"v": "αβ"}, mem)
    assert mem.getvalue() == '{"v":"αβ"}\n'.encode()
    assert StreamIO.encode_json({Path("a"): 1}) == b'{"a":1}\n'

    raw_path = tmp_path / "raw.bin"
    with open(raw_path, "wb", buffering=0) as raw_fh:
        StreamIO.write(memoryview(b"abc"), raw_fh)
    assert raw_path.read_bytes() == b"abc\n"

    out_path = tmp_path / "out.json"
    sio = io.StringIO()
    with Cli(prog="ioapp") as app:
        StreamIO.write_json({"path": out_path}, app.open_file(out_path, "wb"))
        with contextlib.redirect_stdout(sio):
            StreamIO.write_json({"ok": True})
            app.cleanup()
    assert sio.getvalue() == '{"ok":true}\n'
    assert json.loads(out_path.read_bytes()) == {"path": str(out_path)}

    class MixedIoCmd(Command):
        """Emit interleaved text and binary TSV writes."""

        name = "tsv"

        def __call__(self, raw_bin: bool = False) -> dict[str, str]:
            assert self.cli is not None
            if raw_bin:
                sys.stdout.buffer.write(b"\xff\xfe\x00\x80")
                return {"mode": "bin"}
            print("\x1b[32mtext-line\x1b[0m")
            self.cli.open_file("-", "wb").write(b"\tcol2\nval1\t\n")
            sys.stderr.buffer.write(b"bin-err\n")
            return {"note": "café"}

    cli = Cli(prog="biotool", commands=[MixedIoCmd], enable_agent_flags=True)
    res = cli.run(["tsv", "--json"])
    out_bytes = capsysbinary.readouterr().out
    assert out_bytes.endswith(b"\n") and b'"note":"caf\xc3\xa9"' in out_bytes
    assert isinstance(res, AgentResult) and res.ok is True
    assert [(m.level, m.text) for m in res.messages] == [("stdout", "text-line\n\tcol2\nval1\t"), ("stderr", "bin-err")]

    bin_res = cli.run(["tsv", "--raw-bin", "--json"])
    bin_out = capsysbinary.readouterr().out
    assert isinstance(bin_res, AgentResult) and bin_res.ok is True
    assert json.loads(bin_out)["messages"] == [
        {"level": "stdout", "text": base64.b64encode(b"\xff\xfe\x00\x80").decode("ascii")}
    ]
