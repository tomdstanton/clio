r"""Unit tests for opt-in `async def` command execution and `clio.spinner` (`Spinner`, `SpinnerConfig`, `@Spinner`)."""

import asyncio
import io
import json
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field

import pytest

from clio.agent import AgentResult
from clio.cli import Cli
from clio.color import Colors
from clio.command import Command
from clio.parser import CliError
from clio.spinner import Spinner, SpinnerConfig


def test_async_commands_and_event_loop_aware_call(capsys: pytest.CaptureFixture[str]) -> None:
    class SyncLeaf(Command):
        """Sync command for parity checks."""

        name = "sync"

        def __call__(self, item: str) -> str:
            return f"sync:{item}"

    class AsyncFetchCommand(Command):
        """Fetch remote items concurrently."""

        name = "fetch"

        async def __call__(self, urls: list[str], *, fail: bool = False, code: int = 17) -> list[str]:
            async def _one(u: str) -> str:
                await asyncio.sleep(0)
                return u.upper()

            if fail:
                raise CliError("Async fetch failed", exit_code=code)

            async with asyncio.TaskGroup() as tg:
                tasks = [tg.create_task(_one(u)) for u in urls]
            return [t.result() for t in tasks]

    @dataclass(frozen=True, slots=True)
    class AsyncJobSpec:
        """Async callable dataclass command."""

        name: str = field(default="job", init=False)
        item: str

        async def __call__(self) -> str:
            await asyncio.sleep(0)
            return f"done:{self.item}"

    assert AsyncFetchCommand.get_spec().call_plan.is_async is True
    assert SyncLeaf.get_spec().call_plan.is_async is False

    cli = Cli(prog="asynctool", commands=[AsyncFetchCommand, AsyncJobSpec, SyncLeaf], enable_agent_flags=True)

    assert cli(["fetch", "a", "b"]) == ["A", "B"]
    assert cli(["job", "payload"]) == "done:payload"

    ok_env = cli(["fetch", "x", "--json"])
    assert isinstance(ok_env, AgentResult) and ok_env.result == ["X"]
    capsys.readouterr()

    with pytest.raises(SystemExit) as exc_info:
        cli(["fetch", "x", "--fail", "--json"])
    assert exc_info.value.code == 17
    assert json.loads(capsys.readouterr().out)["error"]["message"] == "Async fetch failed"

    async def _exercise_async_apis() -> None:
        assert await cli(["sync", "in-async"]) == "sync:in-async"
        assert await cli(["fetch", "p", "q"]) == ["P", "Q"]

        dr = await cli(["sync", "dry", "--dry-run"])
        assert isinstance(dr, AgentResult) and dr.dry_run is True

        r2 = await cli(["fetch", "z", "--json"])
        assert isinstance(r2, AgentResult) and r2.result == ["Z"]

        assert await Cli(command=AsyncFetchCommand)(["solo"]) == ["SOLO"]

        with pytest.raises(SystemExit) as e1:
            await cli(["fetch", "k", "--fail", "--code", "11", "--json"])
        assert e1.value.code == 11

        with pytest.raises(SystemExit) as e2:
            await cli(["fetch", "k", "--fail", "--code", "12"])
        assert e2.value.code == 12

    asyncio.run(_exercise_async_apis())
    capsys.readouterr()


