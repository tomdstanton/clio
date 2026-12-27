r"""Binary-first UTF-8 stream writing (`StreamIO`) and structured `--json` / `--dry-run` response envelopes (`AgentResult`, `AgentMessage`, `AgentErrorSpec`)."""

import base64
import dataclasses
import enum
import io
import json
import numbers
import os
import sys
import types
from collections.abc import Mapping
from contextvars import ContextVar, Token
from dataclasses import dataclass
from typing import IO, Any, ClassVar, Literal, Self, TextIO, final

from clio.color import Colors

type StdStreamName = Literal["stdin", "stdout", "stderr"]
type PipeStreamName = Literal["stdin", "stdout"]


@dataclass(frozen=True, slots=True)
class AgentMessage:
    r"""A single captured log, status, or stream message recorded during a `--json` run.

    Attributes:
        level (str): Source channel or severity (such as `"info"`, `"error"`, `"stdout"`, or `"stderr"`).
        text (str): Plain message text with terminal color codes removed.

    Examples:
        ```python
        from clio.agent import AgentMessage

        msg = AgentMessage(level="info", text="Loaded 42 records.")
        assert msg.to_dict() == {"level": "info", "text": "Loaded 42 records."}
        ```
    """

    level: str
    text: str

    def to_dict(self) -> dict[str, str]:
        r"""Convert this message to a plain dictionary.

        Returns:
            dict[str, str]: Dictionary with `"level"` and `"text"` keys.
        """
        return {"level": self.level, "text": self.text}


@dataclass(frozen=True, slots=True)
class AgentErrorSpec:
    r"""Structured error details embedded inside a failed [`AgentResult`][clio.agent.AgentResult].

    Attributes:
        message (str): Clear error description.
        exit_code (int): Non-zero exit status code for this failure.
        usage (str | None): Short `usage:` line when the error came from invalid CLI arguments.
        suggestions (tuple[str, ...]): Close flag, choice, or subcommand matches for typo recovery.

    Examples:
        ```python
        from clio.agent import AgentErrorSpec

        err = AgentErrorSpec(message="Unknown flag '--verbos'", exit_code=2, suggestions=("--verbose",))
        print(err.to_dict())
        ```
    """

    message: str
    exit_code: int = 1
    usage: str | None = None
    suggestions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        r"""Convert this error payload into a JSON-ready dictionary.

        Returns:
            dict[str, Any]: Dictionary containing `message`, `exit_code`, and any `usage` or `suggestions`.
        """
        payload: dict[str, Any] = {
            "message": self.message,
            "exit_code": self.exit_code,
        }
        if self.usage:
            payload["usage"] = self.usage
        if self.suggestions:
            payload["suggestions"] = list(self.suggestions)
        return payload


