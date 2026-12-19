r"""Immutable pre-compiled command dispatch specifications (`DataclassBinding`, `CallPlan`, `CommandSpec`)."""

import dataclasses
import types
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any, Self

from clio.docstr import CompiledSpecs, DataclassTree, DocstringParser, DocstringSpec
from clio.parser import ScanPlan


@dataclass(frozen=True, slots=True)
class DataclassBinding:
    r"""Immutable recursive descriptor for hydrating a `@dataclass` parameter or command from parsed CLI flags.

    Attributes:
        param_name (str): Parameter or field name on the target callable or parent `@dataclass` (`""` for root).
        dc_cls (type[Any]): Target `@dataclass` type to instantiate.
        field_map (tuple[tuple[str, str], ...]): Pairs of `(dc_field_name, cli_spec_name)` for direct fields.
        nested (tuple[DataclassBinding, ...]): Recursive child bindings for nested flattenable `@dataclass` fields.
        required_fields (tuple[tuple[str, str], ...]): Pairs of `(dc_field_name, cli_flag_label)` for originally
            required fields (enforced when an `optional_none` dataclass is activated).
        optional_none (bool): Whether this dataclass accepts `None` and defaults to `None` (lazy hydration).
        is_positional_only (bool): Whether the parameter is positional-only in the target callable.
        default_instance (Any): Optional default `@dataclass` instance preserved via `dataclasses.replace()`.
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
        r"""Build a recursive `DataclassBinding` from a compiled [`DataclassTree`][clio.docstr.DataclassTree]."""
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
        r"""Return all CLI parameter names consumed by this dataclass and any nested child dataclasses."""
        names = {cli_name for _, cli_name in self.field_map}
        for child in self.nested:
            names.update(child.consumed_cli_names())
        return frozenset(names)

    def is_activated(self, provided: frozenset[str] | None, values: Mapping[str, Any]) -> bool:
        r"""Return `True` when at least one CLI flag or env value in this dataclass subtree was provided."""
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
        r"""Return CLI parameter names belonging to unactivated `optional_none` subtrees."""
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
        r"""Return missing required CLI flag labels for active (including lazily activated) `@dataclass` nodes."""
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
        r"""Resolve hydrated direct and nested field keyword arguments for `self.dc_cls`."""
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
        r"""Instantiate or update `self.dc_cls` from parsed CLI values (or return `None` if inactive optional)."""
        if self.optional_none and not self.is_activated(provided, values):
            return None
        dc_kwargs = self.resolve_fields(values, provided=provided, skip_fields=skip_fields)
        if self.default_instance is not None and isinstance(self.default_instance, self.dc_cls):
            return dataclasses.replace(self.default_instance, **dc_kwargs)
        return self.dc_cls(**dc_kwargs)


@dataclass(frozen=True, slots=True)
class CallPlan:
    r"""Immutable, pre-compiled execution dispatch plan for synchronous and `async` callables.

    Eliminates runtime `inspect.signature`, `annotationlib`, and `Namespace` overhead
    when invoking synchronous or asynchronous commands.

    Attributes:
        has_custom_call (bool): Whether `__call__` was overridden on the command class.
        is_async (bool): Whether the target callable is an `async def` coroutine function.
        pos_params (tuple[str, ...]): Positional-only parameter names in declaration order.
        kw_params (tuple[str, ...]): Keyword-capable parameter names.
        dc_bindings (tuple[DataclassBinding, ...]): Parameter-level `@dataclass` bindings.
        self_dc_binding (DataclassBinding | None): Root `@dataclass` binding when a `Command` is a `@dataclass`.
        init_only_names (frozenset[str]): Parameter names consumed exclusively by `self` hydration.
        skip_init_fields (frozenset[str]): Defaulted `self` fields overridden by required `__call__` parameters.
        has_var_kw (bool): Whether the target callable accepts `**kwargs`.
        consumed_names (frozenset[str]): Parameter names explicitly bound by parameters or dataclass fields.
        simple_kw_names (tuple[str, ...]): Fast-path parameter names when only standard keyword parameters are used.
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
        r"""Construct a `CallPlan` directly from a [`CompiledSpecs`][clio.docstr.CompiledSpecs] result."""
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
        r"""Compile a stateless `CallPlan` for an arbitrary sync or `async` callable using `annotationlib`."""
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
        r"""Compile a stateless `CallPlan` from a command class's `__call__` method using `annotationlib`."""
        if not DocstringParser.has_custom_call(cmd_cls):
            return cls(has_custom_call=False)
        return cls.compile_callable(cmd_cls.__call__, owner=cmd_cls, allow_self_dc=True)

    def inactive_cli_names(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> frozenset[str]:
        r"""Return CLI parameter names belonging to unactivated `optional_none` `@dataclass` subtrees."""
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
        r"""Validate conditional required flags across any active `@dataclass` bindings."""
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
        r"""Execute `fn` using the pre-compiled parameter binding plan.

        Args:
            fn (Callable[..., Any]): Target callable to invoke.
            values (Mapping[str, Any]): Coerced CLI argument dictionary.
            provided (frozenset[str] | None): Explicitly provided CLI/env parameter names.

        Returns:
            Any: Return value (or coroutine when `is_async` is `True`) produced by `fn`.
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
        r"""Execute `command.__call__` using the pre-compiled parameter binding plan.

        Args:
            command (Any): Active command instance.
            values (Mapping[str, Any]): Coerced CLI argument dictionary.
            provided (frozenset[str] | None): Explicitly provided CLI/env parameter names.

        Returns:
            Any: Return value (or coroutine when `is_async` is `True`) produced by `command.__call__`.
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
        r"""Extract resolved command argument bindings from `values` without executing `__call__`.

        Args:
            values (Mapping[str, Any]): Coerced CLI parameter values.
            provided (frozenset[str] | None): Explicitly provided CLI/env parameter names.

        Returns:
            dict[str, Any]: Mapping of resolved parameter names to bound values.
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
    r"""Immutable, pre-compiled class metadata, scanner, and dispatch specification for a command.

    Attributes:
        name (str): Default command trigger name.
        aliases (tuple[str, ...]): Immutable tuple of command aliases.
        description (str): Cleaned command description text.
        help_text (str): Single-line command summary text.
        docstring_spec (DocstringSpec): Cached docstring and parameter introspection result.
        call_plan (CallPlan): Pre-compiled `__call__` dispatch plan.
        scan_plan (ScanPlan): Pre-compiled $O(1)$ CLI token scanner.
    """

    name: str
    aliases: tuple[str, ...]
    description: str
    help_text: str
    docstring_spec: DocstringSpec
    call_plan: CallPlan
    scan_plan: ScanPlan

    @staticmethod
    def get_cmd_meta(target_cls: type[Any], attr: str, default: Any = "") -> Any:
        r"""Extract class-level command metadata (`name`, `aliases`, `description`, `help_text`) safely.

        Handles `@dataclass(slots=True)` classes where slotted attributes become `member_descriptor`
        objects and distinguishes `init=True` CLI fields from command metadata without evaluating `__annotate__`.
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
        r"""Compile an immutable `CommandSpec` for a `BaseCommand` subclass.

        Args:
            cmd_cls (type[Any]): Target command subclass.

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

        return cls(
            name=raw_name,
            aliases=raw_aliases,
            description=raw_desc,
            help_text=raw_help,
            docstring_spec=doc_spec,
            call_plan=CallPlan.compile(cmd_cls),
            scan_plan=ScanPlan.compile(doc_spec.specs),
        )
