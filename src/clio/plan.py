r"""Pre-compiled argument binding and command execution plans (`DataclassBinding`, `CallPlan`, `CommandSpec`)."""

import dataclasses
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any, Self

from clio.docstr import CompiledSpecs, DataclassTree, DocstringParser, DocstringSpec
from clio.parser import ScanPlan


@dataclass(frozen=True, slots=True)
class DataclassBinding:
    r"""Reusable plan for building a `@dataclass` (and any nested `@dataclass` fields) from parsed CLI flags.

    Attributes:
        param_name (str): Parameter or field name on the target callable or parent dataclass (`""` for the root class).
        dc_cls (type[Any]): Target `@dataclass` class to instantiate.
        field_map (tuple[tuple[str, str], ...]): Pairs of `(dataclass_field, cli_param_name)` for direct fields.
        nested (tuple[DataclassBinding, ...]): Child bindings for nested `@dataclass` fields.
        required_fields (tuple[tuple[str, str], ...]): Pairs of `(dataclass_field, cli_flag)` for required fields
            checked whenever an optional `Dataclass | None` group becomes active.
        optional_none (bool): Whether the parameter defaults to `None` and is only built if at least one of its
            flags is supplied.
        is_positional_only (bool): Whether this dataclass is passed as a positional-only argument.
        default_instance (Any): Default dataclass instance updated via `dataclasses.replace()` when provided.

    Examples:
        ```python
        from dataclasses import dataclass, field
        from clio.docstr import DocstringParser
        from clio.plan import DataclassBinding


        @dataclass
        class Endpoint:
            host: str
            port: int = 8080


        _, tree = DocstringParser.compile_dataclass(Endpoint)
        binding = DataclassBinding.from_tree(tree)
        assert binding.hydrate({"host": "localhost", "port": 9000}) == Endpoint("localhost", 9000)
        ```
    """

    param_name: str
    dc_cls: type[Any]
    field_map: tuple[tuple[str, str], ...] = ()
    nested: tuple[DataclassBinding, ...] = ()
    required_fields: tuple[tuple[str, str], ...] = ()
    optional_none: bool = False
    is_positional_only: bool = False
    default_instance: Any = None

    @classmethod
    def from_tree(cls, tree: DataclassTree) -> Self:
        r"""Build a recursive `DataclassBinding` from a compiled [`DataclassTree`][clio.docstr.DataclassTree].

        Args:
            tree (DataclassTree): Unpacked dataclass blueprint produced by [`DocstringParser`][clio.docstr.DocstringParser].

        Returns:
            Self: Runtime binding ready to validate and construct `tree.dc_cls`.
        """
        return cls(
            param_name=tree.param_name,
            dc_cls=tree.dc_cls,
            field_map=tree.field_map,
            nested=tuple(cls.from_tree(ch) for ch in tree.nested),
            required_fields=tree.required_fields,
            optional_none=tree.optional_none,
            is_positional_only=tree.is_positional_only,
            default_instance=tree.default_instance,
        )

    def consumed_cli_names(self) -> frozenset[str]:
        r"""Return every CLI parameter name owned by this dataclass and its nested dataclasses.

        Returns:
            frozenset[str]: All CLI parameter names consumed by this subtree.
        """
        names = {cli_name for _, cli_name in self.field_map}
        for child in self.nested:
            names.update(child.consumed_cli_names())
        return frozenset(names)

    def is_activated(self, provided: frozenset[str] | None, values: Mapping[str, Any]) -> bool:
        r"""Check whether any CLI flag or environment variable in this dataclass subtree was supplied.

        Args:
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.
            values (Mapping[str, Any]): Parsed parameter values keyed by CLI parameter name.

        Returns:
            bool: `True` if at least one field in this dataclass or a nested child was supplied.
        """
        if provided is not None:
            if any(cli_name in provided for _, cli_name in self.field_map):
                return True
            return any(child.is_activated(provided, values) for child in self.nested)
        if any(cli_name in values and values[cli_name] is not None for _, cli_name in self.field_map):
            return True
        return any(child.is_activated(None, values) for child in self.nested)

    def inactive_cli_names(
        self,
        provided: frozenset[str] | None,
        values: Mapping[str, Any],
    ) -> set[str]:
        r"""Return CLI parameter names belonging to unused optional (`| None`) dataclass subtrees.

        Args:
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.
            values (Mapping[str, Any]): Parsed parameter values keyed by CLI parameter name.

        Returns:
            set[str]: CLI parameter names whose owning optional dataclass remained `None`.
        """
        if self.optional_none and not self.is_activated(provided, values):
            return set(self.consumed_cli_names())
        inactive: set[str] = set()
        for child in self.nested:
            inactive.update(child.inactive_cli_names(provided, values))
        return inactive

    def missing_required_flags(
        self,
        provided: frozenset[str] | None,
        values: Mapping[str, Any],
        *,
        skip_fields: frozenset[str] = frozenset(),
    ) -> list[str]:
        r"""Find any missing required CLI flags inside active (including newly activated optional) dataclasses.

        Args:
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.
            values (Mapping[str, Any]): Parsed parameter values keyed by CLI parameter name.
            skip_fields (frozenset[str]): Field names to skip (for example defaulted constructor fields
                overridden by a method parameter).

        Returns:
            list[str]: Missing CLI flag labels (empty when all required fields are present).
        """
        if self.optional_none and not self.is_activated(provided, values):
            return []
        cli_by_field = dict(self.field_map)
        missing: list[str] = []
        for dc_field, flag_label in self.required_fields:
            if dc_field in skip_fields:
                continue
            cli_name = cli_by_field.get(dc_field, dc_field)
            present = (
                (cli_name in provided)
                if provided is not None
                else (cli_name in values and values[cli_name] is not None)
            )
            if not present:
                missing.append(flag_label)
        for child in self.nested:
            if child.param_name not in skip_fields:
                missing.extend(child.missing_required_flags(provided, values))
        return missing

    def resolve_fields(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
        skip_fields: frozenset[str] = frozenset(),
    ) -> dict[str, Any]:
        r"""Collect direct and nested keyword arguments needed to construct `self.dc_cls`.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.
            skip_fields (frozenset[str]): Field names to exclude from the returned mapping.

        Returns:
            dict[str, Any]: Keyword arguments keyed by `self.dc_cls` field names.
        """
        dc_kwargs: dict[str, Any] = {}
        for dc_field, cli_name in self.field_map:
            if dc_field not in skip_fields and cli_name in values:
                dc_kwargs[dc_field] = values[cli_name]
        for child in self.nested:
            if child.param_name not in skip_fields:
                dc_kwargs[child.param_name] = child.hydrate(values, provided=provided)
        return dc_kwargs

    def hydrate(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
        skip_fields: frozenset[str] = frozenset(),
    ) -> Any:
        r"""Construct (or update) an instance of `self.dc_cls` from parsed CLI values.

        Returns `None` when `optional_none` is `True` and none of this dataclass's flags were
        provided. If `default_instance` is set, returns a copy updated via `dataclasses.replace()`.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.
            skip_fields (frozenset[str]): Field names to omit from construction.

        Returns:
            Any: Constructed `self.dc_cls` instance, or `None` if this optional dataclass was inactive.
        """
        if self.optional_none and not self.is_activated(provided, values):
            return None
        dc_kwargs = self.resolve_fields(values, provided=provided, skip_fields=skip_fields)
        if self.default_instance is not None and isinstance(self.default_instance, self.dc_cls):
            return dataclasses.replace(self.default_instance, **dc_kwargs)
        return self.dc_cls(**dc_kwargs)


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
        from clio.plan import CallPlan


        def power(base: int, exp: int = 2) -> int:
            return base**exp


        plan = CallPlan.compile_callable(power)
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
        dc_bindings = tuple(DataclassBinding.from_tree(tree) for tree in compiled.dc_trees)
        self_dc_binding = (
            DataclassBinding.from_tree(compiled.self_dc_tree) if compiled.self_dc_tree is not None else None
        )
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

    @classmethod
    def compile_callable(
        cls,
        call_fn: Callable[..., Any],
        *,
        owner: Any = None,
        allow_self_dc: bool = False,
    ) -> Self:
        r"""Compile a `CallPlan` for any synchronous or `async` Python callable.

        Args:
            call_fn (Callable[..., Any]): Function or method to compile.
            owner (Any): Optional enclosing class used for forward references and dataclass fusion.
            allow_self_dc (bool): If `True` and `owner` is a `@dataclass`, fuse `owner`'s fields into the plan.

        Returns:
            Self: Compiled `CallPlan`.
        """
        self_dc_cls = owner if (allow_self_dc and isinstance(owner, type) and dataclasses.is_dataclass(owner)) else None
        compiled = DocstringParser.compile_callable(
            call_fn,
            owner=owner,
            doc_source=owner if self_dc_cls is not None else None,
            self_dc_cls=self_dc_cls,
        )
        return cls.from_compiled(compiled, has_custom_call=True)

    @classmethod
    def compile(cls, cmd_cls: type[Any]) -> Self:
        r"""Compile a `CallPlan` for a command class's `__call__` method.

        Args:
            cmd_cls (type[Any]): Target command class.

        Returns:
            Self: Compiled `CallPlan` (with `has_custom_call=False` for groups without `__call__`).
        """
        if not DocstringParser.has_custom_call(cmd_cls):
            return cls(has_custom_call=False)
        return cls.compile_callable(cmd_cls.__call__, owner=cmd_cls, allow_self_dc=True)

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
        docstring_spec (DocstringSpec): Cached docstring text and parameter definitions.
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
    docstring_spec: DocstringSpec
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
        doc_spec = DocstringParser.inspect(cmd_cls)
        raw_name = str(cls.get_cmd_meta(cmd_cls, "name", "") or cmd_cls.__name__.lower())
        raw_aliases = tuple(cls.get_cmd_meta(cmd_cls, "aliases", ()) or ())
        raw_desc = str(cls.get_cmd_meta(cmd_cls, "description", "") or doc_spec.description)
        raw_help = str(cls.get_cmd_meta(cmd_cls, "help_text", ""))
        if not raw_help:
            if doc_spec.help_text and raw_desc == doc_spec.description:
                raw_help = doc_spec.help_text
            elif raw_desc:
                raw_help = raw_desc.strip().split("\n", 1)[0]

        merged_sections = DocstringParser.merge_sections(
            doc_spec.sections,
            overrides=cls.get_cmd_meta(cmd_cls, "sections", None),
            examples=cls.get_cmd_meta(cmd_cls, "examples", None),
        )

        return cls(
            name=raw_name,
            aliases=raw_aliases,
            description=raw_desc,
            help_text=raw_help,
            docstring_spec=doc_spec,
            call_plan=CallPlan.compile(cmd_cls),
            scan_plan=ScanPlan.compile(doc_spec.specs),
            sections=merged_sections,
        )
