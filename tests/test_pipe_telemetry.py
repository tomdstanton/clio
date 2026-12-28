r"""Unit tests for POSIX SIGPIPE (141), `Colors.for_stream`, `Spinner(enabled=...)`, and spinner-aware lazy `Cli.msg`."""

import asyncio
import io
import json
import os
import sys
from pathlib import Path
from typing import Any

import pytest

from clio.agent import AgentResult
from clio.cli import Cli
from clio.color import Colors, Style
from clio.command import Command
from clio.runner import Runner
from clio.spinner import Spinner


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

    monkeypatch.setattr(sys, "stdout", _FakeStd(tty=False))
    cli = Cli(prog="pipeapp", commands=[SyncPipe, AsyncPipe], catch_exceptions=(Exception,), enable_agent_flags=True)

    for argv in (["syncpipe"], ["syncpipe", "--json"]):
        with pytest.raises(SystemExit) as exc:
            cli(argv)
        assert exc.value.code == 141

    async def _run_async_pipe(args: list[str]) -> Any:
        return await cli(args)

    for argv in (["asyncpipe"], ["asyncpipe", "--json"]):
        with pytest.raises(SystemExit) as exc:
            asyncio.run(_run_async_pipe(argv))
        assert exc.value.code == 141

    monkeypatch.setattr(sys, "stdout", io.StringIO())
    out_file = tmp_path / "tracked.txt"
    fh: Any = None
    with pytest.raises(SystemExit) as ctx_exc:
        with Cli(prog="pipeapp") as app:
            fh = app.open_file(out_file, "w")
            raise BrokenPipeError(32, "Broken pipe")
    assert ctx_exc.value.code == 141 and fh is not None and fh.closed

    r_fd, w_fd = os.pipe()
    os.close(r_fd)
    monkeypatch.setattr(sys, "stdout", _PipeStdout(w_fd))
    try:
        with pytest.raises(SystemExit) as fd_exc:
            cli(["syncpipe"])
        assert fd_exc.value.code == 141
        assert os.write(w_fd, b"ok") == 2
    finally:
        os.close(w_fd)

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


