r"""Command-line argument metadata (`Arg`) and parameter type conversion and schema helpers (`ParameterSpec`)."""

import dataclasses
import enum
import inspect
import numbers
import os
import re
import types
from annotationlib import Format, ForwardRef, type_repr
from collections.abc import Callable, Iterable, Mapping, Sequence
from collections.abc import Set as AbstractSet
from dataclasses import dataclass
from inspect import Parameter, _ParameterKind
from typing import Annotated, Any, Literal, Self, TypeAliasType, Union, get_args, get_origin

from clio.agent import AgentResult, PipeStreamName


@dataclass(frozen=True, slots=True)
class Arg:
    r"""Extra command-line settings attached to a parameter via `typing.Annotated[T, Arg(...)]`.

    Use `Arg` inside a function, command, or `@dataclass` type annotation to add short
    flags, custom help text, environment variable fallbacks, allowed choices, help panel
    groups, custom parsers, nested dataclass flag prefixes, or terminal-safety guards.

    Attributes:
        short (str | Sequence[str]): Short flag or extra option aliases (for example `"-w"` or `("-w", "--jobs")`).
        help (str): Help description for this parameter (overrides any docstring `Args:` entry).
        metavar (str | None): Custom placeholder shown in usage and help lines (for example `"PORT"`).
        choices (Sequence[Any] | None): Explicit list of allowed values.
        env (str | None): Environment variable name used as a fallback value when the flag is omitted.
        positional (bool | None): Force this parameter to be positional (`True`) or a `--flag` option (`False`).
        group (str | None): Custom section heading in `--help` and Markdown docs (for example `"Network"`).
        parser (Callable[[str], Any] | None): Custom function that converts a raw CLI string into the target value.
            Also prevents a `@dataclass` parameter from being unpacked into separate flags.
        prefix (str | bool | None): Prefix added when unpacking a `@dataclass` parameter or nested field.
            `True` uses the parameter or field name; a string uses that custom prefix.
        block_tty (PipeStreamName | None): Refuse `"-"`, `"stdin"`/`"/dev/stdin"`, or `"stdout"`/`"/dev/stdout"`
            when that standard stream is connected to an interactive terminal (`"stdin"` or `"stdout"`).

    Examples:
        ```python
        from pathlib import Path
        from typing import Annotated
        from clio.arg import Arg


        def process(
            src: Annotated[Path, Arg(help="Input file or '-' for stdin.", block_tty="stdin")],
            workers: Annotated[int, Arg(short="-w", env="WORKERS", group="Performance")] = 4,
            out: Annotated[Path, Arg(short="-o", block_tty="stdout")] = Path("-"),
        ) -> None:
            ...
        ```
    """

    short: str | Sequence[str] = ()
    help: str = ""
    metavar: str | None = None
    choices: Sequence[Any] | None = None
    env: str | None = None
    positional: bool | None = None
    group: str | None = None
    parser: Callable[[str], Any] | None = None
    prefix: str | bool | None = None
    block_tty: PipeStreamName | None = None

    @staticmethod
    def resolve_prefix(prefix: str | bool | None, fallback_name: str) -> str | None:
        r"""Normalize an `Arg.prefix` setting into a clean underscore-separated prefix segment.

        Args:
            prefix (str | bool | None): Prefix setting (`True`, custom string, `False`, or `None`).
            fallback_name (str): Parameter or field name used when `prefix` is `True`.

        Returns:
            str | None: Normalized prefix segment, or `None` when prefixing is disabled.
        """
        if prefix is True:
            cleaned = fallback_name.strip().replace("-", "_").strip("_")
            return cleaned or None
        if isinstance(prefix, str):
            cleaned = prefix.strip().replace("-", "_").strip("_")
            return cleaned or None
        return None

    @property
    def short_flags(self) -> tuple[str, ...]:
        r"""Normalized tuple of short or extra option flag strings."""
        if isinstance(self.short, str):
            return (self.short,) if self.short else ()
        return tuple(flag for flag in self.short if flag)

    def merge(self, other: Self) -> Self:
        r"""Combine two `Arg` instances so non-empty fields in `other` override fields in `self`.

        Short flags from both instances are preserved without duplicates.

        Args:
            other (Self): Higher-priority `Arg` settings.

        Returns:
            Self: Merged `Arg` instance.
        """
        merged_short = (*self.short_flags, *(f for f in other.short_flags if f not in self.short_flags))
        return type(self)(
            short=merged_short,
            help=other.help or self.help,
            metavar=other.metavar if other.metavar is not None else self.metavar,
            choices=other.choices if other.choices is not None else self.choices,
            env=other.env if other.env is not None else self.env,
            positional=other.positional if other.positional is not None else self.positional,
            group=other.group if other.group is not None else self.group,
            parser=other.parser if other.parser is not None else self.parser,
            prefix=other.prefix if other.prefix is not None else self.prefix,
            block_tty=other.block_tty if other.block_tty is not None else self.block_tty,
        )


