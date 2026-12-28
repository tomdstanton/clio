r"""Terminal progress spinner (`Spinner`, `SpinnerConfig`) supporting `with`, `async with`, and `@Spinner(...)`."""

import functools
import inspect
import os
import sys
import threading
import time
import types
from collections.abc import Callable
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import IO, Any, ClassVar, Self, cast

from clio.agent import AgentMessage, AgentResult, StreamIO
from clio.color import Colors, Style


@dataclass(frozen=True, slots=True)
class SpinnerConfig:
    r"""Visual settings for a terminal [`Spinner`][clio.spinner.Spinner].

    Attributes:
        frames (tuple[str, ...]): Animation frames cycled in order while the spinner is running.
        interval (float): Delay between animation frames in seconds (defaults to `0.08`).
        success_symbol (str): Symbol printed when the block succeeds (defaults to `"✔"`).
        error_symbol (str): Symbol printed when an exception or `fail()` occurs (defaults to `"✖"`).
        style (Style): Terminal color/style applied to active animation frames.

    Examples:
        ```python
        from clio.color import Colors, Style
        from clio.spinner import Spinner, SpinnerConfig

        ascii_cfg = SpinnerConfig(
            frames=("-", "\\", "|", "/"),
            success_symbol="[OK]",
            error_symbol="[ERR]",
            style=Style(fg=Colors.GREEN, bold=True),
        )
        with Spinner("Indexing files", config=ascii_cfg):
            ...
        ```
    """

    DEFAULT_STYLE: ClassVar[Style] = Style(fg=Colors.CYAN, bold=True)
    DEFAULT: ClassVar[SpinnerConfig]

    frames: tuple[str, ...] = ("⠋", "⠙", "⠹", "⠸", "⠼", "⠴", "⠦", "⠧", "⠇", "⠏")
    interval: float = 0.08
    success_symbol: str = "✔"
    error_symbol: str = "✖"
    style: Style = DEFAULT_STYLE


SpinnerConfig.DEFAULT = SpinnerConfig()


