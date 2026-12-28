r"""Command-line argument scanner (`ScanPlan`, `ScanResult`, `OptionBinding`) and structured CLI errors (`CliError`, `ParseError`)."""

import os
import types
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from difflib import get_close_matches
from typing import Any, ClassVar, Literal, Self

from clio.agent import PipeStreamName, StreamIO
from clio.arg import ParameterSpec

type EagerAction = Literal["help", "version", "schema", "help_md", "skill"]


class CliError(Exception):
    r"""Expected command-line error displayed cleanly without a Python traceback.

    Raise `CliError` (or any subclass) inside a command when something fails in a normal,
    user-facing way—such as invalid configuration or a missing input—and you want `clio`
    to print a clean error message and exit with `exit_code`.

    Attributes:
        exit_code (int): Non-zero process exit status returned when this error terminates the CLI.

    Examples:
        ```python
        from clio.parser import CliError


        def check_port(port: int) -> None:
            if not 1 <= port <= 65535:
                raise CliError(f"Port must be between 1 and 65535, got {port}.", exit_code=2)
        ```
    """

    __slots__ = ("exit_code",)

    def __init__(self, message: str, exit_code: int = 1) -> None:
        r"""Create a user-facing CLI error.

        Args:
            message (str): Clear error message shown to the user or returned in `--json`.
            exit_code (int): Process exit code (defaults to `1`).
        """
        super().__init__(message)
        self.exit_code = exit_code


class ParseError(CliError):
    r"""Error raised when command-line flags, values, or terminal guards fail validation (exit code 2).

    Attributes:
        exit_code (int): Always `2` to follow standard CLI argument-error conventions.
        usage (str): Compact `usage: ...` line for the command where parsing failed.
        suggestions (tuple[str, ...]): Close flag, choice, or subcommand matches for "Did you mean?" hints.
        command_path (str): Full program and subcommand name where parsing failed.

    Examples:
        ```python
        from clio.parser import ParseError

        raise ParseError("Unknown option '--verbos'", suggestions=("--verbose",), command_path="mytool")
        ```
    """

    __slots__ = ("command_path", "suggestions", "usage")

    def __init__(
        self,
        message: str,
        *,
        usage: str = "",
        suggestions: tuple[str, ...] = (),
        command_path: str = "",
    ) -> None:
        r"""Create a command-line parsing error with optional usage and typo suggestions.

        Args:
            message (str): Description of the invalid or missing CLI argument.
            usage (str): Plain usage line for the active command.
            suggestions (tuple[str, ...]): Fuzzy-matched alternatives to suggest to the user.
            command_path (str): Active program or subcommand path.
        """
        super().__init__(message, exit_code=2)
        self.usage = usage
        self.suggestions = suggestions
        self.command_path = command_path


@dataclass(frozen=True, slots=True)
class OptionBinding:
    r"""Maps one CLI flag string (such as `"-w"`, `"--workers"`, or `"--no-cache"`) to its parameter.

    Attributes:
        spec (ParameterSpec): Parameter specification bound to this flag.
        implicit_bool (bool | None): Implicit value for boolean switch flags (`True` for `--flag`,
            `False` for `--no-flag`), or `None` when the flag expects one or more value tokens.
    """

    spec: ParameterSpec
    implicit_bool: bool | None = None