def test_cli_callable_protocol_and_entrypoint_return_normalization(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def emit_dict() -> dict[str, int]:
        return {"rows": 3}

    def emit_bool() -> bool:
        return True

    def emit_code() -> int:
        return 7

    async def emit_async_dict() -> dict[str, str]:
        await asyncio.sleep(0)
        return {"status": "ok"}

    async def emit_async_code() -> int:
        await asyncio.sleep(0)
        return 9

    cli = Cli(
        prog="entry",
        commands=[emit_dict, emit_bool, emit_code, emit_async_dict, emit_async_code],
        enable_agent_flags=True,
    )
    assert isinstance(cli, Callable) and issubclass(Cli, Callable)

    # Explicit args=[...] preserves raw return values unchanged
    assert cli(["emit-dict"]) == {"rows": 3}
    assert cli(["emit-bool"]) is True
    assert cli(["emit-code"]) == 7
    assert isinstance(cli(["emit-dict", "--dry-run"]), AgentResult)
    assert isinstance(cli(["emit-dict", "--json"]), AgentResult)
    capsys.readouterr()

    # args=None ([project.scripts] / sys.exit(cli())) normalizes non-int returns (including bool) to None
    for argv, expected in (
        (["entry", "emit-dict"], None),
        (["entry", "emit-bool"], None),
        (["entry", "emit-code"], 7),
        (["entry", "emit-dict", "--dry-run"], None),
        (["entry", "emit-dict", "--json"], None),
        (["entry", "emit-async-dict"], None),
        (["entry", "emit-async-code"], 9),
    ):
        monkeypatch.setattr(sys, "argv", argv)
        assert cli() == expected
    capsys.readouterr()

    # Inside a running event loop, args=None normalizes identically through _invoke_async
    async def _check_async_entrypoint() -> None:
        for argv, expected in (
            (["entry", "emit-async-dict"], None),
            (["entry", "emit-bool"], None),
            (["entry", "emit-async-code"], 9),
            (["entry", "emit-dict", "--dry-run"], None),
            (["entry", "emit-dict", "--json"], None),
        ):
            monkeypatch.setattr(sys, "argv", argv)
            assert await cli() == expected

    asyncio.run(_check_async_entrypoint())
    capsys.readouterr()


def test_spinner_sync_async_tty_agent_json_and_decorator(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    class FakeTTY(io.StringIO):
        def isatty(self) -> bool:
            return True

    tty_buf = FakeTTY()
    fast_cfg = SpinnerConfig(frames=("-", "\\", "|", "/"), interval=0.005)
    with Spinner("Loading", config=fast_cfg, stream=tty_buf, agent_mode=False) as sp:
        time.sleep(0.02)
        sp.update("Finalizing")
        time.sleep(0.01)
        sp.succeed("Completed cleanly")

    tty_out = tty_buf.getvalue()
    assert "\033[?25l" in tty_out
    assert "\033[?25h" in tty_out
    assert "✔ Completed cleanly" in Colors.strip_ansi(tty_out)

    tty_err_buf = FakeTTY()
    with pytest.raises(ValueError, match="boom"):
        with Spinner("Working", config=fast_cfg, stream=tty_err_buf, agent_mode=False):
            raise ValueError("boom")
    err_tty_out = tty_err_buf.getvalue()
    assert "\033[?25h" in err_tty_out
    assert "✖ Working" in Colors.strip_ansi(err_tty_out)

    agent_buf = FakeTTY()
    with Spinner("Checking", stream=agent_buf, agent_mode=True, show_elapsed=False) as sp2:
        sp2.fail("Check failed")
    agent_out = agent_buf.getvalue()
    assert "\033[?25l" not in agent_out and "\r" not in agent_out
    assert agent_out == "✖ Check failed\n"

    # `@Spinner(...)` directly callable decorator on sync, async, and Command.__call__
    @Spinner("Sync step", show_elapsed=False)
    def compute_double(x: int) -> int:
        return x * 2

    @Spinner("Async step", show_elapsed=False)
    async def async_triple(x: int) -> int:
        await asyncio.sleep(0)
        return x * 3

    non_tty_err = io.StringIO()
    monkeypatch.setattr(sys, "stderr", non_tty_err)
    assert compute_double(21) == 42
    assert asyncio.run(async_triple(7)) == 21
    assert "✔ Sync step" in non_tty_err.getvalue()
    assert "✔ Async step" in non_tty_err.getvalue()

    class SpinCommand(Command):
        """Command decorated with @Spinner that also uses cli.spinner().

        Args:
            target: Target artifact name.
        """

        name = "spin"

        @Spinner("Building target", show_elapsed=False)
        async def __call__(self, target: str) -> str:
            assert self.cli is not None
            async with self.cli.spinner("Uploading target", show_elapsed=False) as sub_sp:
                await asyncio.sleep(0)
                sub_sp.succeed(f"Uploaded {target}")
            return target

    spin_specs = SpinCommand().get_parameter_specs()
    assert [s.name for s in spin_specs] == ["target"]
    assert spin_specs[0].docstring == "Target artifact name."

    spin_cli = Cli(prog="spintool", commands=[SpinCommand], enable_agent_flags=True)
    json_res = spin_cli(["spin", "wheel.whl", "--json"])
    assert isinstance(json_res, AgentResult) and json_res.ok is True and json_res.result == "wheel.whl"
    msg_texts = [m.text for m in json_res.messages]
    assert "Uploaded wheel.whl" in msg_texts and "Building target" in msg_texts
    capsys.readouterr()