class Spinner:
    r"""Terminal activity spinner that works with `with`, `async with`, and `@Spinner(...)`.

    Runs a lightweight background daemon thread while active, hides/restores the cursor
    safely, and prints a final status line with elapsed time when finished. Automatically
    disables animation when output is piped, when `CLIO_AGENT=1` is set, or during `--json`
    runs (recording a single clean status message instead).

    Examples:
        Context manager with live status updates:

        ```python
        from clio.spinner import Spinner

        with Spinner("Downloading archive") as sp:
            sp.update("Extracting files")
            sp.succeed("Archive ready")
        ```

        Function decorator (works on both sync and `async def` functions):

        ```python
        from clio.spinner import Spinner


        @Spinner("Running analysis")
        def analyze(path: str) -> str:
            return path
        ```
    """

    _ACTIVE: ClassVar[ContextVar[Spinner | None]] = ContextVar("_ACTIVE", default=None)
    _LIVE_WRITER: ClassVar[ContextVar[Callable[[str], None] | None]] = ContextVar("_LIVE_WRITER", default=None)

    __slots__ = (
        "_active_token",
        "_agent_mode",
        "_config",
        "_enabled",
        "_explicit_outcome",
        "_interactive",
        "_lock",
        "_message",
        "_paused_count",
        "_show_elapsed",
        "_start_ns",
        "_stop_event",
        "_stream",
        "_thread",
        "_transient",
    )

    def __init__(
        self,
        message: str,
        *,
        config: SpinnerConfig = SpinnerConfig.DEFAULT,
        stream: IO[Any] | None = None,
        agent_mode: bool | None = None,
        show_elapsed: bool = True,
        enabled: bool = True,
        transient: bool = False,
    ) -> None:
        r"""Initialize a terminal spinner.

        Args:
            message (str): Initial status message displayed alongside the spinner.
            config (SpinnerConfig): Visual frames, timing, and styling specification.
            stream (IO[Any] | None): Target output stream (defaults to `sys.stderr`).
            agent_mode (bool | None): Override `CLIO_AGENT=1` detection when provided.
            show_elapsed (bool): Whether to append elapsed seconds on completion.
            enabled (bool): When `False`, entering and exiting is a silent no-op (no thread,
                no cursor changes, no output) while `update()`, `succeed()`, and `fail()`
                remain safe no-op calls.
            transient (bool): When `True`, erase the spinner on clean completion without
                printing a final `✔` line (still emits `✖` on failure).
        """
        self._message = message
        self._config = config
        self._stream = stream
        self._agent_mode = agent_mode
        self._show_elapsed = show_elapsed
        self._enabled = enabled
        self._transient = transient
        self._lock = threading.Lock()
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._start_ns: int = 0
        self._interactive: bool = False
        self._paused_count: int = 0
        self._active_token: Token[Spinner | None] | None = None
        self._explicit_outcome: tuple[bool, str] | None = None

    def _resolve_stream(self) -> IO[Any]:
        return sys.stderr if self._stream is None else self._stream

    def _is_interactive_tty(self, stream: IO[Any]) -> bool:
        if AgentResult.is_capturing():
            return False
        is_agent = AgentResult.detect_agent_mode() if self._agent_mode is None else self._agent_mode
        if is_agent:
            return False
        if os.environ.get("TERM") == "dumb":
            return False
        return hasattr(stream, "isatty") and stream.isatty()

    @classmethod
    def write_err_line(cls, text: str) -> None:
        r"""Write a diagnostic line to `sys.stderr`, coordinating with any active `Progress` or `Spinner`.

        Args:
            text (str): Line text to write to `sys.stderr`.
        """
        if (writer := cls._LIVE_WRITER.get()) is not None:
            writer(text)
            return
        active = cls._ACTIVE.get()
        if active is not None and active._interactive and active._resolve_stream() is sys.stderr:
            with active._lock:
                StreamIO.write_err(f"\r\033[2K{text}")
            return
        StreamIO.write_err(text)

    def pause(self) -> None:
        r"""Temporarily suspend background frame redraws and clear the current line."""
        with self._lock:
            self._paused_count += 1
            if self._interactive and self._paused_count == 1:
                try:
                    StreamIO.write(b"\r\033[2K", self._resolve_stream(), end=b"")
                except OSError:
                    pass

    def resume(self) -> None:
        r"""Resume background frame redraws after a matching [`pause`][clio.spinner.Spinner.pause] call."""
        with self._lock:
            self._paused_count = max(0, self._paused_count - 1)

    def update(self, message: str) -> None:
        r"""Update the active spinner message text in a thread-safe manner.

        Args:
            message (str): Replacement status message text.
        """
        with self._lock:
            self._message = message

    def succeed(self, message: str | None = None) -> None:
        r"""Mark the spinner outcome as successful, optionally overriding its final message.

        Args:
            message (str | None): Optional final completion text.
        """
        with self._lock:
            final_msg = self._message if message is None else message
            self._explicit_outcome = (True, final_msg)

    def fail(self, message: str | None = None) -> None:
        r"""Mark the spinner outcome as failed, optionally overriding its final message.

        Args:
            message (str | None): Optional final failure text.
        """
        with self._lock:
            final_msg = self._message if message is None else message
            self._explicit_outcome = (False, final_msg)

    def _render_loop(self, stream: IO[Any]) -> None:
        frames = self._config.frames or ("-",)
        frame_count = len(frames)
        interval = self._config.interval
        style = self._config.style
        idx = 0

        with Colors.for_stream(stream):
            while not self._stop_event.is_set():
                glyph = style(frames[idx % frame_count])
                with self._lock:
                    if self._paused_count == 0:
                        msg = self._message
                        try:
                            StreamIO.write(f"\r\033[2K{glyph} {msg}", stream, end=b"")
                        except OSError:
                            break
                idx += 1
                if self._stop_event.wait(interval):
                    break

    def _format_elapsed(self) -> str:
        if not self._show_elapsed or self._start_ns == 0:
            return ""
        elapsed_s = max(0.0, (time.perf_counter_ns() - self._start_ns) / 1_000_000_000.0)
        return f" ({elapsed_s:.2f}s)"

    def __enter__(self) -> Self:
        r"""Start the spinner animation (if interactive) and return this spinner instance.

        Returns:
            Self: Active spinner for calling `update()`, `succeed()`, or `fail()`.
        """
        if not self._enabled:
            self._interactive = False
            self._active_token = None
            return self
        self._start_ns = time.perf_counter_ns()
        self._stop_event.clear()
        self._explicit_outcome = None
        self._paused_count = 0
        stream = self._resolve_stream()
        self._interactive = self._is_interactive_tty(stream)

        if self._interactive:
            with self._lock:
                StreamIO.write(b"\033[?25l", stream, end=b"")
            self._active_token = type(self)._ACTIVE.set(self)
            self._thread = threading.Thread(
                target=self._render_loop,
                args=(stream,),
                name="clio-spinner",
                daemon=True,
            )
            self._thread.start()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        r"""Stop the spinner, restore the terminal cursor, and print the final status line."""
        if not self._enabled:
            return
        stream = self._resolve_stream()
        try:
            if self._interactive:
                self._stop_event.set()
                if self._thread is not None:
                    self._thread.join(timeout=1.0)
                    self._thread = None
        finally:
            if self._active_token is not None:
                type(self)._ACTIVE.reset(self._active_token)
                self._active_token = None
            if self._interactive:
                with self._lock:
                    try:
                        StreamIO.write(b"\r\033[2K\033[?25h", stream, end=b"")
                    except OSError:
                        pass

        with self._lock:
            if self._explicit_outcome is not None:
                ok, final_msg = self._explicit_outcome
            else:
                ok = exc_type is None
                final_msg = self._message

        if self._transient and ok:
            return

        elapsed_suffix = self._format_elapsed()
        sink = AgentResult._ACTIVE_MESSAGE_SINK.get()
        if sink is not None:
            clean_msg = Colors.strip_ansi(final_msg).strip()
            level = "info" if ok else "error"
            sink.append(AgentMessage(level=level, text=f"{clean_msg}{elapsed_suffix}"))
            return

        is_agent = AgentResult.detect_agent_mode() if self._agent_mode is None else self._agent_mode
        if is_agent:
            symbol = Colors.success(self._config.success_symbol) if ok else Colors.error(self._config.error_symbol)
            styled_elapsed = Colors.muted(elapsed_suffix) if elapsed_suffix else ""
        else:
            with Colors.for_stream(stream):
                symbol = Colors.success(self._config.success_symbol) if ok else Colors.error(self._config.error_symbol)
                styled_elapsed = Colors.muted(elapsed_suffix) if elapsed_suffix else ""
        try:
            StreamIO.write(f"{symbol} {final_msg}{styled_elapsed}", stream)
        except OSError:
            pass

    async def __aenter__(self) -> Self:
        r"""Enter the spinner from an asynchronous `async with` block."""
        return self.__enter__()

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        r"""Exit the spinner from an asynchronous `async with` block."""
        self.__exit__(exc_type, exc_val, exc_tb)

    def __call__[**P, R](self, fn: Callable[P, R]) -> Callable[P, R]:
        r"""Wrap a synchronous or `async` function so each call runs inside a fresh `Spinner`.

        Preserves the wrapped function's signature and type annotations via `functools.wraps`
        so `clio` can still turn the decorated function directly into a CLI command.

        Args:
            fn (Callable[P, R]): Synchronous or `async def` function to decorate.

        Returns:
            Callable[P, R]: Wrapped function with the same call signature as `fn`.
        """
        message = self._message
        config = self._config
        stream = self._stream
        agent_mode = self._agent_mode
        show_elapsed = self._show_elapsed
        enabled = self._enabled
        transient = self._transient

        if inspect.iscoroutinefunction(fn):

            @functools.wraps(fn)
            async def _async_wrapper(*args: P.args, **kwargs: P.kwargs) -> Any:
                async with type(self)(
                    message,
                    config=config,
                    stream=stream,
                    agent_mode=agent_mode,
                    show_elapsed=show_elapsed,
                    enabled=enabled,
                    transient=transient,
                ):
                    return await fn(*args, **kwargs)

            return cast(Callable[P, R], _async_wrapper)

        @functools.wraps(fn)
        def _sync_wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
            with type(self)(
                message,
                config=config,
                stream=stream,
                agent_mode=agent_mode,
                show_elapsed=show_elapsed,
                enabled=enabled,
                transient=transient,
            ):
                return fn(*args, **kwargs)

        return _sync_wrapper
