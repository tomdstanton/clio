r"""Zero-thread, TTY-gated, cadence-throttled terminal progress bar (`Progress`, `ProgressConfig`)."""

import os
import shutil
import sys
import time
import types
from collections.abc import Callable, Iterable, Iterator, Sized
from contextvars import Token
from dataclasses import dataclass
from typing import IO, Any, ClassVar, Self

from clio.agent import AgentResult, StreamIO
from clio.color import Colors, Style
from clio.spinner import Spinner


@dataclass(frozen=True, slots=True)
class ProgressConfig:
    r"""Visual and cadence settings for a terminal [`Progress`][clio.progress.Progress] bar.

    Attributes:
        bar_width (int): Maximum bar glyph width in terminal columns (defaults to `24`).
        fill_char (str): Glyph used for completed progress segments (defaults to `"━"`).
        head_char (str): Glyph rendered at the active leading edge of an incomplete bar (defaults to `"╺"`).
        empty_char (str): Glyph used for remaining progress segments (defaults to `"─"`).
        min_interval_s (float): Minimum redraw interval in seconds (defaults to `0.05` = 20 Hz).
        fill_style (Style): ANSI style for completed bar segments.
        empty_style (Style): ANSI style for remaining bar segments.
        pct_style (Style): ANSI style for the percentage or primary counter.

    Examples:
        ```python
        from clio.progress import Progress, ProgressConfig

        cfg = ProgressConfig(bar_width=30, fill_char="█", head_char="", empty_char="░")
        with Progress("Indexing", total=100, config=cfg) as bar:
            bar.update(50)
        ```
    """

    DEFAULT_FILL_STYLE: ClassVar[Style] = Style(fg=Colors.CYAN, bold=True)
    DEFAULT_EMPTY_STYLE: ClassVar[Style] = Style(dim=True)
    DEFAULT_PCT_STYLE: ClassVar[Style] = Style(bold=True)
    DEFAULT: ClassVar[ProgressConfig]

    bar_width: int = 24
    fill_char: str = "━"
    head_char: str = "╺"
    empty_char: str = "─"
    min_interval_s: float = 0.05
    fill_style: Style = DEFAULT_FILL_STYLE
    empty_style: Style = DEFAULT_EMPTY_STYLE
    pct_style: Style = DEFAULT_PCT_STYLE


ProgressConfig.DEFAULT = ProgressConfig()


