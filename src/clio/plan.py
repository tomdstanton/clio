r"""Pre-compiled command execution plans and cached command specifications (`CallPlan`, `CommandSpec`)."""

import dataclasses
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Self

from clio.arg import ParameterSpec
from clio.docstr import CompiledSpecs, DataclassBinding, DocstringParser
from clio.parser import ScanPlan


@dataclass(frozen=True, slots=True)
class CallPlan:
    r"""Pre-built call plan that maps parsed CLI values to a function or command without re-inspecting signatures.

    Built once when a command is compiled, then reused on every invocation to bind positional
    arguments, keyword arguments, nested `@dataclass` parameters, and `**kwargs`.

    Attributes:
        has_custom_call (bool): Whether the command class defines its own `__call__` method.
        is_async (bool): Whether the target callable is an `async def` coroutine function.
        pos_params (tuple[str, ...]): Positional-only parameter names in declaration order.
        kw_params (tuple[str, ...]): Regular positional-or-keyword and keyword-only parameter names.
        dc_bindings (tuple[DataclassBinding, ...]): Bindings for `@dataclass` parameters.
        self_dc_binding (DataclassBinding | None): Root dataclass binding when a `Command` is also a `@dataclass`.
        init_only_names (frozenset[str]): CLI names consumed only when populating `self`.
        skip_init_fields (frozenset[str]): Defaulted `self` fields overridden by required `__call__` parameters.
        has_var_kw (bool): Whether the callable accepts extra `**kwargs`.
        consumed_names (frozenset[str]): All CLI names explicitly bound by parameters or dataclass fields.
        simple_kw_names (tuple[str, ...]): Fast-path parameter names when only plain keyword arguments exist.

    Examples:
        ```python
        from clio.docstr import DocstringParser
        from clio.plan import CallPlan


        def power(base: int, exp: int = 2) -> int:
            return base**exp


        plan = CallPlan.from_compiled(DocstringParser.compile_callable(power))
        assert plan.invoke_callable(power, {"base": 3, "exp": 4}) == 81
        ```
    """

    has_custom_call: bool = False
    is_async: bool = False
    pos_params: tuple[str, ...] = ()
    kw_params: tuple[str, ...] = ()
    dc_bindings: tuple[DataclassBinding, ...] = ()
    self_dc_binding: DataclassBinding | None = None
    init_only_names: frozenset[str] = frozenset()
    skip_init_fields: frozenset[str] = frozenset()
    has_var_kw: bool = False
    consumed_names: frozenset[str] = frozenset()
    simple_kw_names: tuple[str, ...] = ()

    @classmethod
    def from_compiled(cls, compiled: CompiledSpecs, *, has_custom_call: bool = True) -> Self:
        r"""Build a `CallPlan` from a [`CompiledSpecs`][clio.docstr.CompiledSpecs] object.

        Args:
            compiled (CompiledSpecs): Compiled parameter and dataclass metadata.
            has_custom_call (bool): Whether the target defines a runnable `__call__`.

        Returns:
            Self: Ready-to-use `CallPlan`.
        """
        dc_bindings = compiled.dc_bindings
        self_dc_binding = compiled.self_dc_binding
        consumed: set[str] = set(compiled.pos_params) | set(compiled.kw_params) | set(compiled.init_only_names)
        for binding in dc_bindings:
            consumed.update(binding.consumed_cli_names())
        if self_dc_binding is not None:
            consumed.update(self_dc_binding.consumed_cli_names())

        simple_kw: tuple[str, ...] = ()
        if (
            compiled.kw_params
            and not compiled.pos_params
            and not dc_bindings
            and self_dc_binding is None
            and not compiled.init_only_names
            and not compiled.has_var_kw
        ):
            simple_kw = compiled.kw_params

        return cls(
            has_custom_call=has_custom_call,
            is_async=compiled.is_async,
            pos_params=compiled.pos_params,
            kw_params=compiled.kw_params,
            dc_bindings=dc_bindings,
            self_dc_binding=self_dc_binding,
            init_only_names=compiled.init_only_names,
            skip_init_fields=compiled.skip_init_fields,
            has_var_kw=compiled.has_var_kw,
            consumed_names=frozenset(consumed),
            simple_kw_names=simple_kw,
        )

    def inactive_cli_names(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> frozenset[str]:
        r"""Return CLI parameter names owned by unused optional (`| None`) `@dataclass` subtrees.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            frozenset[str]: Parameter names belonging to inactive optional dataclasses.
        """
        inactive: set[str] = set()
        if self.self_dc_binding is not None:
            inactive.update(self.self_dc_binding.inactive_cli_names(provided, values))
        for binding in self.dc_bindings:
            inactive.update(binding.inactive_cli_names(provided, values))
        return frozenset(inactive)

    def missing_required_flags(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> list[str]:
        r"""Check for missing required CLI flags across all active `@dataclass` bindings.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            list[str]: Missing required flag labels, if any.
        """
        missing: list[str] = []
        if self.self_dc_binding is not None:
            missing.extend(
                self.self_dc_binding.missing_required_flags(
                    provided,
                    values,
                    skip_fields=self.skip_init_fields,
                )
            )
        for binding in self.dc_bindings:
            missing.extend(binding.missing_required_flags(provided, values))
        return missing

    def invoke_callable(
        self,
        fn: Callable[..., Any],
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> Any:
        r"""Call `fn` using the pre-compiled argument mapping and `@dataclass` builders.

        Args:
            fn (Callable[..., Any]): Target function or method to invoke.
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            Any: Return value (or coroutine if `is_async` is `True`) produced by `fn`.
        """
        if self.simple_kw_names:
            return fn(**{name: values[name] for name in self.simple_kw_names if name in values})

        pos_args: list[Any] = []
        kw_args: dict[str, Any] = {}
        pos_dc_map = {b.param_name: b for b in self.dc_bindings if b.is_positional_only} if self.dc_bindings else {}

        for name in self.pos_params:
            if (dc_b := pos_dc_map.get(name)) is not None:
                pos_args.append(dc_b.hydrate(values, provided=provided))
            elif name in values:
                pos_args.append(values[name])

        for name in self.kw_params:
            if name in values:
                kw_args[name] = values[name]

        for binding in self.dc_bindings:
            if not binding.is_positional_only:
                kw_args[binding.param_name] = binding.hydrate(values, provided=provided)

        if self.has_var_kw:
            consumed = self.consumed_names
            for key, val in values.items():
                if key not in consumed:
                    kw_args[key] = val

        return fn(*pos_args, **kw_args)

    def invoke(
        self,
        command: Any,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> Any:
        r"""Populate any `@dataclass` fields on `command` and call `command.__call__`.

        Args:
            command (Any): Active command instance.
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            Any: Return value (or coroutine if `is_async` is `True`) produced by `command.__call__`.
        """
        if self.self_dc_binding is not None:
            hydrated = self.self_dc_binding.resolve_fields(
                values,
                provided=provided,
                skip_fields=self.skip_init_fields,
            )
            for field_name, field_val in hydrated.items():
                object.__setattr__(command, field_name, field_val)
        return self.invoke_callable(command.__call__, values, provided=provided)

    def resolve_arguments(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> dict[str, Any]:
        r"""Build the final Python argument dictionary from parsed CLI values without running the command.

        Used by `--dry-run` to show exact bound arguments and constructed `@dataclass` instances.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            dict[str, Any]: Map of parameter names to final bound Python values.
        """
        if self.simple_kw_names:
            return {name: values[name] for name in self.simple_kw_names if name in values}

        if not self.has_custom_call:
            return dict(values)

        resolved: dict[str, Any] = {}
        if self.self_dc_binding is not None:
            resolved.update(
                self.self_dc_binding.resolve_fields(
                    values,
                    provided=provided,
                    skip_fields=self.skip_init_fields,
                )
            )

        pos_dc_names = {b.param_name for b in self.dc_bindings if b.is_positional_only}
        for name in self.pos_params:
            if name not in pos_dc_names and name in values:
                resolved[name] = values[name]

        for name in self.kw_params:
            if name in values:
                resolved[name] = values[name]

        for binding in self.dc_bindings:
            resolved[binding.param_name] = binding.hydrate(values, provided=provided)

        if self.has_var_kw:
            consumed = self.consumed_names
            for key, val in values.items():
                if key not in consumed:
                    resolved[key] = val

        return resolved


@dataclass(frozen=True, slots=True)
class CommandSpec:
    r"""Cached metadata, argument scanner, and call plan compiled once per command class.

    Attributes:
        name (str): Default command trigger name.
        aliases (tuple[str, ...]): Alternative trigger names for the command.
        description (str): Full command description text for `--help`.
        help_text (str): Short one-line summary for parent subcommand tables.
        specs (tuple[ParameterSpec, ...]): Compiled ordered CLI parameter specifications.
        call_plan (CallPlan): Pre-built execution plan for calling `__call__`.
        scan_plan (ScanPlan): Pre-built CLI flag and positional argument scanner.
        sections (Mapping[str, str]): Merged documentation sections (`notes`, `tips`, `important`,
            `warnings`, `examples`, `see_also`, `references`).

    Examples:
        ```python
        from clio.command import Command
        from clio.plan import CommandSpec


        class Ping(Command):
            '''Check service connectivity.'''

            def __call__(self, host: str = "localhost") -> str:
                return host


        spec = CommandSpec.compile(Ping)
        assert spec.name == "ping"
        ```
    """

    name: str
    aliases: tuple[str, ...]
    description: str
    help_text: str
    specs: tuple[ParameterSpec, ...]
    call_plan: CallPlan
    scan_plan: ScanPlan
    sections: Mapping[str, str] = field(default_factory=dict)

    @property
    def examples(self) -> str:
        r"""Resolved `examples` section Markdown body, or `""` when none is defined."""
        return self.sections.get("examples", "")

    @staticmethod
    def get_cmd_meta(target_cls: type[Any], attr: str, default: Any = "") -> Any:
        r"""Safely read class-level command metadata (`name`, `aliases`, `description`, `help_text`).

        Handles slotted `@dataclass` classes without mistaking `init=True` CLI fields (such as a
        field named `name: str`) or slot descriptors for command metadata.

        Args:
            target_cls (type[Any]): Command or `@dataclass` class to inspect.
            attr (str): Metadata attribute name to look up.
            default (Any): Fallback value when `attr` is not set as class metadata.

        Returns:
            Any: Resolved class metadata value, or `default`.
        """
        if dataclasses.is_dataclass(target_cls):
            for f in dataclasses.fields(target_cls):
                if f.name == attr:
                    if f.init:
                        return default
                    if f.default is not dataclasses.MISSING:
                        return f.default
                    if f.default_factory is not dataclasses.MISSING:
                        return f.default_factory()
                    return default

        val = getattr(target_cls, attr, default)
        if isinstance(val, types.MemberDescriptorType):
            return default
        return val

    @classmethod
    def compile(cls, cmd_cls: type[Any]) -> Self:
        r"""Compile a complete, cached `CommandSpec` for a command class.

        Args:
            cmd_cls (type[Any]): Subclass of [`BaseCommand`][clio.command.BaseCommand] to compile.

        Returns:
            Self: Compiled `CommandSpec` instance.
        """
        doc_desc, doc_help = DocstringParser.parse_description(cmd_cls)
        doc_sections = DocstringParser.parse_sections(cmd_cls)
        if DocstringParser.has_custom_call(cmd_cls):
            self_dc = cmd_cls if dataclasses.is_dataclass(cmd_cls) else None
            compiled = DocstringParser.compile_callable(
                cmd_cls.__call__,
                owner=cmd_cls,
                doc_source=cmd_cls,
                self_dc_cls=self_dc,
            )
            specs = compiled.specs
            call_plan = CallPlan.from_compiled(compiled, has_custom_call=True)
        elif dataclasses.is_dataclass(cmd_cls):
            specs, self_binding = DocstringParser.compile_dataclass(cmd_cls)
            call_plan = CallPlan(
                has_custom_call=False,
                self_dc_binding=self_binding,
                consumed_names=self_binding.consumed_cli_names(),
            )
        else:
            specs = ()
            call_plan = CallPlan(has_custom_call=False)

        raw_name = str(cls.get_cmd_meta(cmd_cls, "name", "") or cmd_cls.__name__.lower())
        raw_aliases = tuple(cls.get_cmd_meta(cmd_cls, "aliases", ()) or ())
        raw_desc = str(cls.get_cmd_meta(cmd_cls, "description", "") or doc_desc)
        raw_help = str(cls.get_cmd_meta(cmd_cls, "help_text", ""))
        if not raw_help:
            if doc_help and raw_desc == doc_desc:
                raw_help = doc_help
            elif raw_desc:
                raw_help = raw_desc.strip().split("\n", 1)[0]

        merged_sections = DocstringParser.merge_sections(
            doc_sections,
            overrides=cls.get_cmd_meta(cmd_cls, "sections", None),
            examples=cls.get_cmd_meta(cmd_cls, "examples", None),
        )

        return cls(
            name=raw_name,
            aliases=raw_aliases,
            description=raw_desc,
            help_text=raw_help,
            specs=specs,
            call_plan=call_plan,
            scan_plan=ScanPlan.compile(specs),
            sections=merged_sections,
        )