@dataclass(frozen=True, slots=True)
class ScanResult:
    r"""Output of scanning a command's argument tokens via [`ScanPlan.parse`][clio.parser.ScanPlan.parse].

    Attributes:
        values (Mapping[str, Any]): Converted parameter values keyed by Python parameter name.
        verbose (bool): Whether `-V` or `--verbose` was passed.
        json_mode (bool): Whether built-in `--json` output mode was passed.
        dry_run (bool): Whether built-in `--dry-run` preview mode was passed.
        eager_action (EagerAction | None): Built-in early-exit flag encountered before `--`
            (`"help"`, `"version"`, `"schema"`, `"help_md"`, or `"skill"`), if any.
        provided (frozenset[str]): Parameter names explicitly provided via CLI tokens or environment variables.
    """

    values: Mapping[str, Any]
    verbose: bool = False
    json_mode: bool = False
    dry_run: bool = False
    eager_action: EagerAction | None = None
    provided: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ScanPlan:
    r"""Pre-built argument scanner that parses CLI tokens into typed Python values in a single pass.

    Built once per command from its [`ParameterSpec`][clio.arg.ParameterSpec] sequence.
    Uses a direct flag dictionary lookup for options, tracks positional arguments, applies
    environment variable fallbacks, and enforces `Arg(block_tty=...)` terminal-safety guards.

    Attributes:
        positionals (tuple[ParameterSpec, ...]): Positional parameters in declaration order.
        options (tuple[ParameterSpec, ...]): `--flag` option parameters in declaration order.
        flag_map (Mapping[str, OptionBinding]): Read-only lookup mapping every short, long, and
            `--no-*` flag to its [`OptionBinding`][clio.parser.OptionBinding].
        known_flags (tuple[str, ...]): All registered option flags used for typo suggestions.
        tty_guards (tuple[ParameterSpec, ...]): Parameters configured with `Arg(block_tty=...)`.

    Examples:
        ```python
        from clio.arg import Arg, ParameterSpec
        from clio.parser import ScanPlan

        plan = ScanPlan.compile(
            [
                ParameterSpec(name="target", annotation=str),
                ParameterSpec(name="count", annotation=int, default=1, arg_meta=Arg(short="-n")),
            ]
        )
        res = plan.parse(["app", "-n", "3"], prog="deploy")
        assert res.values == {"target": "app", "count": 3}
        ```
    """

    _STDIN_SENTINELS: ClassVar[frozenset[str]] = frozenset({"-", "stdin", "/dev/stdin"})
    _STDOUT_SENTINELS: ClassVar[frozenset[str]] = frozenset({"-", "stdout", "/dev/stdout"})
    GLOBAL_FLAG_SPECS: ClassVar[tuple[tuple[tuple[str, ...], str], ...]] = (
        (("-h", "--help"), "Show this help message and exit"),
        (("-V", "--verbose"), "Enable verbose output/progress"),
    )
    VERSION_FLAG_SPEC: ClassVar[tuple[tuple[str, ...], str]] = (
        ("-v", "--version"),
        "Show program's version number and exit",
    )
    AGENT_FLAG_SPECS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("--json", "Emit structured JSON execution envelope"),
        ("--dry-run", "Validate arguments and inspect resolved CallPlan without executing"),
        ("--schema", "Print JSON Schema specification and exit"),
        ("--help-md", "Print Markdown reference documentation and exit"),
        ("--skill", "Print Agent SKILL.md specification and exit"),
    )
    AGENT_EAGER_ACTIONS: ClassVar[Mapping[str, EagerAction]] = types.MappingProxyType(
        {
            "--schema": "schema",
            "--help-md": "help_md",
            "--skill": "skill",
        }
    )

    positionals: tuple[ParameterSpec, ...]
    options: tuple[ParameterSpec, ...]
    flag_map: Mapping[str, OptionBinding]
    known_flags: tuple[str, ...]
    tty_guards: tuple[ParameterSpec, ...] = ()

    @staticmethod
    def is_negative_number(token: str) -> bool:
        r"""Check whether a CLI token is a negative number (such as `-42`, `-1.5`, or `-.5`) rather than a flag.

        Args:
            token (str): Raw command-line token.

        Returns:
            bool: `True` if `token` parses as a negative numeric literal.
        """
        if len(token) < 2 or token[0] != "-" or token[1] not in "0123456789.":
            return False
        try:
            float(token)
            return True
        except ValueError:
            return False

    @staticmethod
    def fuzzy_suggest(candidate: str, pool: Sequence[str]) -> tuple[str, ...]:
        r"""Find close spelling matches in `pool` for "Did you mean?" error hints.

        Args:
            candidate (str): Unrecognized flag, subcommand, or choice entered by the user.
            pool (Sequence[str]): Valid names to match against.

        Returns:
            tuple[str, ...]: Best matching strings in descending similarity order.
        """
        if not candidate or not pool:
            return ()
        return tuple(get_close_matches(candidate, pool))

    @staticmethod
    def clone_default(val: Any) -> Any:
        r"""Shallow-copy mutable default collections (`list`, `set`, `dict`) so runs stay isolated.

        Args:
            val (Any): Parameter default value.

        Returns:
            Any: Shallow copy for `list`/`set`/`dict`, or `val` unchanged otherwise.
        """
        if isinstance(val, list):
            return list(val)
        if isinstance(val, set):
            return set(val)
        if isinstance(val, dict):
            return dict(val)
        return val

    @classmethod
    def compile(cls, specs: Sequence[ParameterSpec]) -> Self:
        r"""Build a reusable `ScanPlan` from an ordered sequence of parameter specifications.

        Args:
            specs (Sequence[ParameterSpec]): Parameter definitions to index.

        Returns:
            Self: Compiled `ScanPlan` ready to parse CLI token lists.
        """
        positionals: list[ParameterSpec] = []
        options: list[ParameterSpec] = []
        flag_dict: dict[str, OptionBinding] = {}

        for spec in specs:
            if spec.is_positional:
                positionals.append(spec)
                continue

            options.append(spec)
            if spec.annotation is bool:
                pos_binding = OptionBinding(spec=spec, implicit_bool=True)
                for flag in spec.option_flags:
                    flag_dict[flag] = pos_binding
                neg = spec.negated_flag
                if neg is not None and neg not in flag_dict:
                    flag_dict[neg] = OptionBinding(spec=spec, implicit_bool=False)
            else:
                val_binding = OptionBinding(spec=spec, implicit_bool=None)
                for flag in spec.option_flags:
                    flag_dict[flag] = val_binding

        return cls(
            positionals=tuple(positionals),
            options=tuple(options),
            flag_map=types.MappingProxyType(flag_dict),
            known_flags=tuple(flag_dict.keys()),
            tty_guards=tuple(s for s in specs if s.arg_meta is not None and s.arg_meta.block_tty is not None),
        )

    @classmethod
    def _find_stream_sentinel(cls, value: Any, sentinels: frozenset[str]) -> str | None:
        if value is None or isinstance(value, (bool, int, float, bytes, bytearray, memoryview, Mapping)):
            return None
        if isinstance(value, str):
            return value if value in sentinels else None
        if isinstance(value, os.PathLike):
            raw = os.fspath(value)
            path_str = raw if isinstance(raw, str) else raw.decode("utf-8", "replace")
            return path_str if path_str in sentinels else None
        if isinstance(value, Iterable):
            for item in value:
                if (matched := cls._find_stream_sentinel(item, sentinels)) is not None:
                    return matched
        return None

    @classmethod
    def guard_tty(
        cls,
        kind: PipeStreamName,
        value: Any = "-",
        *,
        label: str | None = None,
        message: str | None = None,
        hint_flag: str | None = None,
        metavar: str = "PATH",
        prog: str = "",
        usage: str = "",
    ) -> None:
        r"""Refuse standard-stream sentinels when the matching stream is an interactive terminal.

        Prevents pipelines from accidentally hanging on empty interactive `stdin` or dumping
        binary data directly onto a user's screen over `stdout`.

        Args:
            kind (PipeStreamName): Stream direction to check (`"stdin"` or `"stdout"`).
            value (Any): Single path/string or sequence of paths/strings to inspect for `"-"`,
                `"stdin"`/`"/dev/stdin"`, or `"stdout"`/`"/dev/stdout"`.
            label (str | None): Optional CLI argument or flag name prefixed onto default errors.
            message (str | None): Custom error message overriding the built-in guidance.
            hint_flag (str | None): Optional option flag (such as `"-o"`) shown in stdout guidance.
            metavar (str): Placeholder name shown in stdout guidance (defaults to `"PATH"`).
            prog (str): Program or command path attached to the raised [`ParseError`][clio.parser.ParseError].
            usage (str): Plain usage line attached to the raised [`ParseError`][clio.parser.ParseError].

        Raises:
            ParseError: If `value` targets `kind` while that stream is attached to an interactive terminal.
        """
        sentinels = cls._STDIN_SENTINELS if kind == "stdin" else cls._STDOUT_SENTINELS
        matched = cls._find_stream_sentinel(value, sentinels)
        if matched is None or not StreamIO.is_tty(kind):
            return
        if message is None:
            prefix = f"argument {label}: " if label else ""
            if kind == "stdin":
                message = (
                    f"{prefix}cannot read piped input ({matched!r}) from an interactive terminal; "
                    "pipe data to stdin or pass an explicit path"
                )
            else:
                hint = (
                    f"pass {hint_flag} <{metavar}> or pipe/redirect stdout"
                    if hint_flag
                    else f"pass an explicit {metavar} path or pipe/redirect stdout"
                )
                message = f"{prefix}refusing to write binary output ({matched!r}) to an interactive terminal; {hint}"
        raise ParseError(message, usage=usage, command_path=prog)

    def enforce_tty_guards(
        self,
        values: Mapping[str, Any],
        *,
        inactive: frozenset[str] = frozenset(),
        prog: str = "",
        usage: str = "",
        json_capture: bool = False,
    ) -> None:
        r"""Check every parameter marked with `Arg(block_tty=...)` against the parsed values.

        Parameters owned by inactive optional `@dataclass` groups are skipped automatically,
        and `"stdout"` guards are skipped when `--json` output capture is active.

        Args:
            values (Mapping[str, Any]): Parsed parameter values keyed by Python parameter name.
            inactive (frozenset[str]): Parameter names belonging to unused optional dataclasses.
            prog (str): Program or command path attached to any raised [`ParseError`][clio.parser.ParseError].
            usage (str): Plain usage line attached to any raised [`ParseError`][clio.parser.ParseError].
            json_capture (bool): Whether stdout is currently being captured for a `--json` run.

        Raises:
            ParseError: If an active guarded parameter targets an interactive terminal stream.
        """
        for spec in self.tty_guards:
            if spec.name in inactive or spec.name not in values:
                continue
            meta = spec.arg_meta
            assert meta is not None and meta.block_tty is not None
            if json_capture and meta.block_tty == "stdout":
                continue
            label = spec.name if spec.is_positional else "/".join(spec.option_flags)
            hint_flag = None if spec.is_positional else spec.option_flags[0]
            self.guard_tty(
                meta.block_tty,
                values[spec.name],
                label=label,
                hint_flag=hint_flag,
                metavar=spec.metavar_label,
                prog=prog,
                usage=usage,
            )

    @classmethod
    def builtin_flags(
        cls,
        *,
        allow_version: bool,
        enable_agent_flags: bool,
        shadowed: Mapping[str, Any] | None = None,
    ) -> tuple[str, ...]:
        r"""Return built-in global, version, and agent flags not shadowed by command options.

        Args:
            allow_version (bool): Include `-v` and `--version`.
            enable_agent_flags (bool): Include `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill`.
            shadowed (Mapping[str, Any] | None): Existing command flag map whose keys take precedence.

        Returns:
            tuple[str, ...]: Ordered built-in flag names valid at this routing or command level.
        """
        skip = shadowed or {}
        pool: list[str] = [flag for flags, _ in cls.GLOBAL_FLAG_SPECS for flag in flags if flag not in skip]
        if allow_version:
            pool.extend(flag for flag in cls.VERSION_FLAG_SPEC[0] if flag not in skip)
        if enable_agent_flags:
            pool.extend(flag for flag, _ in cls.AGENT_FLAG_SPECS if flag not in skip)
        return tuple(pool)

    def _builtin_flag_pool(
        self,
        *,
        allow_version: bool,
        enable_agent_flags: bool,
    ) -> tuple[str, ...]:
        return (
            *self.known_flags,
            *self.builtin_flags(
                allow_version=allow_version,
                enable_agent_flags=enable_agent_flags,
                shadowed=self.flag_map,
            ),
        )

    def _coerce_with_parse_error(
        self,
        spec: ParameterSpec,
        raw_val: Any,
        *,
        label: str,
        prog: str,
        usage: str,
    ) -> Any:
        try:
            return spec.coerce_value(raw_val)
        except (ValueError, TypeError) as exc:
            err_str = str(exc)
            choices = spec.choices_tuple
            if choices is not None and "Invalid choice" in err_str:
                bad_item = raw_val
                if isinstance(raw_val, list) and not spec.fixed_tuple_types:
                    for candidate in raw_val:
                        if candidate not in choices and str(candidate) not in {str(c) for c in choices}:
                            bad_item = candidate
                            break
                suggestions = self.fuzzy_suggest(str(bad_item), [str(c) for c in choices])
                choices_str = ", ".join(repr(c) for c in choices)
                raise ParseError(
                    f"argument {label}: invalid choice: {bad_item!r} (choose from {choices_str})",
                    usage=usage,
                    suggestions=suggestions,
                    command_path=prog,
                ) from exc

            display_val = raw_val[0] if isinstance(raw_val, list) and len(raw_val) == 1 else raw_val
            raise ParseError(
                f"argument {label}: invalid {spec.type_label} value: {display_val!r}",
                usage=usage,
                command_path=prog,
            ) from exc

    def parse(
        self,
        tokens: Sequence[str],
        *,
        prog: str,
        usage: str = "",
        allow_version: bool = False,
        enable_agent_flags: bool = False,
    ) -> ScanResult:
        r"""Parse and convert a command's raw CLI tokens into typed Python values.

        Handles short/long flags, `--flag=value`, negative numbers, `--no-*` boolean toggles,
        `--` end-of-options markers, repeated collection flags, environment variable defaults,
        and built-in eager flags (`-h`, `-v`, `--schema`, `--help-md`, `--skill`).

        Args:
            tokens (Sequence[str]): Raw CLI string tokens for this command.
            prog (str): Program or command path shown in error messages.
            usage (str): Plain usage line attached to any [`ParseError`][clio.parser.ParseError].
            allow_version (bool): Recognize `-v` / `--version` at this command level.
            enable_agent_flags (bool): Recognize `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill`.

        Returns:
            ScanResult: Converted parameter dictionary, active mode flags, and provided-parameter set.

        Raises:
            ParseError: If an unknown flag, invalid value/choice, or missing required argument is found.
        """
        flag_map = self.flag_map

        verbose = False
        json_mode = False
        dry_run = False
        for tok in tokens:
            if tok == "--":
                break
            if enable_agent_flags and tok == "--json" and "--json" not in flag_map:
                json_mode = True
            if tok in ("-h", "--help") and tok not in flag_map:
                return ScanResult(values={}, verbose=verbose, json_mode=json_mode, eager_action="help")
            if allow_version and tok in ("-v", "--version") and tok not in flag_map:
                return ScanResult(values={}, verbose=verbose, json_mode=json_mode, eager_action="version")
            if enable_agent_flags and tok not in flag_map:
                if (action := self.AGENT_EAGER_ACTIONS.get(tok)) is not None:
                    return ScanResult(values={}, verbose=verbose, json_mode=json_mode, eager_action=action)

        raw_opt_tokens: dict[str, Any] = {}
        provided_opts: set[str] = set()
        pos_tokens: list[str] = []
        after_double_dash = False
        idx = 0
        total = len(tokens)

        while idx < total:
            tok = tokens[idx]
            if after_double_dash:
                pos_tokens.append(tok)
                idx += 1
                continue

            if tok == "--":
                after_double_dash = True
                idx += 1
                continue

            if len(tok) > 1 and tok[0] == "-":
                if "=" in tok:
                    flag_part, inline_val = tok.split("=", 1)
                    has_inline = True
                else:
                    flag_part = tok
                    inline_val = ""
                    has_inline = False

                binding = flag_map.get(flag_part)
                if binding is not None:
                    spec = binding.spec
                    provided_opts.add(spec.name)

                    if binding.implicit_bool is not None:
                        if has_inline:
                            if binding.implicit_bool is False:
                                raise ParseError(
                                    f"argument {flag_part}: ignored explicit argument {inline_val!r}",
                                    usage=usage,
                                    command_path=prog,
                                )
                            try:
                                raw_opt_tokens[spec.name] = ParameterSpec.parse_bool(inline_val)
                            except ValueError as exc:
                                raise ParseError(
                                    f"argument {flag_part}: invalid boolean value: {inline_val!r}",
                                    usage=usage,
                                    command_path=prog,
                                ) from exc
                        else:
                            raw_opt_tokens[spec.name] = binding.implicit_bool
                        idx += 1
                        continue

                    if spec.is_variadic_collection:
                        bucket: list[str] = raw_opt_tokens.setdefault(spec.name, [])
                        if has_inline:
                            if inline_val:
                                bucket.append(inline_val)
                            elif spec.token_arity[0] >= 1:
                                raise ParseError(
                                    f"argument {flag_part}: expected at least one argument",
                                    usage=usage,
                                    command_path=prog,
                                )
                            idx += 1
                            continue

                        idx += 1
                        consumed_count = 0
                        while idx < total:
                            nxt = tokens[idx]
                            if nxt == "--":
                                break
                            if len(nxt) > 1 and nxt[0] == "-" and not self.is_negative_number(nxt):
                                break
                            bucket.append(nxt)
                            consumed_count += 1
                            idx += 1

                        if consumed_count == 0 and spec.token_arity[0] >= 1:
                            raise ParseError(
                                f"argument {flag_part}: expected at least one argument",
                                usage=usage,
                                command_path=prog,
                            )
                        continue

                    fixed = spec.fixed_tuple_types
                    if fixed is not None:
                        arity = len(fixed)
                        if has_inline:
                            if arity != 1:
                                raise ParseError(
                                    f"argument {flag_part}: expected {arity} arguments",
                                    usage=usage,
                                    command_path=prog,
                                )
                            raw_opt_tokens[spec.name] = [inline_val]
                            idx += 1
                            continue

                        idx += 1
                        collected: list[str] = []
                        while len(collected) < arity and idx < total:
                            nxt = tokens[idx]
                            if nxt == "--" or (len(nxt) > 1 and nxt[0] == "-" and not self.is_negative_number(nxt)):
                                break
                            collected.append(nxt)
                            idx += 1
                        if len(collected) != arity:
                            raise ParseError(
                                f"argument {flag_part}: expected {arity} arguments",
                                usage=usage,
                                command_path=prog,
                            )
                        raw_opt_tokens[spec.name] = collected
                        continue

                    if has_inline:
                        raw_opt_tokens[spec.name] = inline_val
                        idx += 1
                        continue

                    idx += 1
                    if idx >= total:
                        raise ParseError(
                            f"argument {flag_part}: expected one argument",
                            usage=usage,
                            command_path=prog,
                        )
                    nxt_tok = tokens[idx]
                    if nxt_tok == "--" or (
                        len(nxt_tok) > 1 and nxt_tok[0] == "-" and not self.is_negative_number(nxt_tok)
                    ):
                        raise ParseError(
                            f"argument {flag_part}: expected one argument",
                            usage=usage,
                            command_path=prog,
                        )
                    raw_opt_tokens[spec.name] = nxt_tok
                    idx += 1
                    continue

                if not has_inline:
                    if flag_part in ("-V", "--verbose"):
                        verbose = True
                        idx += 1
                        continue
                    if enable_agent_flags and flag_part == "--json":
                        json_mode = True
                        idx += 1
                        continue
                    if enable_agent_flags and flag_part == "--dry-run":
                        dry_run = True
                        idx += 1
                        continue

                if self.is_negative_number(tok):
                    pos_tokens.append(tok)
                    idx += 1
                    continue

                pool = self._builtin_flag_pool(
                    allow_version=allow_version,
                    enable_agent_flags=enable_agent_flags,
                )
                suggestions = self.fuzzy_suggest(flag_part, pool)
                raise ParseError(
                    f"unrecognized arguments: {tok}",
                    usage=usage,
                    suggestions=suggestions,
                    command_path=prog,
                )

            pos_tokens.append(tok)
            idx += 1

        resolved: dict[str, Any] = {}
        provided_names: set[str] = set(provided_opts)
        missing_required: list[str] = []

        pos_idx = 0
        num_pos_tokens = len(pos_tokens)

        for spec_i, spec in enumerate(self.positionals):
            if spec.is_variadic_collection:
                min_after = sum(
                    len(rem.fixed_tuple_types) if rem.fixed_tuple_types is not None else (1 if rem.is_required else 0)
                    for rem in self.positionals[spec_i + 1 :]
                )
                end_idx = max(pos_idx, num_pos_tokens - min_after)
                chunk = pos_tokens[pos_idx:end_idx]
                pos_idx = end_idx
                if chunk:
                    resolved[spec.name] = self._coerce_with_parse_error(
                        spec,
                        chunk,
                        label=spec.name,
                        prog=prog,
                        usage=usage,
                    )
                    provided_names.add(spec.name)
                else:
                    meta = spec.arg_meta
                    if meta is not None and meta.env and meta.env in os.environ:
                        resolved[spec.name] = self._coerce_with_parse_error(
                            spec,
                            os.environ[meta.env],
                            label=spec.name,
                            prog=prog,
                            usage=usage,
                        )
                        provided_names.add(spec.name)
                    elif spec.has_default:
                        resolved[spec.name] = self.clone_default(spec.default)
                    else:
                        missing_required.append(spec.name)
                continue

            fixed = spec.fixed_tuple_types
            if fixed is not None:
                arity = len(fixed)
                if pos_idx == num_pos_tokens:
                    meta = spec.arg_meta
                    if meta is not None and meta.env and meta.env in os.environ:
                        resolved[spec.name] = self._coerce_with_parse_error(
                            spec,
                            os.environ[meta.env],
                            label=spec.name,
                            prog=prog,
                            usage=usage,
                        )
                        provided_names.add(spec.name)
                    elif spec.has_default:
                        resolved[spec.name] = self.clone_default(spec.default)
                    else:
                        missing_required.append(spec.name)
                elif pos_idx + arity > num_pos_tokens:
                    raise ParseError(
                        f"argument {spec.name}: expected {arity} arguments",
                        usage=usage,
                        command_path=prog,
                    )
                else:
                    chunk = pos_tokens[pos_idx : pos_idx + arity]
                    pos_idx += arity
                    resolved[spec.name] = self._coerce_with_parse_error(
                        spec,
                        chunk,
                        label=spec.name,
                        prog=prog,
                        usage=usage,
                    )
                    provided_names.add(spec.name)
                continue

            if pos_idx < num_pos_tokens:
                tok_val = pos_tokens[pos_idx]
                pos_idx += 1
                resolved[spec.name] = self._coerce_with_parse_error(
                    spec,
                    tok_val,
                    label=spec.name,
                    prog=prog,
                    usage=usage,
                )
                provided_names.add(spec.name)
            else:
                meta = spec.arg_meta
                if meta is not None and meta.env and meta.env in os.environ:
                    resolved[spec.name] = self._coerce_with_parse_error(
                        spec,
                        os.environ[meta.env],
                        label=spec.name,
                        prog=prog,
                        usage=usage,
                    )
                    provided_names.add(spec.name)
                elif spec.has_default:
                    resolved[spec.name] = self.clone_default(spec.default)
                else:
                    missing_required.append(spec.name)

        if pos_idx < num_pos_tokens:
            extras = " ".join(pos_tokens[pos_idx:])
            raise ParseError(
                f"unrecognized arguments: {extras}",
                usage=usage,
                command_path=prog,
            )

        for spec in self.options:
            if spec.name in provided_opts:
                resolved[spec.name] = self._coerce_with_parse_error(
                    spec,
                    raw_opt_tokens[spec.name],
                    label=spec.flag_name,
                    prog=prog,
                    usage=usage,
                )
            else:
                meta = spec.arg_meta
                if meta is not None and meta.env and meta.env in os.environ:
                    resolved[spec.name] = self._coerce_with_parse_error(
                        spec,
                        os.environ[meta.env],
                        label=spec.flag_name,
                        prog=prog,
                        usage=usage,
                    )
                    provided_names.add(spec.name)
                elif spec.has_default:
                    resolved[spec.name] = self.clone_default(spec.default)
                else:
                    missing_required.append(spec.flag_name)

        if missing_required:
            raise ParseError(
                f"the following arguments are required: {', '.join(missing_required)}",
                usage=usage,
                command_path=prog,
            )

        return ScanResult(
            values=resolved,
            verbose=verbose,
            json_mode=json_mode,
            dry_run=dry_run,
            eager_action=None,
            provided=frozenset(provided_names),
        )
