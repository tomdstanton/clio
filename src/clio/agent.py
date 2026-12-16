r"""Structured agent execution envelopes (`AgentResult`, `AgentMessage`, `AgentErrorSpec`)."""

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
from typing import Any, ClassVar, Self, TextIO

from clio.color import Colors


@dataclass(frozen=True, slots=True)
class AgentMessage:
    r"""Immutable diagnostic or output message captured during agent command execution.

    Attributes:
        level (str): Message channel or severity (`"info"`, `"success"`, `"warn"`,
            `"error"`, `"section"`, `"stdout"`, `"stderr"`).
        text (str): Cleaned text content of the message.
    """

    level: str
    text: str

    def to_dict(self) -> dict[str, str]:
        r"""Serialize message into a plain dictionary.

        Returns:
            dict[str, str]: Dictionary with `"level"` and `"text"` keys.
        """
        return {"level": self.level, "text": self.text}


@dataclass(frozen=True, slots=True)
class AgentErrorSpec:
    r"""Immutable structured error payload for agent and `--json` execution modes.

    Attributes:
        message (str): Human- and machine-readable error description.
        exit_code (int): Process exit status code associated with the error.
        usage (str | None): Compact CLI usage synopsis when triggered by a parser error.
        suggestions (tuple[str, ...]): Fuzzy-matched flag or choice suggestions, if any.
    """

    message: str
    exit_code: int = 1
    usage: str | None = None
    suggestions: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, Any]:
        r"""Serialize error specification into a JSON-ready dictionary.

        Returns:
            dict[str, Any]: Structured error dictionary.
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
    r"""Immutable execution envelope emitted by `--json` and `--dry-run`.

    Attributes:
        ok (bool): Whether the command or validation succeeded.
        command (str | None): Resolved command path name (e.g. `"deploy"` or `"branch leafcommand"`).
        result (Any): Return value of the command callable (serialized for JSON).
        messages (tuple[AgentMessage, ...]): Captured log/stdout/stderr messages emitted during execution.
        error (AgentErrorSpec | None): Structured error details when `ok` is `False`.
        dry_run (bool): Whether execution was skipped via `--dry-run`.
        arguments (Mapping[str, Any] | None): Resolved `CallPlan` argument bindings when `dry_run` is `True`.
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
        r"""Recursively convert arbitrary Python objects into JSON-serializable primitives.

        Follows general-purpose Python protocol precedence:
        primitives (`bool` before `numbers.Integral`/`Real`), `enum.Enum`, `os.PathLike`,
        `.to_dict()` before generic `@dataclass` field traversal, stdlib collections,
        `bytes`/`bytearray`/`memoryview` (UTF-8 or base64), duck-typed `.tolist()` arrays,
        and `str(value)` fallback.

        Args:
            value (Any): Arbitrary Python value returned by a CLI command or default spec.

        Returns:
            Any: JSON-serializable structure (`dict`, `list`, `str`, `int`, `float`, `bool`, or `None`).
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
                    return raw.decode("utf-8")
                except UnicodeDecodeError:
                    return base64.b64encode(raw).decode("ascii")
            case _ if not isinstance(value, type) and callable(getattr(value, "tolist", None)):
                return cls.serialize(value.tolist())
            case _:
                return str(value)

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

    def to_json(self, *, indent: int | None = 2) -> str:
        r"""Serialize the execution envelope into a formatted JSON string.

        Args:
            indent (int | None): JSON indentation spaces (`None` for compact single-line JSON).

        Returns:
            str: JSON string representation.
        """
        return json.dumps(self.to_dict(), indent=indent)


class _OutputCaptureContext:
    r"""Internal context manager intercepting `stdout`, `stderr`, `Spinner`, and `Cli` messages during `--json` runs."""

    __slots__ = ("_orig_stderr", "_orig_stdout", "_sink_token", "_stderr_buf", "_stdout_buf", "messages")

    def __init__(self) -> None:
        self.messages: list[AgentMessage] = []
        self._stdout_buf = io.StringIO()
        self._stderr_buf = io.StringIO()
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

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        if self._orig_stdout is not None:
            sys.stdout = self._orig_stdout
        if self._orig_stderr is not None:
            sys.stderr = self._orig_stderr
        if self._sink_token is not None:
            AgentResult._ACTIVE_MESSAGE_SINK.reset(self._sink_token)

        out_text = Colors.strip_ansi(self._stdout_buf.getvalue()).strip()
        if out_text:
            for line in out_text.splitlines():
                self.messages.append(AgentMessage(level="stdout", text=line))

        err_text = Colors.strip_ansi(self._stderr_buf.getvalue()).strip()
        if err_text:
            for line in err_text.splitlines():
                self.messages.append(AgentMessage(level="stderr", text=line))
