r"""Unit tests for POSIX SIGPIPE (141), TTY-`stderr` coloring, `emit_step`, `emit_box`, and `live_status`."""

import asyncio
import io
import json
import os
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from clio.agent import AgentResult
from clio.cli import Cli
from clio.color import Colors
from clio.command import Command
from clio.runner import Runner


class _FakeStd:
    """Minimal stream stand-in exposing `.buffer` and configurable `isatty()`, with no `fileno()`."""

    def __init__(self, *, tty: bool = False) -> None:
        self.buffer = io.BytesIO()
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty

    def flush(self) -> None:
        self.buffer.flush()


class _PipeStdout:
    """Wrapper around a real OS file descriptor for testing `os.dup2` SIGPIPE silencing safely."""

    def __init__(self, fd: int) -> None:
        self._fd = fd

    def fileno(self) -> int:
        return self._fd


@dataclass(frozen=True, slots=True)
class _FakeStepEvent:
    step: str
    elapsed_s: float
    metrics: dict[str, Any] = field(default_factory=dict)


def test_broken_pipe_exits_141_across_run_async_context_and_runner(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify BrokenPipeError exits cleanly with POSIX SIGPIPE code 141 across all entrypoints."""

    class SyncPipe(Command):
        """Raise BrokenPipeError synchronously."""

        name = "syncpipe"

        def __call__(self) -> None:
            raise BrokenPipeError(32, "Broken pipe")

    class AsyncPipe(Command):
        """Raise BrokenPipeError asynchronously."""

        name = "asyncpipe"

        async def __call__(self) -> None:
            await asyncio.sleep(0)
            raise BrokenPipeError(32, "Broken pipe")

    # 1. Fake BytesIO stdout (no fileno) + catch_exceptions=(Exception,) must still exit 141
    monkeypatch.setattr(sys, "stdout", _FakeStd(tty=False))
    cli = Cli(prog="pipeapp", commands=[SyncPipe, AsyncPipe], catch_exceptions=(Exception,), enable_agent_flags=True)

    for argv in (["syncpipe"], ["syncpipe", "--json"]):
        with pytest.raises(SystemExit) as exc:
            cli.run(argv)
        assert exc.value.code == 141

    for argv in (["asyncpipe"], ["asyncpipe", "--json"]):
        with pytest.raises(SystemExit) as exc:
            asyncio.run(cli.run_async(argv))
        assert exc.value.code == 141

    # 2. StringIO stdout (fileno raises io.UnsupportedOperation) inside `with Cli(...)` context manager
    monkeypatch.setattr(sys, "stdout", io.StringIO())
    out_file = tmp_path / "tracked.txt"
    fh: Any = None
    with pytest.raises(SystemExit) as ctx_exc:
        with Cli(prog="pipeapp") as app:
            fh = app.open_file(out_file, "w")
            raise BrokenPipeError(32, "Broken pipe")
    assert ctx_exc.value.code == 141 and fh is not None and fh.closed

    # 3. Real OS file descriptor stdout redirected safely via os.dup2 without leaking fds
    r_fd, w_fd = os.pipe()
    os.close(r_fd)
    monkeypatch.setattr(sys, "stdout", _PipeStdout(w_fd))
    try:
        with pytest.raises(SystemExit) as fd_exc:
            cli.run(["syncpipe"])
        assert fd_exc.value.code == 141
        # After dup2 to os.devnull, writing to w_fd no longer raises BrokenPipeError
        assert os.write(w_fd, b"ok") == 2
    finally:
        os.close(w_fd)

    # 4. Runner.main catches BrokenPipeError on trailing stdout write too
    script = tmp_path / "emit_mod.py"
    script.write_text("def emit() -> dict[str, int]:\n    return {'x': 1}\n", encoding="utf-8")

    class _FailWriteStd:
        def write(self, _data: Any) -> int:
            raise BrokenPipeError(32, "Broken pipe")

        def flush(self) -> None:
            pass

    monkeypatch.setattr(sys, "stdout", _FailWriteStd())
    with pytest.raises(SystemExit) as run_exc:
        Runner.main([f"{script}:emit"])
    assert run_exc.value.code == 141


def test_tty_stderr_color_context_and_is_capturing(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify is_tty_stderr(), stderr_color(), and AgentResult.is_capturing() across TTY/NO_COLOR/TERM/agent modes."""
    err_tty = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_tty)
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    cli = Cli(prog="demo", agent_mode=False)
    assert AgentResult.is_capturing() is False
    assert cli.is_tty_stderr() is True

    with cli.stderr_color():
        assert Colors.ENABLED is True
    assert Colors.ENABLED is False

    # Agent mode disables TTY stderr and prevents enabling color
    agent_cli = Cli(prog="demo", agent_mode=True)
    assert agent_cli.is_tty_stderr() is False
    with agent_cli.stderr_color():
        assert Colors.ENABLED is False

    # NO_COLOR=1 and TERM=dumb disable color even if Colors.ENABLED started True (e.g. FORCE_COLOR=1 in CI)
    monkeypatch.setattr(Colors, "ENABLED", True)
    monkeypatch.setenv("NO_COLOR", "1")
    with cli.stderr_color():
        assert Colors.ENABLED is False
    assert Colors.ENABLED is True

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    with cli.stderr_color():
        assert Colors.ENABLED is False
    assert Colors.ENABLED is True

    # Non-TTY stderr returns False and keeps Colors.ENABLED unchanged
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.setattr(sys, "stderr", _FakeStd(tty=False))
    assert cli.is_tty_stderr() is False
    with cli.stderr_color():
        assert Colors.ENABLED is False


