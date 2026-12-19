r"""Native $O(1)$ CLI token scanner (`ScanPlan`), `ScanResult`, `OptionBinding`, and `CliError`/`ParseError`."""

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
    r"""Base exception for expected CLI application errors.

    Exceptions inheriting from `CliError` (or passed via `catch_exceptions` to [`Cli`][clio.cli.Cli])
    are caught gracefully by the runner, printed to `sys.stderr` with formatting, and exit with
    a non-zero status code without dumping a raw Python traceback.
    """

    __slots__ = ("exit_code",)

    def __init__(self, message: str, exit_code: int = 1) -> None:
        super().__init__(message)
        self.exit_code = exit_code


class ParseError(CliError):
    r"""Structured CLI token, option, or subcommand parsing error (exit status 2).

    Attributes:
        usage (str): Compact CLI usage synopsis for the failing command level.
        suggestions (tuple[str, ...]): Fuzzy-matched flag, subcommand, or choice suggestions.
        command_path (str): Resolved program/subcommand label where parsing failed.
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
        super().__init__(message, exit_code=2)
        self.usage = usage
        self.suggestions = suggestions
        self.command_path = command_path


@dataclass(frozen=True, slots=True)
class OptionBinding:
    r"""Immutable flag-to-parameter entry inside a compiled [`ScanPlan`][clio.parser.ScanPlan].

    Attributes:
        spec (ParameterSpec): Target parameter specification bound to this flag.
        implicit_bool (bool | None): Implicit boolean value (`True` for `--flag`, `False` for `--no-flag`),
            or `None` when the option consumes explicit argument token(s).
    """

    spec: ParameterSpec
    implicit_bool: bool | None = None


@dataclass(frozen=True, slots=True)
class ScanResult:
    r"""Immutable result of scanning a command's CLI token slice via [`ScanPlan.parse`][clio.parser.ScanPlan.parse].

    Attributes:
        values (Mapping[str, Any]): Coerced parameter values keyed by Python parameter name.
        verbose (bool): Whether `-V` / `--verbose` was requested.
        json_mode (bool): Whether built-in `--json` output mode was requested.
        dry_run (bool): Whether built-in `--dry-run` validation mode was requested.
        eager_action (EagerAction | None): Eager introspection trigger (`"help"`, `"version"`,
            `"schema"`, `"help_md"`, or `"skill"`), if encountered before `--`.
        provided (frozenset[str]): Parameter names explicitly supplied via CLI tokens or `os.environ`.
    """

    values: Mapping[str, Any]
    verbose: bool = False
    json_mode: bool = False
    dry_run: bool = False
    eager_action: EagerAction | None = None
    provided: frozenset[str] = frozenset()


@dataclass(frozen=True, slots=True)
class ScanPlan:
    r"""Pre-compiled, immutable $O(1)$ CLI token scanner for a command's `ParameterSpec` sequence.

    Attributes:
        positionals (tuple[ParameterSpec, ...]): Ordered positional parameter specifications.
        options (tuple[ParameterSpec, ...]): Ordered `--flag` option parameter specifications.
        flag_map (Mapping[str, OptionBinding]): Read-only lookup mapping every short, long, and `--no-*`
            flag string to its `OptionBinding`.
        known_flags (tuple[str, ...]): All registered user option flags for fuzzy error suggestions.
    """

    _STDIN_SENTINELS: ClassVar[frozenset[str]] = frozenset({"-", "stdin", "/dev/stdin"})
    _STDOUT_SENTINELS: ClassVar[frozenset[str]] = frozenset({"-", "stdout", "/dev/stdout"})

    positionals: tuple[ParameterSpec, ...]
    options: tuple[ParameterSpec, ...]
    flag_map: Mapping[str, OptionBinding]
    known_flags: tuple[str, ...]
    tty_guards: tuple[ParameterSpec, ...] = ()

    @staticmethod
    def is_negative_number(token: str) -> bool:
        r"""Return `True` if `token` is a negative integer or floating-point literal (e.g. `-42`, `-1.5`, `-.5`)."""
        if len(token) < 2 or token[0] != "-" or token[1] not in "0123456789.":
            return False
        try:
            float(token)
            return True
        except ValueError:
            return False

    @staticmethod
    def fuzzy_suggest(candidate: str, pool: Sequence[str]) -> tuple[str, ...]:
        r"""Compute close string matches via `difflib.get_close_matches` for error suggestions."""
        if not candidate or not pool:
            return ()
        return tuple(get_close_matches(candidate, pool))

    @staticmethod
    def clone_default(val: Any) -> Any:
        r"""Return a shallow copy of mutable collection defaults so runs cannot mutate cached specs."""
        if isinstance(val, list):
            return list(val)
        if isinstance(val, set):
            return set(val)
        if isinstance(val, dict):
            return dict(val)
        return val

    @classmethod
    def compile(cls, specs: Sequence[ParameterSpec]) -> Self:
        r"""Compile a stateless `ScanPlan` from an ordered sequence of `ParameterSpec` items.

        Args:
            specs (Sequence[ParameterSpec]): Parameter specifications to index.

        Returns:
            Self: Compiled `ScanPlan` instance.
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
        r"""Raise `ParseError` (exit code 2) if `value` targets a standard stream attached to an interactive TTY.

        Args:
            kind (PipeStreamName): Standard stream direction to guard (`"stdin"` or `"stdout"`).
            value (Any): Scalar path/string or iterable of paths/strings to inspect for stream sentinels.
            label (str | None): Optional CLI argument/flag label prefixed onto default error messages.
            message (str | None): Optional custom error message overriding the default guidance.
            hint_flag (str | None): Optional option flag (e.g. `"-o"`) rendered in stdout guidance.
            metavar (str): Metavar placeholder rendered in stdout guidance.
            prog (str): Command path attached to the raised `ParseError`.
            usage (str): Compact usage synopsis attached to the raised `ParseError`.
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
        r"""Validate all declarative `Arg(block_tty=...)` guards against bound parameter values."""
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

    def _builtin_flag_pool(
        self,
        *,
        allow_version: bool,
        enable_agent_flags: bool,
    ) -> tuple[str, ...]:
        pool: list[str] = list(self.known_flags)
        for g_flag in ("-h", "--help", "-V", "--verbose"):
            if g_flag not in self.flag_map:
                pool.append(g_flag)
        if allow_version:
            for v_flag in ("-v", "--version"):
                if v_flag not in self.flag_map:
                    pool.append(v_flag)
        if enable_agent_flags:
            for a_flag in ("--json", "--dry-run", "--schema", "--help-md", "--skill"):
                if a_flag not in self.flag_map:
                    pool.append(a_flag)
        return tuple(pool)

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
        r"""Scan and coerce leaf CLI tokens into parameter values without intermediate `Namespace` objects.

        Args:
            tokens (Sequence[str]): Raw CLI string tokens for this command level.
            prog (str): Program or command path label used in error messages.
            usage (str): Formatted plain-text usage line attached to any `ParseError`.
            allow_version (bool): Whether `-v` / `--version` is active at this level.
            enable_agent_flags (bool): Whether opt-in agent flags (`--json`, `--dry-run`, etc.) are enabled.

        Returns:
            ScanResult: Resolved parameter dictionary and runtime mode flags.

        Raises:
            ParseError: If unknown flags, invalid values/choices, or missing required arguments are detected.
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
                match tok:
                    case "--schema":
                        return ScanResult(values={}, verbose=verbose, json_mode=json_mode, eager_action="schema")
                    case "--help-md":
                        return ScanResult(values={}, verbose=verbose, json_mode=json_mode, eager_action="help_md")
                    case "--skill":
                        return ScanResult(values={}, verbose=verbose, json_mode=json_mode, eager_action="skill")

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