class Progress[T = Any]:
    r"""Synchronous, zero-thread terminal progress bar supporting `with` and `for` iteration.

    Renders strictly inside [`update`][clio.progress.Progress.update] with no background thread,
    gating redraws through a monotonic `time.perf_counter_ns()` cadence check before any string
    formatting or ANSI styling. Automatically disables itself (becoming a silent zero-allocation
    no-op) when the target stream is not an interactive TTY, when `TERM=dumb`, in `CLIO_AGENT=1`
    mode, or during `--json` capture, while continuing to render on a live TTY `stderr` even when
    `stdin` or `stdout` is piped.

    Examples:
        Callback-driven byte progress:

        ```python
        from clio.progress import Progress

        with Progress("Downloading", total=1024, unit="B") as bar:
            bar.update(advance=512)
            bar.update(advance=512)
        ```

        Wrapping an iterable directly:

        ```python
        from clio.progress import Progress

        for item in Progress("Processing", ["a", "b", "c"]):
            ...
        ```
    """

    _BYTE_UNITS: ClassVar[tuple[str, ...]] = ("B", "KiB", "MiB", "GiB", "TiB")

    __slots__ = (
        "_active",
        "_completed",
        "_config",
        "_description",
        "_drawn_once",
        "_empty_pfx",
        "_enabled",
        "_fill_pfx",
        "_iterable",
        "_last_draw_ns",
        "_last_drawn_completed",
        "_last_frame",
        "_meta_pfx",
        "_min_interval_ns",
        "_paused_spinner",
        "_pct_pfx",
        "_rst",
        "_start_ns",
        "_stream",
        "_term_cols",
        "_total",
        "_transient",
        "_unit",
        "_writer_token",
    )

    def __init__(
        self,
        description: str = "",
        iterable: Iterable[T] | None = None,
        *,
        total: int | None = None,
        unit: str = "",
        transient: bool = True,
        min_interval_s: float | None = None,
        config: ProgressConfig = ProgressConfig.DEFAULT,
        stream: IO[Any] | None = None,
        agent_mode: bool | None = None,
        enabled: bool = True,
    ) -> None:
        r"""Initialize a terminal progress bar.

        Args:
            description (str): Short label displayed at the start of the progress line.
            iterable (Iterable[T] | None): Optional iterable wrapped when iterating with `for`.
            total (int | None): Total expected units (`None` for indeterminate progress, or auto-detected
                from `len(iterable)` when `iterable` is sized).
            unit (str): Unit suffix (`"B"` enables automatic `B`/`KiB`/`MiB`/`GiB` scaling and byte speed).
            transient (bool): When `True` (default), erase the bar cleanly on exit; when `False`,
                leave the completed bar on its own line.
            min_interval_s (float | None): Minimum seconds between redraws (defaults to `config.min_interval_s`).
            config (ProgressConfig): Bar glyphs, width, styles, and default cadence.
            stream (IO[Any] | None): Target stream (defaults to `sys.stderr`).
            agent_mode (bool | None): Override `CLIO_AGENT=1` detection when provided.
            enabled (bool): Set `False` to force a silent no-op regardless of TTY status.
        """
        target_stream: IO[Any] = sys.stderr if stream is None else stream
        is_agent = AgentResult.detect_agent_mode() if agent_mode is None else agent_mode
        self._stream: IO[Any] = target_stream
        self._enabled: bool = bool(
            enabled
            and not AgentResult.is_capturing()
            and not is_agent
            and os.environ.get("TERM") != "dumb"
            and hasattr(target_stream, "isatty")
            and target_stream.isatty()
        )
        self._description: str = description
        self._iterable: Iterable[T] | None = iterable
        if total is None and isinstance(iterable, Sized):
            total = len(iterable)
        self._total: int | None = total
        self._unit: str = unit
        self._transient: bool = transient
        self._config: ProgressConfig = config
        eff_interval = config.min_interval_s if min_interval_s is None else max(0.0, min_interval_s)
        self._min_interval_ns: int = int(eff_interval * 1_000_000_000.0)
        self._completed: int = 0
        self._active: bool = False
        self._start_ns: int = 0
        self._last_draw_ns: int = 0
        self._last_drawn_completed: int = -1
        self._drawn_once: bool = False
        self._last_frame: str = ""
        self._term_cols: int = 80
        self._fill_pfx: str = ""
        self._empty_pfx: str = ""
        self._pct_pfx: str = ""
        self._meta_pfx: str = ""
        self._rst: str = ""
        self._paused_spinner: Spinner | None = None
        self._writer_token: Token[Callable[[str], None] | None] | None = None

    @property
    def enabled(self) -> bool:
        r"""Whether this progress bar is active on an interactive terminal.

        Callers can check `bar.enabled` to pass `None` callbacks into hot loops when disabled.
        """
        return self._enabled

    @property
    def completed(self) -> int:
        r"""Current completed count recorded on this progress bar."""
        return self._completed

    @property
    def total(self) -> int | None:
        r"""Target total count, or `None` when indeterminate."""
        return self._total

    @classmethod
    def _format_bytes(cls, value: float) -> str:
        val = max(0.0, float(value))
        units = cls._BYTE_UNITS
        idx = 0
        last = len(units) - 1
        while val >= 1024.0 and idx < last:
            val /= 1024.0
            idx += 1
        if idx == 0:
            return f"{int(val)} B"
        return f"{val:.1f} {units[idx]}"

    @staticmethod
    def _format_duration(seconds: float) -> str:
        secs = max(0.0, seconds)
        if secs < 60.0:
            return f"{secs:.1f}s"
        total_s = int(secs)
        mins, rem_s = divmod(total_s, 60)
        if mins < 60:
            return f"{mins}m{rem_s:02d}s"
        hours, rem_m = divmod(mins, 60)
        return f"{hours}h{rem_m:02d}m"

    @staticmethod
    def _resolve_columns() -> int:
        env_cols = os.environ.get("COLUMNS")
        if env_cols is not None:
            try:
                parsed = int(env_cols)
                if parsed > 0:
                    return max(20, parsed)
            except ValueError:
                pass
        return max(20, shutil.get_terminal_size((80, 20)).columns)

    @staticmethod
    def _truncate_text(text: str, max_len: int) -> str:
        if max_len <= 0:
            return ""
        if len(text) <= max_len:
            return text
        return "…" if max_len == 1 else f"{text[: max_len - 1]}…"

    def _style_segment(self, prefix: str, text: str) -> str:
        return f"{prefix}{text}{self._rst}" if prefix else text

    def _write_above(self, text: str) -> None:
        try:
            if self._drawn_once and self._last_frame:
                StreamIO.write(f"\r\033[2K{text}\n\r\033[2K{self._last_frame}", self._stream, end=b"")
            else:
                StreamIO.write(f"\r\033[2K{text}", self._stream)
        except OSError:
            pass

    def _render_bar(self, ratio: float, bar_w: int) -> str:
        cfg = self._config
        filled = int(ratio * bar_w)
        if filled >= bar_w:
            return self._style_segment(self._fill_pfx, cfg.fill_char * bar_w)
        head = cfg.head_char if bar_w > filled else ""
        empty_n = max(0, bar_w - filled - len(head))
        fill_part = self._style_segment(self._fill_pfx, f"{cfg.fill_char * filled}{head}")
        if empty_n == 0:
            return fill_part
        return f"{fill_part}{self._style_segment(self._empty_pfx, cfg.empty_char * empty_n)}"

    def _draw(self, now_ns: int) -> None:
        max_cols = max(19, self._term_cols - 1)
        elapsed_s = max(0.0, (now_ns - self._start_ns) / 1_000_000_000.0)
        rate = (self._completed / elapsed_s) if elapsed_s >= 0.05 else 0.0
        desc = self._description
        total = self._total

        if total is not None and total > 0:
            ratio = min(1.0, self._completed / total)
            pct_txt = f"{int(ratio * 100):3d}%"
            if self._unit == "B":
                count_txt = f"{self._format_bytes(self._completed)}/{self._format_bytes(total)}"
            else:
                unit_sfx = f" {self._unit}" if self._unit else ""
                count_txt = f"{self._completed:,}/{total:,}{unit_sfx}"
            meta_parts: list[str] = [self._format_duration(elapsed_s)]
            if self._unit == "B" and rate > 0.0:
                meta_parts.append(f"{self._format_bytes(rate)}/s")
            if 0 < self._completed < total and rate > 0.0:
                meta_parts.append(f"ETA {self._format_duration((total - self._completed) / rate)}")
            meta_txt = " · ".join(meta_parts)

            bar_w = self._config.bar_width
            show_meta = True
            show_count = True
            desc_w = len(desc) + 2 if desc else 0
            count_w = 2 + len(count_txt)
            meta_w = 2 + len(meta_txt)
            pct_w = 2 + len(pct_txt)

            if desc_w + bar_w + pct_w + count_w + meta_w > max_cols:
                show_meta = False
                meta_w = 0
            if desc_w + bar_w + pct_w + count_w > max_cols:
                excess = desc_w + bar_w + pct_w + count_w - max_cols
                bar_w -= min(excess, max(0, bar_w - 8))
            if desc_w + bar_w + pct_w + count_w > max_cols:
                show_count = False
                count_w = 0
            if desc_w + bar_w + pct_w > max_cols and desc:
                desc = self._truncate_text(desc, max_cols - (bar_w + pct_w) - 2)
                desc_w = len(desc) + 2 if desc else 0
            if desc_w + bar_w + pct_w > max_cols:
                bar_w = max(4, max_cols - desc_w - pct_w)

            parts: list[str] = []
            if desc:
                parts.append(desc)
            parts.append(self._render_bar(ratio, bar_w))
            parts.append(self._style_segment(self._pct_pfx, pct_txt))
            if show_count:
                parts.append(self._style_segment(self._meta_pfx, count_txt))
            if show_meta:
                parts.append(self._style_segment(self._meta_pfx, meta_txt))
            frame = "  ".join(parts)
        else:
            if self._unit == "B":
                count_txt = self._format_bytes(self._completed)
            else:
                unit_sfx = f" {self._unit}" if self._unit else ""
                count_txt = f"{self._completed:,}{unit_sfx}"
            meta_parts = []
            if rate > 0.0:
                meta_parts.append(f"{self._format_bytes(rate)}/s" if self._unit == "B" else f"{rate:,.1f}/s")
            meta_parts.append(self._format_duration(elapsed_s))
            meta_txt = " · ".join(meta_parts)

            show_meta = True
            total_w = (len(desc) + 2 if desc else 0) + len(count_txt) + 2 + len(meta_txt)
            if total_w > max_cols:
                show_meta = False
                total_w = (len(desc) + 2 if desc else 0) + len(count_txt)
            if total_w > max_cols and desc:
                desc = self._truncate_text(desc, max_cols - len(count_txt) - 2)

            parts = []
            if desc:
                parts.append(desc)
            parts.append(self._style_segment(self._pct_pfx, count_txt))
            if show_meta:
                parts.append(self._style_segment(self._meta_pfx, meta_txt))
            frame = "  ".join(parts)

        try:
            StreamIO.write(f"\r\033[2K{frame}", self._stream, end=b"")
        except OSError:
            return
        self._last_frame = frame
        self._last_draw_ns = now_ns
        self._last_drawn_completed = self._completed
        self._drawn_once = True

    def clear(self) -> None:
        r"""Erase the currently displayed progress line from the terminal."""
        if not self._enabled or not self._active:
            return
        self._last_frame = ""
        try:
            StreamIO.write(b"\r\033[2K", self._stream, end=b"")
        except OSError:
            pass

    def update(
        self,
        completed: int | None = None,
        *,
        advance: int = 0,
        total: int | None = None,
        description: str | None = None,
    ) -> None:
        r"""Advance or set progress and redraw when the cadence interval has elapsed.

        When [`enabled`][clio.progress.Progress.enabled] is `False`, returns immediately with
        zero formatting or I/O. Always renders on the first tick and when `completed >= total`.

        Args:
            completed (int | None): Absolute completed count (overrides `advance` when provided).
            advance (int): Incremental count to add when `completed` is `None`.
            total (int | None): Optional updated total count (allows promoting an indeterminate
                bar once a total becomes known).
            description (str | None): Optional updated description label.
        """
        if not self._enabled:
            return
        if completed is not None:
            self._completed = max(0, completed)
        elif advance:
            self._completed = max(0, self._completed + advance)
        if total is not None:
            self._total = total
        if description is not None:
            self._description = description
        if not self._active:
            return

        now_ns = time.perf_counter_ns()
        is_done = self._total is not None and self._total > 0 and self._completed >= self._total
        if self._drawn_once and not is_done and (now_ns - self._last_draw_ns) < self._min_interval_ns:
            return
        self._draw(now_ns)

    def __enter__(self) -> Self:
        r"""Cache terminal settings, pause any outer `Spinner`, and activate the progress bar.

        Returns:
            Self: Active progress bar instance.
        """
        if not self._enabled:
            return self
        self._active = True
        self._start_ns = time.perf_counter_ns()
        self._last_draw_ns = 0
        self._last_drawn_completed = -1
        self._drawn_once = False
        self._last_frame = ""
        self._term_cols = self._resolve_columns()

        with Colors.for_stream(self._stream):
            use_color = Colors.is_enabled()
        if use_color:
            self._fill_pfx = self._config.fill_style.prefix
            self._empty_pfx = self._config.empty_style.prefix
            self._pct_pfx = self._config.pct_style.prefix
            self._meta_pfx = Colors.DIM
            self._rst = Colors.RESET
        else:
            self._fill_pfx = ""
            self._empty_pfx = ""
            self._pct_pfx = ""
            self._meta_pfx = ""
            self._rst = ""

        if self._stream is sys.stderr:
            outer = Spinner._ACTIVE.get()
            if outer is not None and outer._interactive and outer._resolve_stream() is sys.stderr:
                outer.pause()
                self._paused_spinner = outer
            self._writer_token = Spinner._LIVE_WRITER.set(self._write_above)
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        r"""Clean up the terminal line (erasing if transient) and resume any outer `Spinner`."""
        if not self._enabled:
            return
        self._active = False
        try:
            if self._writer_token is not None:
                Spinner._LIVE_WRITER.reset(self._writer_token)
                self._writer_token = None
            if self._transient:
                if self._drawn_once:
                    try:
                        StreamIO.write(b"\r\033[2K", self._stream, end=b"")
                    except OSError:
                        pass
            else:
                if not self._drawn_once or self._last_drawn_completed != self._completed:
                    self._draw(time.perf_counter_ns())
                try:
                    StreamIO.write(b"\n", self._stream, end=b"")
                except OSError:
                    pass
        finally:
            if self._paused_spinner is not None:
                self._paused_spinner.resume()
                self._paused_spinner = None

    def __iter__(self) -> Iterator[T]:
        r"""Yield items from the wrapped iterable while advancing progress automatically.

        Yields:
            T: Each item from `iterable` unchanged.

        Raises:
            TypeError: If no `iterable` was supplied to `Progress`.
        """
        if self._iterable is None:
            raise TypeError("Progress requires an iterable to iterate over")
        if not self._enabled:
            yield from self._iterable
            return
        with self:
            self.update(0)
            for item in self._iterable:
                yield item
                self.update(advance=1)
