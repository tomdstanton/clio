r"""Tests for zero-thread `Progress`, `Spinner(..., transient=True)`, and live `stderr` coordination."""

import io
import json
import sys
import time

import pytest

from clio.cli import Cli
from clio.color import Colors
from clio.command import Command
from clio.progress import Progress, ProgressConfig
from clio.spinner import Spinner, SpinnerConfig


class _FakeTTY(io.StringIO):
    def isatty(self) -> bool:
        return True


def test_progress_disabled_fast_path_and_gating(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")

    non_tty = io.StringIO()
    bar_non_tty = Progress("Downloading", total=100, stream=non_tty)
    assert bar_non_tty.enabled is False
    with bar_non_tty as b:
        b.update(50)
        b.clear()
    assert non_tty.getvalue() == ""
    assert bar_non_tty.completed == 0

    tty = _FakeTTY()
    assert Progress("Off", total=10, stream=tty, enabled=False).enabled is False
    assert Progress("Agent", total=10, stream=tty, agent_mode=True).enabled is False

    monkeypatch.setenv("TERM", "dumb")
    assert Progress("Dumb", total=10, stream=tty).enabled is False
    monkeypatch.setenv("TERM", "xterm-256color")

    # Iterable passthrough when disabled and TypeError when iterable omitted
    assert list(Progress("Load", [1, 2, 3], stream=non_tty)) == [1, 2, 3]
    assert non_tty.getvalue() == ""
    with pytest.raises(TypeError, match="iterable"):
        list(Progress("Missing", stream=non_tty))

    # --json capture disables Progress even when sys.stderr is a live TTY
    monkeypatch.setattr(sys, "stderr", tty)

    class JsonProgCmd(Command):
        """Test JSON capture suppresses Progress."""

        name = "run"

        def __call__(self) -> dict[str, bool]:
            assert self.cli is not None
            with self.cli.progress("Chunking", total=4) as bar:
                active = bar.enabled
                bar.update(4)
            return {"bar_enabled": active}

    out_buf = io.BytesIO()

    class _FakeOut(io.TextIOWrapper):
        pass

    old_out = sys.stdout
    try:
        sys.stdout = _FakeOut(out_buf, encoding="utf-8")
        Cli(prog="pjson", commands=[JsonProgCmd], enable_agent_flags=True).run(["run", "--json"])
        sys.stdout.flush()
        payload = json.loads(out_buf.getvalue())
    finally:
        sys.stdout = old_out
    assert payload["result"] == {"bar_enabled": False}
    assert payload["messages"] == []
    assert tty.getvalue() == ""


def test_progress_known_total_bytes_units_width_and_transient(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "100")
    monkeypatch.setattr(Colors, "ENABLED", False)  # simulates piped stdout with live TTY stderr

    # Byte scaling + transient erase + ANSI styling on live TTY stderr
    tty = _FakeTTY()
    with Progress("Fetching archive", total=2 * 1024 * 1024, unit="B", min_interval_s=0.0, stream=tty) as bar:
        assert bar.enabled is True and bar.total == 2 * 1024 * 1024
        bar._start_ns -= 500_000_000  # deterministic 0.5s elapsed for rate/ETA
        bar.update(advance=1024 * 1024)
        bar.update(2 * 1024 * 1024)
        assert bar.completed == 2 * 1024 * 1024

    raw = tty.getvalue()
    assert "\033[" in raw  # colored via Colors.for_stream(tty) even though Colors.ENABLED is False
    assert raw.endswith("\r\033[2K")  # transient=True erases cleanly on exit
    plain = Colors.strip_ansi(raw)
    assert "Fetching archive" in plain
    assert "50%" in plain and "1.0 MiB/2.0 MiB" in plain and "MiB/s" in plain and "ETA" in plain
    assert "100%" in plain and "2.0 MiB/2.0 MiB" in plain

    # Non-transient persists completed bar with trailing newline + custom unit + iterable mode
    monkeypatch.setenv("NO_COLOR", "1")
    tty_keep = _FakeTTY()
    cfg = ProgressConfig(bar_width=16, fill_char="#", head_char="", empty_char=".")
    items = list(
        Progress(
            "Aligning", [10, 20, 30], unit="seqs", transient=False, min_interval_s=0.0, config=cfg, stream=tty_keep
        )
    )
    assert items == [10, 20, 30]
    keep_out = tty_keep.getvalue()
    assert "\033[1" not in keep_out  # NO_COLOR respected
    assert keep_out.endswith("\n")
    assert "3/3 seqs" in keep_out and "################" in keep_out

    # Narrow terminal width never overflows COLUMNS - 1
    monkeypatch.setenv("COLUMNS", "36")
    tty_narrow = _FakeTTY()
    with Progress("Very long pipeline stage description", total=100, min_interval_s=0.0, stream=tty_narrow) as nb:
        nb.update(40)
    frames = [Colors.strip_ansi(seg) for seg in tty_narrow.getvalue().split("\r\033[2K") if seg]
    assert frames and all(len(f) <= 35 for f in frames)


def test_progress_indeterminate_promotion_clear_and_throttle(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "90")

    # Indeterminate stream -> dynamic total promotion -> clear()
    tty = _FakeTTY()
    with Progress("Streaming", unit="rows", min_interval_s=0.0, stream=tty) as bar:
        bar._start_ns -= 200_000_000
        bar.update(advance=500)
        bar.update(description="Finishing", total=1000, completed=1000)
        bar.clear()
    out = tty.getvalue()
    assert "500 rows" in out and "/s" in out
    assert "Finishing" in out and "100%" in out and "1,000/1,000 rows" in out

    # Cadence throttle: 10s interval skips intermediate ticks, still draws first and final ticks
    tty_thr = _FakeTTY()
    with Progress("Fast loop", total=50, min_interval_s=10.0, transient=False, stream=tty_thr) as tbar:
        for i in range(1, 51):
            tbar.update(i)
    drawn = [seg for seg in tty_thr.getvalue().rstrip("\n").split("\r\033[2K") if seg]
    assert len(drawn) == 2
    assert "1/50" in drawn[0] and "50/50" in drawn[1]

    # Duration formatting across seconds, minutes, hours & byte unit scaling
    assert Progress._format_duration(3.2) == "3.2s"
    assert Progress._format_duration(125.0) == "2m05s"
    assert Progress._format_duration(3725.0) == "1h02m"
    assert Progress._format_bytes(512) == "512 B"
    assert Progress._format_bytes(1536) == "1.5 KiB"


def test_spinner_transient_and_nested_progress_msg_coordination(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("CLIO_AGENT", raising=False)
    monkeypatch.setenv("NO_COLOR", "1")
    monkeypatch.setenv("TERM", "xterm-256color")
    monkeypatch.setenv("COLUMNS", "90")

    fast_cfg = SpinnerConfig(frames=("-", "|"), interval=0.005)
    tty_ok = _FakeTTY()
    with Spinner("Running stage", config=fast_cfg, stream=tty_ok, transient=True):
        time.sleep(0.015)
    ok_out = tty_ok.getvalue()
    assert "\033[?25l" in ok_out and "\033[?25h" in ok_out
    assert "✔" not in ok_out and "Running stage" in ok_out

    # Transient spinner still reports failure with ✖
    tty_err = _FakeTTY()
    with pytest.raises(RuntimeError, match="boom"):
        with Spinner("Failing stage", config=fast_cfg, stream=tty_err, transient=True, show_elapsed=False):
            raise RuntimeError("boom")
    assert "✖ Failing stage" in tty_err.getvalue()

    # @Spinner(..., transient=True) decorator forwards transient
    tty_dec = _FakeTTY()

    @Spinner("Decorated", config=fast_cfg, stream=tty_dec, transient=True)
    def _work() -> int:
        return 7

    assert _work() == 7
    assert "✔" not in tty_dec.getvalue()

    # Nested Cli.spinner + Cli.progress + Cli.msg on live stderr
    live_err = _FakeTTY()
    monkeypatch.setattr(sys, "stderr", live_err)
    cli = Cli(prog="demo", agent_mode=False)
    cli.verbose = True

    with cli.spinner("Pipeline", config=fast_cfg, transient=True) as sp:
        time.sleep(0.015)
        with cli.progress("Tiling", total=4, min_interval_s=0.0) as bar:
            assert sp._paused_count == 1
            bar.update(2)
            cli.msg("completed tile 2")
            time.sleep(0.015)
            bar.update(4)
        assert sp._paused_count == 0

    rendered = live_err.getvalue()
    assert "50%" in rendered and "completed tile 2\n" in rendered and "100%" in rendered
    assert "✔" not in rendered