@dataclass(frozen=True, slots=True)
class AgentResult:
    r"""Structured result envelope emitted by `--json` and `--dry-run` invocations.

    Gives scripts and AI agents a consistent JSON shape containing success status, command
    name, return value (or dry-run argument preview), captured output messages, and error details.

    Attributes:
        ok (bool): `True` if the command or dry-run validation succeeded.
        command (str | None): Resolved command path (for example `"deploy"` or `"cluster status"`).
        result (Any): Command return value (automatically converted to JSON-safe types when serialized).
        messages (tuple[AgentMessage, ...]): Captured stdout, stderr, spinner, and status messages.
        error (AgentErrorSpec | None): Error details when `ok` is `False`.
        dry_run (bool): `True` when `--dry-run` validated arguments without running the command.
        arguments (Mapping[str, Any] | None): Bound Python arguments previewed during a `--dry-run`.

    Examples:
        ```python
        from clio.agent import AgentResult

        env = AgentResult(ok=True, command="build", result={"artifacts": 3})
        raw_bytes = env.to_json()
        ```
    """

    _ACTIVE_MESSAGE_SINK: ClassVar[ContextVar[list[AgentMessage] | None]] = ContextVar(
        "_ACTIVE_MESSAGE_SINK",
        default=None,
    )

    ok: bool
    command: str | None = None
    result: Any = None
    messages: tuple[AgentMessage, ...] = ()
    error: AgentErrorSpec | None = None
    dry_run: bool = False
    arguments: Mapping[str, Any] | None = None

    @classmethod
    def is_capturing(cls) -> bool:
        r"""Return `True` when `--json` output capture is active in the current context.

        Returns:
            bool: `True` if standard output and messages are currently redirected into an
                active [`AgentResult`][clio.agent.AgentResult] capture sink.
        """
        return cls._ACTIVE_MESSAGE_SINK.get() is not None

    @staticmethod
    def detect_agent_mode(environ: Mapping[str, str] | None = None) -> bool:
        r"""Detect whether `CLIO_AGENT` environment mode is enabled.

        Args:
            environ (Mapping[str, str] | None): Environment dictionary to inspect.
                Defaults to `os.environ`.

        Returns:
            bool: `True` if `CLIO_AGENT` is set to a truthy value (`1`, `true`, `yes`, `on`).
        """
        env = os.environ if environ is None else environ
        raw = env.get("CLIO_AGENT", "").strip().lower()
        return raw in ("1", "true", "t", "yes", "y", "on")

    @classmethod
    def serialize(cls, value: Any) -> Any:
        r"""Convert common Python objects recursively into JSON-compatible primitives.

        Handles `Enum`, `Path`, `@dataclass`, custom `.to_dict()` objects, sets/tuples,
        `bytes` (UTF-8 or base64), array-like `.tolist()` objects, and falls back to `str()`.

        Args:
            value (Any): Any Python object to make JSON-safe.

        Returns:
            Any: Plain JSON-compatible value (`dict`, `list`, `str`, `int`, `float`, `bool`, or `None`).

        Examples:
            ```python
            from pathlib import Path
            from clio.agent import AgentResult

            assert AgentResult.serialize({"out": Path("report.csv")}) == {"out": "report.csv"}
            ```
        """
        match value:
            case None | bool():
                return value
            case enum.Enum():
                return cls.serialize(value.value)
            case int() | float() | str():
                return value
            case os.PathLike():
                return os.fspath(value)
            case numbers.Integral():
                return int(value)
            case numbers.Real():
                return float(value)
            case _ if not isinstance(value, type) and callable(getattr(value, "to_dict", None)):
                return cls.serialize(value.to_dict())
            case _ if dataclasses.is_dataclass(value) and not isinstance(value, type):
                return {f.name: cls.serialize(getattr(value, f.name)) for f in dataclasses.fields(value)}
            case Mapping():
                return {str(k): cls.serialize(v) for k, v in value.items()}
            case list() | tuple() | set() | frozenset():
                return [cls.serialize(item) for item in value]
            case bytes() | bytearray() | memoryview():
                raw = bytes(value)
                try:
                    return raw.decode()
                except UnicodeDecodeError:
                    return base64.b64encode(raw).decode("ascii")
            case _ if not isinstance(value, type) and callable(getattr(value, "tolist", None)):
                return cls.serialize(value.tolist())
            case _:
                return str(value)

    @staticmethod
    def _json_default(value: Any) -> Any:
        match value:
            case enum.Enum():
                return value.value
            case os.PathLike():
                return os.fspath(value)
            case numbers.Integral():
                return int(value)
            case numbers.Real():
                return float(value)
            case _ if not isinstance(value, type) and callable(getattr(value, "to_dict", None)):
                return value.to_dict()
            case _ if dataclasses.is_dataclass(value) and not isinstance(value, type):
                return {f.name: getattr(value, f.name) for f in dataclasses.fields(value)}
            case Mapping():
                return dict(value)
            case set() | frozenset():
                return list(value)
            case bytes() | bytearray() | memoryview():
                raw = bytes(value)
                try:
                    return raw.decode()
                except UnicodeDecodeError:
                    return base64.b64encode(raw).decode("ascii")
            case _ if not isinstance(value, type) and callable(getattr(value, "tolist", None)):
                return value.tolist()
            case _:
                return str(value)

    def _raw_envelope(self) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "ok": self.ok,
            "command": self.command,
        }
        if self.dry_run:
            payload["dry_run"] = True
            payload["arguments"] = dict(self.arguments) if self.arguments else {}
        else:
            payload["result"] = self.result
        payload["messages"] = [m.to_dict() for m in self.messages] if self.messages else []
        payload["error"] = self.error.to_dict() if self.error is not None else None
        return payload

    def to_dict(self) -> dict[str, Any]:
        r"""Convert the execution envelope into a JSON-serializable dictionary.

        Returns:
            dict[str, Any]: Standardized envelope dictionary.
        """
        payload: dict[str, Any] = {
            "ok": self.ok,
            "command": self.command,
        }
        if self.dry_run:
            payload["dry_run"] = True
            payload["arguments"] = self.serialize(dict(self.arguments or {}))
        else:
            payload["result"] = self.serialize(self.result)
        payload["messages"] = [m.to_dict() for m in self.messages]
        payload["error"] = self.error.to_dict() if self.error is not None else None
        return payload

    def to_json(self, *, indent: int | None = None) -> bytes:
        r"""Serialize the execution envelope into UTF-8 JSON bytes ending in `b"\n"`.

        Args:
            indent (int | None): JSON indentation spaces (`None` for compact single-line JSON).

        Returns:
            bytes: UTF-8 encoded JSON payload terminated by `b"\n"`.
        """
        return StreamIO._dumps_bytes(self._raw_envelope(), indent=indent)