@dataclass(frozen=True, slots=True)
class ParameterSpec:
    r"""Normalized description of a single CLI parameter extracted from a function or `@dataclass`.

    Holds the parameter's name, unwrapped Python type, default value, help description,
    and optional [`Arg`][clio.arg.Arg] metadata. Handles converting raw CLI strings into
    typed Python values and generating JSON Schema property entries.

    Attributes:
        name (str): Python parameter or field name.
        annotation (Any): Unwrapped target type (stripped of `Annotated`, `type` aliases, and `| None`).
        default (Any): Default value, or `inspect.Parameter.empty` if required.
        docstring (str): Resolved help text from `Arg.help`, field metadata, or the docstring.
        is_optional (bool): Whether the parameter accepts `None` or defines a default value.
        kind (inspect._ParameterKind): Signature parameter kind (positional-only, keyword-only, etc.).
        arg_meta (Arg | None): Extra [`Arg`][clio.arg.Arg] metadata from `Annotated`, if present.

    Examples:
        ```python
        from clio.arg import Arg, ParameterSpec

        spec = ParameterSpec(
            name="workers",
            annotation=int,
            default=4,
            docstring="Number of worker threads.",
            is_optional=True,
            arg_meta=Arg(short="-w"),
        )
        assert spec.option_flags == ("-w", "--workers")
        assert spec.coerce_value("8") == 8
        ```
    """

    name: str
    annotation: Any
    default: Any = Parameter.empty
    docstring: str = ""
    is_optional: bool = False
    kind: _ParameterKind = Parameter.POSITIONAL_OR_KEYWORD
    arg_meta: Arg | None = None

    @staticmethod
    def parse_bool(value: str) -> bool:
        r"""Convert a CLI or environment string (`true`/`false`, `yes`/`no`, `1`/`0`, `on`/`off`) to a `bool`.

        Args:
            value (str): Raw text token from the command line or an environment variable.

        Returns:
            bool: Parsed boolean value.

        Raises:
            ValueError: If `value` is not a recognized boolean word.
        """
        match value.strip().lower():
            case "1" | "true" | "t" | "yes" | "y" | "on":
                return True
            case "0" | "false" | "f" | "no" | "n" | "off":
                return False
            case _:
                raise ValueError(f"invalid boolean value: {value!r}")

    @classmethod
    def substitute_type_params(cls, tp_expr: Any, param_map: Mapping[Any, Any]) -> Any:
        r"""Replace generic type parameters inside a parameterized `type` alias with concrete types.

        Args:
            tp_expr (Any): Underlying type expression from a generic `type` alias.
            param_map (Mapping[Any, Any]): Map from type parameter objects to concrete type arguments.

        Returns:
            Any: Concrete type expression with type parameters substituted.
        """
        if not param_map:
            return tp_expr
        if tp_expr in param_map:
            return param_map[tp_expr]

        origin = get_origin(tp_expr)
        if origin is None:
            return tp_expr

        args = get_args(tp_expr)
        if not args:
            return tp_expr

        if origin is Annotated:
            base_sub = cls.substitute_type_params(args[0], param_map)
            return Annotated[(base_sub, *args[1:])]  # type: ignore[valid-type]

        if origin in (types.UnionType, Union):
            sub_args = [cls.substitute_type_params(a, param_map) for a in args]
            acc = sub_args[0]
            for nxt in sub_args[1:]:
                acc = acc | nxt
            return acc

        sub_tuple = tuple(Ellipsis if a is Ellipsis else cls.substitute_type_params(a, param_map) for a in args)
        try:
            return origin[sub_tuple[0] if len(sub_tuple) == 1 else sub_tuple]
        except TypeError:
            return tp_expr

    @staticmethod
    def eval_forward_ref(ref: ForwardRef, owner: Any = None) -> Any:
        r"""Resolve a deferred forward reference to its runtime type, returning `ref` unchanged if unavailable.

        Args:
            ref (ForwardRef): Forward reference object to evaluate.
            owner (Any): Enclosing class or function namespace used for name lookup.

        Returns:
            Any: Resolved type object, or the original `ref` if it cannot be resolved yet.
        """
        try:
            return ref.evaluate(owner=owner, format=Format.FORWARDREF)
        except NameError, AttributeError, TypeError, SyntaxError:
            return ref

    @classmethod
    def unwrap_annotation(
        cls,
        raw_ann: Any,
        *,
        owner: Any = None,
    ) -> tuple[Any, bool, Arg | None]:
        r"""Peel `Annotated`, `type` aliases, forward references, and `| None` wrappers off a type hint.

        Args:
            raw_ann (Any): Raw type annotation from a function signature or `@dataclass` field.
            owner (Any): Enclosing class or function used when evaluating forward references.

        Returns:
            tuple[Any, bool, Arg | None]: A `(inner_type, accepts_none, arg_meta)` tuple.
        """
        arg_meta: Arg | None = None
        has_none = False
        current = raw_ann

        while True:
            if isinstance(current, ForwardRef):
                evaluated = cls.eval_forward_ref(current, owner=owner)
                if evaluated is not current and not isinstance(evaluated, ForwardRef):
                    current = evaluated
                    continue
                break

            if isinstance(current, TypeAliasType):
                current = current.__value__
                continue

            origin = get_origin(current)
            if isinstance(origin, TypeAliasType):
                type_params = origin.__type_params__
                type_args = get_args(current)
                param_map = dict(zip(type_params, type_args, strict=False))
                current = cls.substitute_type_params(origin.__value__, param_map)
                continue

            if origin is Annotated:
                ann_args = get_args(current)
                current = ann_args[0]
                layer_meta: Arg | None = None
                for meta_item in ann_args[1:]:
                    if isinstance(meta_item, Arg):
                        layer_meta = meta_item if layer_meta is None else layer_meta.merge(meta_item)
                    elif isinstance(meta_item, str) and meta_item.strip():
                        str_arg = Arg(help=meta_item.strip())
                        layer_meta = str_arg if layer_meta is None else layer_meta.merge(str_arg)
                if layer_meta is not None:
                    arg_meta = layer_meta if arg_meta is None else layer_meta.merge(arg_meta)
                continue

            if origin in (types.UnionType, Union):
                union_args = [
                    cls.eval_forward_ref(a, owner=owner) if isinstance(a, ForwardRef) else a for a in get_args(current)
                ]
                non_none = [a for a in union_args if a is not type(None)]
                if len(non_none) < len(union_args):
                    has_none = True
                if len(non_none) == 1:
                    current = non_none[0]
                    continue
                if non_none and all(cls._is_variadic_type(b) for b in non_none):
                    current = non_none[0]
                    continue
                if union_args:
                    acc = non_none[0] if non_none else type(None)
                    for nxt in non_none[1:]:
                        acc = acc | nxt
                    current = acc
                break

            break

        container_origin = get_origin(current)
        if container_origin in (list, tuple, set, Sequence, Iterable, AbstractSet):
            c_args = get_args(current)
            if c_args and any(isinstance(a, ForwardRef) for a in c_args):
                eval_args = tuple(
                    cls.eval_forward_ref(a, owner=owner) if isinstance(a, ForwardRef) else a for a in c_args
                )
                try:
                    current = container_origin[eval_args[0] if len(eval_args) == 1 else eval_args]
                except TypeError:
                    pass

        return current, has_none, arg_meta

    @classmethod
    def coerce_scalar(cls, raw: Any, target_ann: Any, param_name: str) -> Any:
        r"""Convert a single CLI value into `target_ann` (handling `bool`, `Literal`, `Enum`, and callables).

        Args:
            raw (Any): Raw string token or already-typed value.
            target_ann (Any): Expected scalar type annotation.
            param_name (str): Parameter name included in validation error messages.

        Returns:
            Any: Converted Python value.

        Raises:
            ValueError: If `raw` is not a valid choice or cannot be converted to `target_ann`.
        """
        if isinstance(target_ann, TypeAliasType) or isinstance(get_origin(target_ann), TypeAliasType):
            target_ann, _, _ = cls.unwrap_annotation(target_ann)

        origin = get_origin(target_ann)
        if origin is Annotated:
            target_ann, _, meta = cls.unwrap_annotation(target_ann)
            if meta is not None and meta.parser is not None:
                if isinstance(raw, str):
                    return meta.parser(raw)
                if isinstance(target_ann, type) and get_origin(target_ann) is None and isinstance(raw, target_ann):
                    return raw
                return meta.parser(str(raw))
            origin = get_origin(target_ann)

        if target_ann is bool:
            return raw if isinstance(raw, bool) else cls.parse_bool(str(raw))

        if origin is Literal:
            choices = list(get_args(target_ann))
            coerced = raw
            if choices:
                choice_types = {type(c) for c in choices}
                if len(choice_types) == 1:
                    only_type = next(iter(choice_types))
                    if only_type is bool:
                        coerced = raw if isinstance(raw, bool) else cls.parse_bool(str(raw))
                    elif not isinstance(raw, only_type):
                        coerced = only_type(raw)
                elif isinstance(raw, str):
                    for c in choices:
                        if str(c) == raw:
                            coerced = c
                            break
            if coerced not in choices:
                raise ValueError(f"Invalid choice {raw!r} for '{param_name}' (choose from {choices})")
            return coerced

        if isinstance(target_ann, type) and issubclass(target_ann, enum.Enum):
            if isinstance(raw, target_ann):
                return raw
            for member in target_ann:
                if raw == member.value or str(raw) == str(member.value):
                    return member
            if isinstance(raw, str):
                for member in target_ann:
                    if member.name == raw or member.name.lower() == raw.lower():
                        return member
            valid = [m.value for m in target_ann]
            raise ValueError(f"Invalid choice {raw!r} for '{param_name}' (choose from {valid})")

        if (
            target_ann not in (inspect.Parameter.empty, Any, object)
            and origin is None
            and not isinstance(target_ann, ForwardRef)
            and callable(target_ann)
        ):
            if isinstance(target_ann, type) and isinstance(raw, target_ann):
                return raw
            return target_ann(raw)

        return raw

    @classmethod
    def is_cli_coercible_scalar(cls, ann: Any, *, owner: Any = None) -> bool:
        r"""Check whether `ann` is a single-token type that can be parsed from a CLI string.

        Recognizes built-in primitives, paths, `Enum`, `Literal`, standard-library value types
        (such as `UUID`, `Decimal`, `datetime`, `IPv4Address`), custom `Arg(parser=...)`, and
        single-argument string-constructible classes.

        Args:
            ann (Any): Type annotation to test.
            owner (Any): Optional enclosing class or function for resolving forward references.

        Returns:
            bool: `True` if a single CLI token can be converted into `ann`.
        """
        unwrapped, _, arg_meta = cls.unwrap_annotation(ann, owner=owner)
        if arg_meta is not None and arg_meta.parser is not None:
            return True
        if unwrapped in (inspect.Parameter.empty, Any, object) or isinstance(unwrapped, ForwardRef):
            return False

        origin = get_origin(unwrapped)
        if origin is Literal:
            return True
        if origin in (types.UnionType, Union):
            branches = [a for a in get_args(unwrapped) if a is not type(None)]
            return bool(branches) and all(cls.is_cli_coercible_scalar(b, owner=owner) for b in branches)

        if origin is not None or not isinstance(unwrapped, type):
            return False

        if issubclass(unwrapped, (bool, int, float, str, bytes, bytearray, os.PathLike, enum.Enum)):
            return True
        if unwrapped.__module__ in ("decimal", "uuid", "ipaddress", "datetime", "re"):
            return True

        if unwrapped is not object and "__init__" in unwrapped.__dict__ and not dataclasses.is_dataclass(unwrapped):
            try:
                sig = inspect.signature(unwrapped.__init__)
            except ValueError, TypeError:
                return False
            params = [
                p
                for idx, p in enumerate(sig.parameters.values())
                if not (idx == 0 and p.name == "self")
                and p.kind not in (Parameter.VAR_POSITIONAL, Parameter.VAR_KEYWORD)
            ]
            req_pos = [
                p
                for p in params
                if p.default is Parameter.empty
                and p.kind in (Parameter.POSITIONAL_ONLY, Parameter.POSITIONAL_OR_KEYWORD)
            ]
            req_kw = [p for p in params if p.default is Parameter.empty and p.kind == Parameter.KEYWORD_ONLY]
            if len(req_pos) == 1 and not req_kw:
                first_ann = req_pos[0].annotation
                return first_ann in (Parameter.empty, str, Any, "str")
        return False

    @classmethod
    def is_cli_coercible_annotation(cls, raw_ann: Any, *, owner: Any = None) -> bool:
        r"""Check whether `raw_ann` can be parsed directly from CLI arguments as a scalar or collection.

        Args:
            raw_ann (Any): Type annotation to test.
            owner (Any): Optional enclosing class or function for resolving forward references.

        Returns:
            bool: `True` when `raw_ann` is a supported scalar, list/set/sequence, or typed tuple.
        """
        unwrapped, _, arg_meta = cls.unwrap_annotation(raw_ann, owner=owner)
        if arg_meta is not None and arg_meta.parser is not None:
            return True
        if cls.is_cli_coercible_scalar(unwrapped, owner=owner):
            return True

        origin = get_origin(unwrapped)
        if origin in (list, set, frozenset, Sequence, Iterable, AbstractSet):
            args = get_args(unwrapped)
            return bool(args) and cls.is_cli_coercible_scalar(args[0], owner=owner)
        if origin is tuple:
            args = get_args(unwrapped)
            if len(args) == 2 and args[1] is Ellipsis:
                return cls.is_cli_coercible_scalar(args[0], owner=owner)
            return (
                bool(args) and Ellipsis not in args and all(cls.is_cli_coercible_scalar(a, owner=owner) for a in args)
            )
        return False

    @property
    def has_default(self) -> bool:
        r"""Whether the parameter defines a default value."""
        return self.default is not inspect.Parameter.empty

    @property
    def is_positional(self) -> bool:
        r"""Whether the parameter maps to a positional CLI argument."""
        if self.arg_meta is not None:
            if self.arg_meta.positional is not None:
                return self.arg_meta.positional
            if self.arg_meta.short_flags:
                return False
        return not self.has_default and self.kind in (
            inspect.Parameter.POSITIONAL_ONLY,
            inspect.Parameter.POSITIONAL_OR_KEYWORD,
        )

    @property
    def flag_name(self) -> str:
        r"""Primary CLI argument or `--kebab-case` option flag name."""
        return self.name if self.is_positional else f"--{self.name.replace('_', '-')}"

    @property
    def option_flags(self) -> tuple[str, ...]:
        r"""All CLI flag strings (including short flags from `Arg.short`)."""
        if self.is_positional:
            return (self.name,)
        primary = self.flag_name
        if self.arg_meta is None or not self.arg_meta.short_flags:
            return (primary,)
        flags = list(self.arg_meta.short_flags)
        if primary not in flags:
            flags.append(primary)
        return tuple(flags)

    @property
    def negated_flag(self) -> str | None:
        r"""Negated `--no-<name>` option flag for non-positional boolean parameters, or `None`."""
        if self.annotation is bool and not self.is_positional:
            return f"--no-{self.name.replace('_', '-')}"
        return None

    @property
    def show_negated_in_help(self) -> bool:
        r"""Whether `--no-<name>` should be displayed alongside `--<name>` in help output."""
        return self.negated_flag is not None and (not self.has_default or self.default is not False)

    @property
    def type_label(self) -> str:
        r"""Readable name of the parameter's Python type (for example `int`, `Path`, `list[str]`)."""
        if self.annotation is inspect.Parameter.empty:
            return "str"
        if isinstance(self.annotation, ForwardRef):
            return self.annotation.__forward_arg__
        return type_repr(self.annotation)

    @property
    def choices_tuple(self) -> tuple[Any, ...] | None:
        r"""Tuple of allowed choice values if constrained by `Arg.choices`, `Literal`, or `Enum`."""
        if self.arg_meta is not None and self.arg_meta.choices is not None:
            return tuple(self.arg_meta.choices)

        ann = self.annotation
        origin = get_origin(ann)
        if origin is Literal:
            return tuple(get_args(ann))
        if isinstance(ann, type) and issubclass(ann, enum.Enum):
            return tuple(member.value for member in ann)

        if origin in (list, set, Sequence, Iterable, AbstractSet) or (
            origin is tuple and (not get_args(ann) or Ellipsis in get_args(ann))
        ):
            item_args = get_args(ann)
            if item_args:
                item_ann = item_args[0]
                if get_origin(item_ann) is Literal:
                    return tuple(get_args(item_ann))
                if isinstance(item_ann, type) and issubclass(item_ann, enum.Enum):
                    return tuple(member.value for member in item_ann)

        return None

    @staticmethod
    def _is_variadic_type(ann: Any) -> bool:
        r"""Return `True` when `ann` is a variable-length collection annotation."""
        origin = get_origin(ann)
        if origin in (list, set, frozenset, Sequence, Iterable, AbstractSet) or ann in (list, set, frozenset):
            return True
        if ann is tuple:
            return True
        if origin is tuple:
            args = get_args(ann)
            return not args or (len(args) == 2 and args[1] is Ellipsis)
        return False

    @property
    def is_variadic_collection(self) -> bool:
        r"""Whether the parameter accepts a variable-length sequence of CLI tokens."""
        return self._is_variadic_type(self.annotation)

    @property
    def fixed_tuple_types(self) -> tuple[Any, ...] | None:
        r"""Element types when `annotation` is a fixed-length `tuple[T1, T2, ...]`, else `None`."""
        ann = self.annotation
        if get_origin(ann) is tuple:
            args = get_args(ann)
            if args and not (len(args) == 2 and args[1] is Ellipsis):
                if args == ((),):
                    return ()
                return tuple(args)
        return None

    @property
    def token_arity(self) -> tuple[int, int | None]:
        r"""Tuple `(min_tokens, max_tokens)` consumed per occurrence (`None` max means unbounded)."""
        if self.annotation is bool and not self.is_positional:
            return (0, 0)
        fixed = self.fixed_tuple_types
        if fixed is not None:
            n = len(fixed)
            return (n, n)
        if self.is_variadic_collection:
            min_tok = 0 if (self.has_default or not self.is_required) else 1
            return (min_tok, None)
        return (1, 1)

    @property
    def group(self) -> str | None:
        r"""Named help panel / Markdown table group from `Arg.group`, or `None`."""
        if self.arg_meta is not None and self.arg_meta.group:
            return self.arg_meta.group
        return None

    @staticmethod
    def _scalar_badge(ann: Any) -> str:
        r"""Format a concise uppercase terminal type badge for a scalar annotation."""
        if ann is inspect.Parameter.empty or ann is str or ann in (Any, object):
            return "TEXT"
        if ann is int:
            return "INT"
        if ann is float:
            return "FLOAT"
        if ann is bool:
            return "BOOL"
        if isinstance(ann, type) and issubclass(ann, os.PathLike):
            return "PATH"
        if ann is dict or get_origin(ann) in (dict, Mapping):
            return "KEY=VAL"
        if isinstance(ann, ForwardRef):
            return ann.__forward_arg__.upper()
        return type_repr(ann).upper()

    @property
    def badge_label(self) -> str:
        r"""Concise type or choices badge rendered in multi-column `--help` panels."""
        if not self.is_positional and self.annotation is bool:
            return ""
        if self.arg_meta is not None and self.arg_meta.metavar is not None:
            return self.arg_meta.metavar
        choices = self.choices_tuple
        if choices is not None:
            return "{" + "|".join(str(c) for c in choices) + "}"
        fixed = self.fixed_tuple_types
        if fixed is not None and fixed:
            return " ".join(self._scalar_badge(t) for t in fixed)
        if self.is_variadic_collection:
            elem_args = get_args(self.annotation)
            elem = self._scalar_badge(elem_args[0]) if elem_args else "TEXT"
            return f"{elem}..."
        return self._scalar_badge(self.annotation)

    @property
    def metavar_label(self) -> str:
        r"""Placeholder label rendered in usage and option help columns."""
        if self.arg_meta is not None and self.arg_meta.metavar is not None:
            return self.arg_meta.metavar
        choices = self.choices_tuple
        if choices is not None:
            return "{" + ",".join(str(c) for c in choices) + "}"
        fixed = self.fixed_tuple_types
        if fixed is not None and fixed:
            base = self.name.upper()
            return " ".join(f"{base}{i + 1}" for i in range(len(fixed)))
        return self.name.upper()

    @property
    def is_required(self) -> bool:
        r"""Whether this parameter is required when invoking the command."""
        if self.has_default:
            return False
        if self.arg_meta is not None and self.arg_meta.env and self.arg_meta.env in os.environ:
            return False
        return True

    @classmethod
    def normalize_default_scalar(cls, value: Any) -> Any:
        r"""Convert a scalar default value into a clean, platform-independent CLI display value.

        Unwraps `Enum` members, `os.PathLike` objects, `bytes`, compiled regex patterns,
        numeric subclasses, and other CLI value types (`UUID`, `Decimal`, `IPv4Address`,
        dates, custom classes) so documentation never prints platform-specific constructor
        representations like `PosixPath('-')` or `Decimal('0.5')`.

        Args:
            value (Any): Scalar default value from a signature or `@dataclass` field.

        Returns:
            Any: Plain primitive (`bool`, `int`, `float`, `str`, `bytes`, or `None`).
        """
        match value:
            case None | bool() | int() | float() | str():
                return value
            case enum.Enum():
                return cls.normalize_default_scalar(value.value)
            case os.PathLike():
                raw = os.fspath(value)
                return raw if isinstance(raw, str) else raw.decode("utf-8", "replace")
            case bytes() | bytearray() | memoryview():
                raw_bytes = bytes(value)
                try:
                    return raw_bytes.decode()
                except UnicodeDecodeError:
                    return raw_bytes
            case re.Pattern():
                return value.pattern
            case numbers.Integral():
                return int(value)
            case numbers.Real():
                return float(value)
            case _:
                return str(value)

    def _normalized_collection_items(self, raw: Any) -> list[Any]:
        r"""Normalize elements of a collection default, sorting unordered sets deterministically."""
        items = [self.normalize_default_scalar(item) for item in raw]
        if isinstance(raw, (set, frozenset)):
            items.sort(key=str)
        return items

    def format_markdown_default(self) -> str:
        r"""Format this parameter's default value (or `*required*`) for Markdown tables.

        Unwraps single-item variadic defaults such as `(Path("-"),)` to `` `'-'` ``,
        formats multi-item variadic defaults as `` `'a', 'b'` ``, formats empty variadic
        defaults as `` `None` ``, and preserves fixed-length tuples such as `` `('localhost', 8080)` ``.

        Returns:
            str: Markdown-formatted default string or `*required*`.
        """
        if self.is_required:
            return "*required*"
        if not self.has_default or self.default is None:
            return "`None`"
        if self.fixed_tuple_types is not None and isinstance(self.default, (tuple, list)):
            norm_tuple = tuple(self.normalize_default_scalar(item) for item in self.default)
            return f"`{norm_tuple!r}`"
        if self.is_variadic_collection or isinstance(self.default, (list, tuple, set, frozenset)):
            items = self._normalized_collection_items(self.default)
            if not items:
                return "`None`"
            if len(items) == 1:
                return f"`{items[0]!r}`"
            return f"`{', '.join(repr(item) for item in items)}`"
        if isinstance(self.default, Mapping):
            norm_map = {str(k): self.normalize_default_scalar(v) for k, v in self.default.items()}
            return f"`{norm_map!r}`"
        return f"`{self.normalize_default_scalar(self.default)!r}`"

    def format_help_default(self) -> str | None:
        r"""Format this parameter's default value for terminal `--help` `[default: ...]` hints.

        Returns `None` when the parameter has no default, defaults to `None`, or defaults to
        an empty string, empty mapping, or empty variadic collection.

        Returns:
            str | None: Clean display string for `[default: ...]`, or `None` to omit the badge.
        """
        if self.is_required or not self.has_default or self.default is None:
            return None
        if self.fixed_tuple_types is not None and isinstance(self.default, (tuple, list)):
            norm_tuple = tuple(self.normalize_default_scalar(item) for item in self.default)
            return str(norm_tuple)
        if self.is_variadic_collection or isinstance(self.default, (list, tuple, set, frozenset)):
            items = self._normalized_collection_items(self.default)
            if not items:
                return None
            if len(items) == 1:
                return str(items[0])
            return ", ".join(str(item) for item in items)
        if isinstance(self.default, Mapping):
            if not self.default:
                return None
            return str({str(k): self.normalize_default_scalar(v) for k, v in self.default.items()})
        norm = self.normalize_default_scalar(self.default)
        if norm == "":
            return None
        return str(norm)

    @classmethod
    def _annotation_to_json_schema(cls, ann: Any) -> dict[str, Any]:
        r"""Map a resolved Python type annotation to a JSON Schema Draft 2020-12 property fragment."""
        if isinstance(ann, TypeAliasType) or isinstance(get_origin(ann), TypeAliasType):
            ann, _, _ = cls.unwrap_annotation(ann)

        if ann is inspect.Parameter.empty or ann in (Any, object) or isinstance(ann, ForwardRef):
            return {"type": "string"}

        origin = get_origin(ann)
        if origin is Annotated:
            return cls._annotation_to_json_schema(get_args(ann)[0])

        if origin in (types.UnionType, Union):
            non_none = [a for a in get_args(ann) if a is not type(None)]
            if len(non_none) == 1:
                return cls._annotation_to_json_schema(non_none[0])
            return {"anyOf": [cls._annotation_to_json_schema(a) for a in non_none]}

        if origin is Literal:
            choices = list(get_args(ann))
            schema: dict[str, Any] = {"enum": [AgentResult.serialize(c) for c in choices]}
            choice_types = {type(c) for c in choices}
            if len(choice_types) == 1:
                only_type = next(iter(choice_types))
                type_schema = cls._annotation_to_json_schema(only_type)
                if "type" in type_schema:
                    schema["type"] = type_schema["type"]
            return schema

        if origin is tuple:
            args = get_args(ann)
            if args and not (len(args) == 2 and args[1] is Ellipsis):
                if args == ((),):
                    return {"type": "array", "maxItems": 0}
                prefix = [cls._annotation_to_json_schema(a) for a in args]
                return {
                    "type": "array",
                    "prefixItems": prefix,
                    "minItems": len(prefix),
                    "maxItems": len(prefix),
                }
            items_schema = cls._annotation_to_json_schema(args[0]) if args else {"type": "string"}
            return {"type": "array", "items": items_schema}

        if origin in (list, set, frozenset, Sequence, Iterable, AbstractSet) or ann in (list, tuple, set, frozenset):
            item_args = get_args(ann)
            items_schema = cls._annotation_to_json_schema(item_args[0]) if item_args else {"type": "string"}
            return {"type": "array", "items": items_schema}

        if origin in (dict, Mapping) or ann in (dict, Mapping):
            return {"type": "object"}

        match ann:
            case _ if ann is bool:
                return {"type": "boolean"}
            case _ if ann is int:
                return {"type": "integer"}
            case _ if ann is float:
                return {"type": "number"}
            case _ if ann is str:
                return {"type": "string"}
            case type() if issubclass(ann, os.PathLike):
                return {"type": "string", "format": "path"}
            case type() if issubclass(ann, enum.Enum):
                return {"type": "string", "enum": [AgentResult.serialize(e.value) for e in ann]}
            case _:
                return {"type": "string"}

    def to_json_schema(self) -> dict[str, Any]:
        r"""Build a JSON Schema property dictionary describing this parameter.

        Includes `type`, `description`, `default`, `enum` choices, and `x-clio-*` metadata
        fields for CLI flags, positional status, environment variables, and terminal guards.

        Returns:
            dict[str, Any]: JSON Schema Draft 2020-12 property fragment.
        """
        schema = self._annotation_to_json_schema(self.annotation)
        meta = self.arg_meta

        if meta is not None and meta.choices is not None:
            schema["enum"] = [AgentResult.serialize(c) for c in meta.choices]

        if self.docstring:
            schema["description"] = self.docstring

        if self.has_default and self.default is not None:
            schema["default"] = AgentResult.serialize(self.default)

        if self.is_positional:
            schema["x-clio-positional"] = True
        else:
            schema["x-clio-flags"] = list(self.option_flags)

        if meta is not None and meta.env:
            schema["x-clio-env"] = meta.env

        if meta is not None and meta.block_tty is not None:
            schema["x-clio-block-tty"] = meta.block_tty

        return schema

    def _apply_custom_parser(self, raw: Any, parser: Callable[[str], Any]) -> Any:
        r"""Convert a single value using an explicit `Arg.parser` callable."""
        if isinstance(raw, str):
            return parser(raw)
        if (
            isinstance(self.annotation, type)
            and get_origin(self.annotation) is None
            and isinstance(raw, self.annotation)
        ):
            return raw
        return parser(str(raw))

    def coerce_value(self, value: Any) -> Any:
        r"""Validate and convert a raw CLI token, environment string, or token list into `self.annotation`.

        Args:
            value (Any): Raw token, comma-separated string, or list of tokens.

        Returns:
            Any: Converted Python value matching `self.annotation`.

        Raises:
            ValueError: If `value` has the wrong number of tuple items, is not an allowed choice,
                or fails type conversion.
        """
        if value is None:
            return None

        ann = self.annotation
        origin = get_origin(ann)
        meta = self.arg_meta
        custom_parser = meta.parser if meta is not None else None

        explicit_choices: list[Any] | None = (
            list(meta.choices) if meta is not None and meta.choices is not None else None
        )

        fixed = self.fixed_tuple_types
        if fixed is not None:
            raw_seq = [p.strip() for p in value.split(",") if p.strip()] if isinstance(value, str) else list(value)
            if len(raw_seq) != len(fixed):
                raise ValueError(f"Expected {len(fixed)} values for '{self.name}', got {len(raw_seq)}")
            coerced_tuple = tuple(
                (custom_parser(raw_item) if isinstance(raw_item, str) else raw_item)
                if custom_parser is not None
                else self.coerce_scalar(raw_item, elem_ann, self.name)
                for raw_item, elem_ann in zip(raw_seq, fixed, strict=True)
            )
            if explicit_choices is not None:
                for item in coerced_tuple:
                    if item not in explicit_choices:
                        raise ValueError(f"Invalid choice {item!r} for '{self.name}' (choose from {explicit_choices})")
            return coerced_tuple

        if self.is_variadic_collection:
            raw_items = [p.strip() for p in value.split(",") if p.strip()] if isinstance(value, str) else list(value)
            if custom_parser is not None:
                coerced_items = [custom_parser(item) if isinstance(item, str) else item for item in raw_items]
            else:
                item_args = get_args(ann)
                if item_args:
                    item_ann = item_args[0]
                    coerced_items = [self.coerce_scalar(item, item_ann, self.name) for item in raw_items]
                else:
                    coerced_items = raw_items

            if explicit_choices is not None:
                for item in coerced_items:
                    if item not in explicit_choices:
                        raise ValueError(f"Invalid choice {item!r} for '{self.name}' (choose from {explicit_choices})")

            if origin is tuple or ann is tuple:
                return tuple(coerced_items)
            if origin in (set, AbstractSet) or ann is set:
                return set(coerced_items)
            if origin is frozenset or ann is frozenset:
                return frozenset(coerced_items)
            return list(coerced_items)

        coerced = (
            self._apply_custom_parser(value, custom_parser)
            if custom_parser is not None
            else self.coerce_scalar(value, ann, self.name)
        )
        if explicit_choices is not None and coerced not in explicit_choices:
            if isinstance(coerced, enum.Enum) and coerced.value in explicit_choices:
                return coerced
            raise ValueError(f"Invalid choice {coerced!r} for '{self.name}' (choose from {explicit_choices})")
        return coerced