def test_emit_step_alignment_formatting_emit_box_and_json_capture(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify emit_step alignment, ms/s units, comma integers, emit_box, and --json message capture."""
    err_tty = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_tty)
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    cli = Cli(prog="pipeapp", agent_mode=False)
    # Non-verbose mode is a no-op for emit_step and emit_box
    cli.verbose = False
    cli.emit_step("ignored", 0.1, {"n": 1})
    cli.emit_box("Ignored", ["line"])
    assert err_tty.buffer.getvalue() == b""

    cli.verbose = True
    cli.emit_step("filter", 3.198, {"n_matched": 10321, "flag": True}, prefix="fetch")
    cli.emit_step("download", 182.5731, {"total_bp": 952748517}, prefix="fetch")
    cli.emit_step("ingest", 0.002, {"n_plasmids": 7140}, prefix="extract")
    cli.emit_step("done", 0.05)

    raw = err_tty.buffer.getvalue().decode("utf-8")
    assert "\033[36m" in raw and "\r\033[2K" in raw
    lines = [Colors.strip_ansi(ln) for ln in raw.replace("\r\033[2K", "").splitlines()]
    assert len(lines) == 4
    assert len({ln.index("(") for ln in lines[:3]}) == 1
    assert "3.20 s" in lines[0] and "n_matched=10,321, flag=True" in lines[0]
    assert "182.57 s" in lines[1] and "total_bp=952,748,517" in lines[1]
    assert "2.0 ms" in lines[2] and "n_plasmids=7,140" in lines[2]
    assert "done" in lines[3] and "50.0 ms" in lines[3] and "()" not in lines[3]

    # emit_box respects enabled flag and emits atomic clear + rounded box
    err_box = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_box)
    cli.emit_box("Disabled", ["nope"], enabled=False)
    assert err_box.buffer.getvalue() == b""
    cli.emit_box("Summary", ["Output   : stdout", "Elapsed  : 0.123 s"])
    box_raw = err_box.buffer.getvalue().decode("utf-8")
    assert "\r\033[2K" in box_raw and "Summary" in box_raw and "Output   : stdout" in box_raw

    # Under --json capture, AgentResult.is_capturing() is True, is_tty_stderr() is False, and step goes into messages
    out_buf = _FakeStd(tty=False)
    monkeypatch.setattr(sys, "stdout", out_buf)

    class JsonStepCmd(Command):
        """Emit telemetry inside --json."""

        name = "runstep"

        def __call__(self) -> dict[str, bool]:
            assert AgentResult.is_capturing() is True
            assert self.cli.is_tty_stderr() is False
            self.cli.emit_step("load", 0.25, {"rows": 5000})
            return {"capturing": True}

    jcli = Cli(prog="japp", commands=[JsonStepCmd], enable_agent_flags=True, agent_mode=False)
    jcli.run(["runstep", "-V", "--json"])
    payload = json.loads(out_buf.buffer.getvalue().decode("utf-8"))
    assert payload["ok"] is True and payload["result"] == {"capturing": True}
    assert any("load" in m["text"] and "rows=5,000" in m["text"] for m in payload["messages"])


def test_live_status_piped_and_interactive_tty(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify live_status suppresses spinner when piped or non-TTY and runs spinner on interactive TTY."""
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    # 1. Piped with TTY stderr: spinner suppressed, stage prefix derived from initial label
    err_piped = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_piped)
    cli = Cli(prog="pipeapp", agent_mode=False)
    cli.verbose = False
    with cli.live_status("fetch · resolving", is_piped=True) as (update_fn, on_step):
        assert update_fn is None and on_step is None

    cli.verbose = True
    with cli.live_status("fetch · resolving", is_piped=True) as (update_fn, on_step):
        assert update_fn is None and on_step is not None
        on_step(_FakeStepEvent("filter", 0.015, {"n_hits": 1200}))
    piped_txt = Colors.strip_ansi(err_piped.buffer.getvalue().decode("utf-8"))
    assert "fetch · filter" in piped_txt and "n_hits=1,200" in piped_txt and "\033[?25l" not in piped_txt

    # 2. Non-TTY stderr (not piped): spinner suppressed and no stage prefix
    err_plain = _FakeStd(tty=False)
    monkeypatch.setattr(sys, "stderr", err_plain)
    with cli.live_status("fetch · resolving", is_piped=False) as (update_fn, on_step):
        assert update_fn is None and on_step is not None
        on_step(_FakeStepEvent("filter", 0.015, {"n_hits": 42}))
    plain_txt = err_plain.buffer.getvalue().decode("utf-8")
    assert "fetch · filter" not in plain_txt and "filter" in plain_txt and "\r\033[2K" not in plain_txt

    # 3. Interactive TTY stderr (not piped): runs spinner, updates message, and emits unprefixed verbose step
    err_tty = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_tty)
    with cli.live_status("extract · starting", is_piped=False) as (update_fn, on_step):
        assert update_fn is not None and on_step is not None
        update_fn("extract · scanning")
        on_step(_FakeStepEvent("genes", 0.025, {"n_orfs": 2500}))
    tty_txt = Colors.strip_ansi(err_tty.buffer.getvalue().decode("utf-8"))
    assert "genes" in tty_txt and "n_orfs=2,500" in tty_txt and "genes · complete" in tty_txt