@final
class StreamIO:
    r"""Static namespace for fast binary-first UTF-8 stream writing, JSON output, and terminal checks.

    Writes directly to underlying binary buffers (`sys.stdout.buffer`, `sys.stderr.buffer`,
    or binary files) to avoid unnecessary text-layer overhead, while falling back cleanly
    to text streams like `io.StringIO` when capturing output in tests.

    Examples:
        ```python
        import io
        from clio.agent import StreamIO

        buf = io.BytesIO()
        StreamIO.write_json({"status": "ok", "count": 3}, buf)
        assert buf.getvalue() == b'{"status":"ok","count":3}\n'
        ```
    """

    _COMPACT_ENCODER: ClassVar[json.JSONEncoder] = json.JSONEncoder(
        ensure_ascii=False,
        separators=(",", ":"),
        default=AgentResult._json_default,
    )

    def __init__(self) -> None:
        r"""Prevent instantiation of static namespace class.

        Raises:
            TypeError: Always raised when instantiated.
        """
        raise TypeError("The StreamIO class is a static namespace and cannot be instantiated.")

    @classmethod
    def _dumps_bytes(cls, payload: Any, *, indent: int | None = None) -> bytes:
        encoder = (
            cls._COMPACT_ENCODER
            if indent is None
            else json.JSONEncoder(ensure_ascii=False, indent=indent, default=AgentResult._json_default)
        )
        try:
            encoded = encoder.encode(payload)
        except TypeError:
            encoded = encoder.encode(AgentResult.serialize(payload))
        return (encoded + "\n").encode()

    @classmethod
    def encode_json(cls, payload: Any, *, indent: int | None = None) -> bytes:
        r"""Serialize an arbitrary Python object or `AgentResult` into UTF-8 JSON bytes ending in `b"\n"`.

        Args:
            payload (Any): `AgentResult`, mapping, sequence, dataclass, or arbitrary Python object.
            indent (int | None): JSON indentation spaces (`None` for compact single-line JSON).

        Returns:
            bytes: UTF-8 encoded JSON bytes terminated by `b"\n"`.
        """
        data = payload._raw_envelope() if isinstance(payload, AgentResult) else payload
        return cls._dumps_bytes(data, indent=indent)

    @staticmethod
    def _write_binary(
        buf: Any,
        data: bytes | bytearray | memoryview | str,
        *,
        end: bytes,
        flush: bool,
    ) -> None:
        if isinstance(data, str):
            if end == b"\n":
                data += "\n"
                end = b""
            try:
                view: bytes | bytearray | memoryview = data.encode()
            except UnicodeEncodeError:
                view = data.encode("utf-8", "replace")
        else:
            view = data

        if end and isinstance(buf, io.RawIOBase):
            buf.write(bytes(view) + end)
        else:
            buf.write(view)
            if end:
                buf.write(end)
        if flush:
            buf.flush()

    @staticmethod
    def is_tty(stream: IO[Any] | StdStreamName | None = None) -> bool:
        r"""Return `True` if `stream` (or named standard stream) is attached to an interactive TTY.

        Args:
            stream (IO[Any] | StdStreamName | None): Stream object or standard stream selector
                (`"stdin"`, `"stdout"`, `"stderr"`; defaults to `sys.stdout` when `None`).

        Returns:
            bool: `True` when the resolved stream reports `isatty() == True`.
        """
        match stream:
            case None | "stdout":
                target: Any = sys.stdout
            case "stdin":
                target = sys.stdin
            case "stderr":
                target = sys.stderr
            case _:
                target = stream
        return bool(hasattr(target, "isatty") and target.isatty())

    @classmethod
    def write(
        cls,
        data: bytes | bytearray | memoryview | str,
        stream: IO[Any] | None = None,
        *,
        end: bytes = b"\n",
        flush: bool = True,
    ) -> None:
        r"""Write UTF-8 bytes directly to a binary buffer/file or `.buffer`-backed stream.

        Defaults to `sys.stdout.buffer` when `stream` is `None`. Falls back to writing decoded
        UTF-8 text only when the target stream is an `io.TextIOBase` lacking `.buffer`
        (e.g. `contextlib.redirect_stdout(io.StringIO())`).

        Args:
            data (bytes | bytearray | memoryview | str): Payload to emit as UTF-8 bytes.
            stream (IO[Any] | None): Target binary or text stream (defaults to `sys.stdout`).
            end (bytes): Trailing delimiter bytes appended to `data` (defaults to `b"\n"`).
            flush (bool): Whether to flush the destination stream after writing.
        """
        target: IO[Any] = sys.stdout if stream is None else stream
        if (buf := getattr(target, "buffer", None)) is not None:
            target.flush()
            cls._write_binary(buf, data, end=end, flush=flush)
        elif isinstance(target, io.TextIOBase):
            text = data if isinstance(data, str) else bytes(data).decode("utf-8", "replace")
            if end:
                text += end.decode("utf-8", "replace")
            target.write(text)
            if flush:
                target.flush()
        else:
            cls._write_binary(target, data, end=end, flush=flush)

    @classmethod
    def write_err(
        cls,
        data: bytes | bytearray | memoryview | str,
        *,
        end: bytes = b"\n",
        flush: bool = True,
    ) -> None:
        r"""Write UTF-8 bytes directly to `sys.stderr.buffer` (with `TextIO` fallback).

        Args:
            data (bytes | bytearray | memoryview | str): Payload to emit to stderr.
            end (bytes): Trailing delimiter bytes appended to `data` (defaults to `b"\n"`).
            flush (bool): Whether to flush stderr after writing.
        """
        cls.write(data, sys.stderr, end=end, flush=flush)

    @classmethod
    def write_json(
        cls,
        payload: Any,
        stream: IO[Any] | None = None,
        *,
        indent: int | None = None,
    ) -> None:
        r"""Encode `payload` as UTF-8 JSON bytes (`b"\n"`-terminated) and write to `stream`.

        Args:
            payload (Any): `AgentResult` or arbitrary Python object to serialize as JSON.
            stream (IO[Any] | None): Target binary file/buffer or text stream (defaults to `sys.stdout`).
            indent (int | None): JSON indentation spaces (`None` for compact single-line JSON).
        """
        cls.write(cls.encode_json(payload, indent=indent), stream, end=b"", flush=True)