def test_colors_for_stream_context_and_stderr_parse_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Colors.for_stream isolates ANSI state via ContextVar and colors TTY stderr when stdout is piped."""
    err_tty = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_tty)
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    cyan_style = Style(fg=Colors.CYAN, bold=True)
    assert Colors.is_enabled() is False and "\033[" not in cyan_style("hi")

    with Colors.for_stream("stderr"):
        assert Colors.is_enabled() is True
        assert Colors.ENABLED is False
        assert "\033[36m" in Colors.cyan("stage")
        assert "\033[1m" in cyan_style("hi")
        assert "\033[36m" in Colors.style("ok", fg=Colors.CYAN)
        assert "\033[36m" in Colors.box("body", title="Info", title_style=cyan_style)
    assert Colors.is_enabled() is False

    # Direct stream object and NO_COLOR / TERM=dumb overrides (even when Colors.ENABLED started True)
    with Colors.for_stream(err_tty):
        assert Colors.is_enabled() is True

    monkeypatch.setattr(Colors, "ENABLED", True)
    monkeypatch.setenv("NO_COLOR", "1")
    with Colors.for_stream("stderr"):
        assert Colors.is_enabled() is False
        assert Colors.cyan("plain") == "plain"
    assert Colors.is_enabled() is True

    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "dumb")
    with Colors.for_stream("stderr"):
        assert Colors.is_enabled() is False
    assert Colors.is_enabled() is True

    # Non-TTY stderr keeps Colors disabled when Colors.ENABLED is False
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.setattr(sys, "stderr", _FakeStd(tty=False))
    with Colors.for_stream("stderr"):
        assert Colors.is_enabled() is False

    # ParseError on live TTY stderr renders ANSI colors even when stdout is piped (Colors.ENABLED=False)
    err_parse = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_parse)
    monkeypatch.setenv("COLUMNS", "100")

    def build(target: str) -> str:
        return target

    cli = Cli(prog="tool", commands=[build], agent_mode=False)
    with pytest.raises(SystemExit) as p_exc:
        cli(["biuld"])
    assert p_exc.value.code == 2
    parse_raw = err_parse.buffer.getvalue().decode("utf-8")
    assert "\033[" in parse_raw and "build" in Colors.strip_ansi(parse_raw)


def test_spinner_disabled_noop_and_lazy_msg_coordination(monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify Spinner(enabled=False) is a complete no-op and Cli.msg coordinates with active spinners and colors."""
    monkeypatch.setattr(Colors, "ENABLED", False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    err_tty = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_tty)

    # 1. Spinner(enabled=False) & @Spinner(enabled=False): zero stderr output and safe no-op methods
    cli = Cli(prog="demo", agent_mode=False)
    with cli.spinner("Silent", enabled=False) as sp:
        sp.update("Still silent")
        sp.succeed("Done silently")
    assert err_tty.buffer.getvalue() == b""

    @Spinner("Decorated", enabled=False)
    def sync_noop(x: int) -> int:
        return x + 1

    @Spinner("AsyncDecorated", enabled=False)
    async def async_noop(x: int) -> int:
        await asyncio.sleep(0)
        return x + 2

    assert sync_noop(1) == 2 and asyncio.run(async_noop(1)) == 3
    assert err_tty.buffer.getvalue() == b""

    # 2. Lazy Cli.msg skips callable when not verbose; evaluates under Colors.for_stream("stderr") when verbose
    called = 0

    def _build_line() -> str:
        nonlocal called
        called += 1
        return f"  {Colors.cyan('filter')}  3.20 s"

    cli.verbose = False
    cli.msg(_build_line)
    assert called == 0 and err_tty.buffer.getvalue() == b""

    cli.verbose = True
    with cli.spinner("Piped stage", enabled=False) as sp_off:
        sp_off.update("step 1")
        cli.msg(_build_line)
    piped_raw = err_tty.buffer.getvalue().decode("utf-8")
    assert called == 1 and "\033[36m" in piped_raw and "\r\033[2K" not in piped_raw and "✔" not in piped_raw

    # 3. Interactive Spinner: Cli.msg auto-clears/locks active spinner line; spinner frames & completion get TTY color
    err_live = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_live)
    with cli.spinner("Working") as sp_live:
        sp_live.update("Working · step")
        cli.msg(lambda: f"  {Colors.cyan('step')}  12.0 ms")
    live_raw = err_live.buffer.getvalue().decode("utf-8")
    assert "\r\033[2K  \033[36mstep\033[0m  12.0 ms" in live_raw
    assert "\033[1;32m✔\033[0m Working · step" in live_raw

    # 4. Agent mode disables TTY color in lazy Cli.msg
    err_agent = _FakeStd(tty=True)
    monkeypatch.setattr(sys, "stderr", err_agent)
    agent_cli = Cli(prog="demo", agent_mode=True)
    agent_cli.verbose = True
    agent_cli.msg(lambda: Colors.cyan("plain"))
    assert "\033[" not in err_agent.buffer.getvalue().decode("utf-8")

    # 5. Under --json capture: Spinner(enabled=False) records nothing; AgentResult.is_capturing() is True; lazy msg captured
    out_buf = _FakeStd(tty=False)
    monkeypatch.setattr(sys, "stdout", out_buf)

    class JsonCmd(Command):
        """Test JSON capture with disabled spinner and lazy msg."""

        name = "run"

        def __call__(self) -> dict[str, bool]:
            assert AgentResult.is_capturing() is True
            with self.cli.spinner("Suppressed", enabled=False) as s:
                s.update("ignored")
            self.cli.msg(lambda: Colors.cyan("captured step"))
            return {"ok": True}

    jcli = Cli(prog="japp", commands=[JsonCmd], enable_agent_flags=True, agent_mode=False)
    assert AgentResult.is_capturing() is False
    jcli(["run", "-V", "--json"])
    payload = json.loads(out_buf.buffer.getvalue().decode("utf-8"))
    assert payload["ok"] is True
    assert payload["messages"] == [{"level": "info", "text": "captured step"}]