class _OutputCaptureContext:
    r"""Internal context manager intercepting `stdout`, `stderr`, `Spinner`, and `Cli` messages during `--json` runs."""

    __slots__ = (
        "_orig_stderr",
        "_orig_stdout",
        "_sink_token",
        "_stderr_buf",
        "_stderr_raw",
        "_stdout_buf",
        "_stdout_raw",
        "messages",
    )

    def __init__(self) -> None:
        self.messages: list[AgentMessage] = []
        self._stdout_raw = io.BytesIO()
        self._stderr_raw = io.BytesIO()
        self._stdout_buf = io.TextIOWrapper(self._stdout_raw, encoding="utf-8", errors="replace", write_through=True)
        self._stderr_buf = io.TextIOWrapper(self._stderr_raw, encoding="utf-8", errors="replace", write_through=True)
        self._orig_stdout: TextIO | None = None
        self._orig_stderr: TextIO | None = None
        self._sink_token: Token[list[AgentMessage] | None] | None = None

    def __enter__(self) -> Self:
        self._orig_stdout = sys.stdout
        self._orig_stderr = sys.stderr
        self._sink_token = AgentResult._ACTIVE_MESSAGE_SINK.set(self.messages)
        sys.stdout = self._stdout_buf
        sys.stderr = self._stderr_buf
        return self

    def _append_captured(self, level: str, raw_io: io.BytesIO) -> None:
        if raw_io.tell() == 0:
            return
        raw = raw_io.getvalue()
        try:
            decoded = raw.decode()
        except UnicodeDecodeError:
            self.messages.append(AgentMessage(level=level, text=base64.b64encode(raw).decode("ascii")))
            return
        if "\x1b" in decoded:
            decoded = Colors.strip_ansi(decoded)
        cleaned = decoded.strip("\r\n")
        if cleaned:
            self.messages.append(AgentMessage(level=level, text=cleaned))

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        for buf in (self._stdout_buf, self._stderr_buf):
            if not buf.closed:
                try:
                    buf.flush()
                except ValueError:
                    pass
        if self._orig_stdout is not None:
            sys.stdout = self._orig_stdout
        if self._orig_stderr is not None:
            sys.stderr = self._orig_stderr
        if self._sink_token is not None:
            AgentResult._ACTIVE_MESSAGE_SINK.reset(self._sink_token)

        self._append_captured("stdout", self._stdout_raw)
        self._append_captured("stderr", self._stderr_raw)
