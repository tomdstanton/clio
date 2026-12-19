r"""Strict command hierarchy (`BaseCommand`, `CommandGroup`, `Command`) and class/dataclass/function adapters."""

import dataclasses
import enum
import importlib
import inspect
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterable, Mapping, Sequence
from typing import Any, ClassVar, Self, override

from clio.agent import PipeStreamName
from clio.arg import ParameterSpec
from clio.color import Colors
from clio.docstr import DocstringParser
from clio.help import HelpFormatter
from clio.markdown import MarkdownWriter
from clio.parser import ScanPlan
from clio.plan import CallPlan, CommandSpec, DataclassBinding

type CommandTarget = BaseCommand | type[Any] | Callable[..., Any]


class _LazyCommandEntry:
    r"""Internal lazy command descriptor that indexes `(name, aliases)` without triggering PEP 649 `__annotate__`."""

    __slots__ = ("_instance", "_raw", "aliases", "name")

    def __init__(self, target: CommandTarget) -> None:
        if isinstance(target, BaseCommand):
            self._raw: CommandTarget = target
            self._instance: BaseCommand | None = target
            self.name: str = target.name
            self.aliases: tuple[str, ...] = tuple(target.aliases)
            return

        if isinstance(target, type):
            if issubclass(target, BaseCommand):
                if inspect.isabstract(target):
                    raise TypeError(f"Can't instantiate abstract command class {target.__name__}")
                self._raw = target
                self._instance = None
                self.name = str(CommandSpec.get_cmd_meta(target, "name", "") or target.__name__.lower())
                self.aliases = tuple(CommandSpec.get_cmd_meta(target, "aliases", ()) or ())
                return
            if dataclasses.is_dataclass(target):
                if not DocstringParser.has_custom_call(target):
                    raise TypeError(
                        f"Dataclass {target.__name__!r} must either define '__call__' or be wrapped with Command.from_dataclass()."
                    )
                self._raw = target
                self._instance = None
                self.name = str(CommandSpec.get_cmd_meta(target, "name", "") or target.__name__.lower())
                self.aliases = tuple(CommandSpec.get_cmd_meta(target, "aliases", ()) or ())
                return
            if BaseCommand.is_static_namespace(target):
                self._raw = target
                self._instance = None
                self.name = str(CommandSpec.get_cmd_meta(target, "name", "") or target.__name__.lower())
                self.aliases = tuple(CommandSpec.get_cmd_meta(target, "aliases", ()) or ())
                return
            raise TypeError(
                f"Expected a BaseCommand, CommandGroup, @dataclass, static namespace class, or function, got {target!r}"
            )

        if callable(target):
            unwrapped = inspect.unwrap(target)
            raw_name = str(getattr(unwrapped, "__name__", "") or getattr(target, "__name__", "") or "command")
            if raw_name == "<lambda>":
                raw_name = "lambda"
            self._raw = target
            self._instance = None
            self.name = raw_name
            self.aliases = (raw_name.replace("_", "-"),) if "_" in raw_name else ()
            return

        raise TypeError(
            f"Expected a BaseCommand, CommandGroup, @dataclass, static namespace class, or function, got {target!r}"
        )

    def summary(self) -> str:
        r"""Return single-line command summary text without evaluating parameter annotations."""
        if self._instance is not None:
            return self._instance.help_text or self._instance.description
        if isinstance(self._raw, type):
            explicit_help = str(CommandSpec.get_cmd_meta(self._raw, "help_text", ""))
            if explicit_help:
                return explicit_help
            explicit_desc = str(CommandSpec.get_cmd_meta(self._raw, "description", ""))
            if explicit_desc:
                return explicit_desc.strip().split("\n", 1)[0]
        _, doc_help = DocstringParser.parse_description(self._raw)
        return doc_help

    def resolve(self, cli: Any = None) -> BaseCommand:
        r"""Instantiate (if needed) and bind the underlying `BaseCommand`."""
        if self._instance is None:
            self._instance = BaseCommand.coerce_subcommand(self._raw)
        if cli is not None:
            object.__setattr__(self._instance, "cli", cli)
        return self._instance


class BaseCommand(ABC):
    r"""Abstract base class providing shared metadata, lazy subcommand routing, and introspection.

    Subclasses should inherit from [`Command`][clio.command.Command] for executable leaf/hybrid
    commands or [`CommandGroup`][clio.command.CommandGroup] for pure subcommand namespaces.

    Attributes:
        name (str): Identifier name used to trigger command on CLI.
        aliases (Sequence[str]): Alternative trigger names or abbreviations for command.
        description (str): Detailed text explanation shown in command help.
        help_text (str): Brief single-line summary shown in parent subcommand tables.
        subcommands (Sequence[CommandTarget]): Declarative child subcommands (classes, dataclasses, or instances).
        cli (Any): Parent root CLI host application reference.
    """

    _spec: ClassVar[CommandSpec | None] = None
    _CLI_CLS: ClassVar[type[Any] | None] = None

    name: str = ""
    aliases: Sequence[str] = ()
    description: str = ""
    help_text: str = ""
    subcommands: Sequence[CommandTarget] = ()
    cli: Any
    _sub_entries: list[_LazyCommandEntry]
    _sub_route_map: dict[str, _LazyCommandEntry]

    @classmethod
    def _get_cli_cls(cls) -> type[Any]:
        r"""Return the registered root `Cli` class without introducing a static import cycle."""
        if cls._CLI_CLS is None:
            cls._CLI_CLS = importlib.import_module("clio.cli").Cli
        return cls._CLI_CLS

    @staticmethod
    def is_static_namespace(target: Any) -> bool:
        r"""Return `True` when `target` is a static namespace class exposing public `@classmethod`/`@staticmethod`s."""
        if not isinstance(target, type):
            return False
        if issubclass(target, (BaseCommand, BaseException, enum.Enum)) or target.__name__ == "Cli":
            return False
        if dataclasses.is_dataclass(target) or getattr(target, "_is_protocol", False):
            return False
        if DocstringParser.has_custom_call(target):
            return False

        blocks_instantiation = "__new__" in target.__dict__
        has_custom_init = any(
            "__init__" in b.__dict__ and not DocstringParser._is_ignored_base(b) for b in target.__mro__
        )
        if has_custom_init and not blocks_instantiation:
            return False

        if any(not k.startswith("_") and type(v).__name__ == "Cli" for k, v in target.__dict__.items()):
            return False

        return any(
            not attr.startswith("_") and isinstance(raw, (staticmethod, classmethod))
            for attr, raw in target.__dict__.items()
        )

    @classmethod
    def coerce_subcommand(cls, cmd: CommandTarget) -> BaseCommand:
        r"""Instantiate a `BaseCommand` class or wrap a `@dataclass`, static namespace, or callable."""
        if isinstance(cmd, BaseCommand):
            return cmd
        if isinstance(cmd, type):
            if issubclass(cmd, BaseCommand):
                base_cls: type[BaseCommand] = cmd
                if dataclasses.is_dataclass(cmd):
                    inst: BaseCommand = object.__new__(base_cls)
                    for f in dataclasses.fields(cmd):
                        if f.default is not dataclasses.MISSING:
                            object.__setattr__(inst, f.name, f.default)
                        elif f.default_factory is not dataclasses.MISSING:
                            object.__setattr__(inst, f.name, f.default_factory())
                    BaseCommand.__init__(inst)
                    return inst
                return cmd()
            if dataclasses.is_dataclass(cmd):
                return Command.from_dataclass(cmd)
            if cls.is_static_namespace(cmd):
                return CommandGroup.from_namespace(cmd)
            raise TypeError(
                f"Expected a BaseCommand, CommandGroup, @dataclass, static namespace class, or function, got {cmd!r}"
            )
        if callable(cmd):
            return Command.from_function(cmd)
        raise TypeError(
            f"Expected a BaseCommand, CommandGroup, @dataclass, static namespace class, or function, got {cmd!r}"
        )

    def __init_subclass__(cls, **kwargs: Any) -> None:
        r"""Reset `_spec` slot on subclass definition for lazy compilation via `get_spec()`."""
        super().__init_subclass__(**kwargs)
        cls._spec = None

    @classmethod
    def get_spec(cls) -> CommandSpec:
        r"""Return (and lazily compile on first access) the `CommandSpec` for this command class."""
        spec = cls.__dict__.get("_spec")
        if spec is None:
            spec = CommandSpec.compile(cls)
            cls._spec = spec
        return spec

    @abstractmethod
    def _is_executable(self) -> bool:
        r"""Return whether this command class defines an executable action handler."""

    def __init__(self) -> None:
        r"""Initialize command instance from pre-compiled `CommandSpec` and index subcommands lazily."""
        spec = type(self).get_spec()
        object.__setattr__(self, "cli", None)

        raw_name = getattr(self, "name", "")
        object.__setattr__(self, "name", raw_name or spec.name)
        raw_aliases = getattr(self, "aliases", ())
        object.__setattr__(self, "aliases", list(raw_aliases) if raw_aliases else list(spec.aliases))
        raw_desc = getattr(self, "description", "")
        object.__setattr__(self, "description", raw_desc or spec.description)
        raw_help = getattr(self, "help_text", "")
        if not raw_help:
            if spec.help_text and self.description == spec.description:
                object.__setattr__(self, "help_text", spec.help_text)
            elif self.description:
                object.__setattr__(self, "help_text", self.description.strip().split("\n", 1)[0])

        object.__setattr__(self, "_sub_entries", [])
        object.__setattr__(self, "_sub_route_map", {})

        cls_subcommands: Sequence[CommandTarget] = ()
        for base in type(self).__mro__:
            if base is BaseCommand:
                break
            if "subcommands" in base.__dict__:
                cls_subcommands = base.__dict__["subcommands"] or ()
                break

        if cls_subcommands:
            self.add_subcommand(*cls_subcommands)

        self.register_subcommands()

    def register_subcommands(self) -> None:  # noqa: B027
        r"""Hook for subclasses to register child subcommands via [`add_subcommand`][clio.command.BaseCommand.add_subcommand]."""

    def add_subcommand(self, *commands: CommandTarget) -> Self:
        r"""Lazily index one or more child subcommands without compiling parameter specs."""
        for cmd in commands:
            entry = _LazyCommandEntry(cmd)
            self._sub_entries.append(entry)
            self._sub_route_map[entry.name] = entry
            for alias in entry.aliases:
                self._sub_route_map[alias] = entry
        return self

    def has_subcommands(self) -> bool:
        r"""Return `True` if one or more child subcommands are registered on this command."""
        return bool(self._sub_entries)

    def get_subcommands(self) -> tuple[BaseCommand, ...]:
        r"""Materialize and return all registered child subcommand instances."""
        return tuple(entry.resolve(self.cli) for entry in self._sub_entries)

    def _match_subcommand(self, token: str) -> BaseCommand | None:
        r"""Resolve and return the matching child subcommand for `token` in $O(1)$, or `None`."""
        entry = self._sub_route_map.get(token)
        if entry is None:
            return None
        return entry.resolve(self.cli)

    def _subcommand_names(self) -> tuple[str, ...]:
        r"""Return canonical child subcommand names without instantiating them."""
        return tuple(entry.name for entry in self._sub_entries)

    def _subcommand_help_rows(self) -> tuple[tuple[str, Sequence[str], str], ...]:
        r"""Return `(name, aliases, summary)` rows for `--help` without evaluating child `__annotate__`."""
        return tuple((entry.name, entry.aliases, entry.summary()) for entry in self._sub_entries)

    def get_scan_plan(self) -> ScanPlan:
        r"""Return the compiled `ScanPlan` for this command."""
        return type(self).get_spec().scan_plan

    def get_parameter_specs(self) -> tuple[ParameterSpec, ...]:
        r"""Return all `ParameterSpec` items for this command."""
        return type(self).get_spec().docstring_spec.specs

    def format_usage(
        self,
        *,
        prog_prefix: str = "",
        formatter: HelpFormatter | None = None,
    ) -> str:
        r"""Format the single-line CLI usage synopsis for this command."""
        fmt = formatter or (self.cli.config.formatter if self.cli is not None else HelpFormatter.DEFAULT)
        full_prog = f"{prog_prefix} {self.name}".strip() if self.name else prog_prefix.strip()
        scan_plan = self.get_scan_plan()
        return fmt.format_usage(
            full_prog,
            positionals=scan_plan.positionals,
            has_options=True,
            has_subcommands=self.has_subcommands(),
        )

    def format_help(
        self,
        *,
        prog_prefix: str = "",
        formatter: HelpFormatter | None = None,
    ) -> str:
        r"""Format complete ANSI help output for this command."""
        fmt = formatter or (self.cli.config.formatter if self.cli is not None else HelpFormatter.DEFAULT)
        enable_agent = self.cli.config.enable_agent_flags if self.cli is not None else False
        is_agent = self.cli.agent_mode if self.cli is not None else None
        full_prog = f"{prog_prefix} {self.name}".strip() if self.name else prog_prefix.strip()
        return fmt.format_help(
            full_prog,
            description=self.description,
            scan_plan=self.get_scan_plan(),
            subcommands=self._subcommand_help_rows(),
            subcommands_title=f"'{self.name}' subcommands",
            has_version=False,
            enable_agent_flags=enable_agent,
            agent_mode=is_agent,
        )

    def to_markdown(
        self,
        *,
        heading_level: int = 2,
        prog_prefix: str = "",
        include_global_options: bool = False,
    ) -> str:
        r"""Generate zero-dependency GitHub-flavored Markdown documentation for this command and its subcommands."""
        full_prog = f"{prog_prefix} {self.name}".strip()
        scan_plan = self.get_scan_plan()
        extra_opts = MarkdownWriter.global_option_rows(shadowed=scan_plan.flag_map) if include_global_options else ()
        alias_line = f"*Aliases:* {', '.join(f'`{a}`' for a in self.aliases)}" if self.aliases else None
        desc_parts = [p for p in (alias_line, self.description) if p]

        resolved_subs = self.get_subcommands() if self.has_subcommands() else ()
        sub_rows = [(s.name, s.aliases, s.help_text or s.description) for s in resolved_subs]
        child_blocks = [
            sub_cmd.to_markdown(
                heading_level=heading_level + 1,
                prog_prefix=full_prog,
                include_global_options=include_global_options,
            )
            for sub_cmd in resolved_subs
        ]
        return MarkdownWriter.render_command_docs(
            heading=f"`{full_prog}`",
            level=heading_level,
            description="\n\n".join(desc_parts),
            usage=self.format_usage(prog_prefix=prog_prefix),
            positionals=scan_plan.positionals,
            options=scan_plan.options,
            subcommands=sub_rows,
            child_blocks=child_blocks,
            extra_option_rows=extra_opts,
        )

    def validate_scanned_values(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> list[str]:
        r"""Return missing conditional required flag labels for any active optional `@dataclass` bindings."""
        return type(self).get_spec().call_plan.missing_required_flags(values, provided)

    def _inactive_cli_names(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> frozenset[str]:
        r"""Return CLI parameter names owned by unactivated `optional_none` `@dataclass` subtrees."""
        return type(self).get_spec().call_plan.inactive_cli_names(values, provided)

    def enforce_tty_guards(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
        prog: str = "",
        usage: str = "",
        json_capture: bool = False,
    ) -> None:
        r"""Validate all declarative `Arg(block_tty=...)` guards for active parameters on this command."""
        scan_plan = self.get_scan_plan()
        if not scan_plan.tty_guards:
            return
        scan_plan.enforce_tty_guards(
            values,
            inactive=self._inactive_cli_names(values, provided),
            prog=prog,
            usage=usage,
            json_capture=json_capture,
        )

    def guard_tty(
        self,
        kind: PipeStreamName,
        value: Any = "-",
        *,
        label: str | None = None,
        message: str | None = None,
    ) -> None:
        r"""Programmatically guard a runtime-conditional pipe stream against an interactive TTY."""
        ScanPlan.guard_tty(kind, value, label=label, message=message)

    def resolve_arguments(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> dict[str, Any]:
        r"""Resolve parsed parameter values into bound command arguments without executing `__call__`."""
        return type(self).get_spec().call_plan.resolve_arguments(values, provided=provided)

    def to_json_schema(self) -> dict[str, Any]:
        r"""Generate a JSON Schema representation of this command and any nested subcommands."""
        specs = self.get_parameter_specs()
        properties: dict[str, Any] = {}
        required: list[str] = []

        for spec in specs:
            properties[spec.name] = spec.to_json_schema()
            if spec.is_required:
                required.append(spec.name)

        schema: dict[str, Any] = {
            "type": "object",
            "title": self.name,
            "description": Colors.strip_ansi(self.description or self.help_text).strip(),
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        }
        if self.aliases:
            schema["x-clio-aliases"] = list(self.aliases)
        if self.has_subcommands():
            resolved_subs = self.get_subcommands()
            schema["subcommands"] = {sub.name: sub.to_json_schema() for sub in resolved_subs}
        return schema

    def to_skill_md(
        self,
        *,
        prog_prefix: str = "",
        enable_agent_flags: bool = False,
    ) -> str:
        r"""Generate an Agent `SKILL.md` document (with YAML frontmatter) for this command."""
        full_prog = f"{prog_prefix} {self.name}".strip()
        tips = [
            "Set `CLIO_AGENT=1` in the environment to receive token-efficient error messages and disable interactive progress spinners.",
        ]
        if enable_agent_flags:
            tips.extend(
                (
                    f"Pass `--json` (e.g. `{full_prog} --json ...`) to receive a structured JSON envelope (`ok`, `command`, `result`, `messages`, `error`).",
                    "Pass `--dry-run` to validate CLI arguments and inspect resolved parameter bindings without side effects.",
                    f"Run `{full_prog} --schema` to inspect the JSON Schema for this command.",
                )
            )
        return MarkdownWriter.render_skill_docs(
            prog=full_prog,
            description=self.help_text or self.description or f"Run {full_prog} CLI command.",
            section_title="Agent Execution Tips",
            tips=tips,
            reference_md=self.to_markdown(heading_level=2, prog_prefix=prog_prefix),
        )


class CommandGroup(BaseCommand):
    r"""Base class for branch commands that group nested subcommands without a direct action handler."""

    @override
    def _is_executable(self) -> bool:
        r"""Indicate that a `CommandGroup` requires a child subcommand."""
        return False

    @classmethod
    def from_namespace(
        cls,
        namespace_cls: type[Any],
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
    ) -> CommandGroup:
        r"""Build a `CommandGroup` exposing public `@classmethod`/`@staticmethod` members of `namespace_cls`."""
        desc, doc_help = DocstringParser.parse_description(namespace_cls)
        group = cls()
        group.name = str(name or CommandSpec.get_cmd_meta(namespace_cls, "name", "") or namespace_cls.__name__.lower())
        group.aliases = list(aliases or CommandSpec.get_cmd_meta(namespace_cls, "aliases", ()) or ())
        group.description = str(description or CommandSpec.get_cmd_meta(namespace_cls, "description", "") or desc)
        group.help_text = str(
            help_text
            or CommandSpec.get_cmd_meta(namespace_cls, "help_text", "")
            or doc_help
            or (group.description.strip().split("\n", 1)[0] if group.description else "")
        )
        for attr_name, raw_val in namespace_cls.__dict__.items():
            if attr_name.startswith("_"):
                continue
            if isinstance(raw_val, (staticmethod, classmethod)):
                bound_fn = getattr(namespace_cls, attr_name)
                if callable(bound_fn):
                    group.add_subcommand(bound_fn)
        return group


class Command(BaseCommand, ABC):
    r"""Strict abstract base class for executable synchronous or `async` CLI commands.

    Subclasses must implement `__call__`.
    """

    @override
    def _is_executable(self) -> bool:
        r"""Indicate that this command defines an executable `__call__` handler."""
        return True

    @abstractmethod
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        r"""Execute command business logic for parsed arguments."""

    def _invoke_values(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> Any:
        r"""Dispatch parsed CLI values to `self.__call__` via the pre-compiled `CallPlan`."""
        return type(self).get_spec().call_plan.invoke(self, values, provided=provided)

    @classmethod
    def run(
        cls,
        args: Sequence[str] | None = None,
        *,
        prog: str | None = None,
        description: str | None = None,
        epilog: str | None = None,
        version: str | None = None,
        catch_exceptions: Iterable[type[Exception]] = (),
        formatter: HelpFormatter = HelpFormatter.DEFAULT,
        enable_agent_flags: bool = False,
        agent_mode: bool | None = None,
    ) -> Any:
        r"""Execute this command class directly as a standalone single-command CLI application."""
        cli_cls = cls._get_cli_cls()
        return cli_cls(
            prog=prog or str(CommandSpec.get_cmd_meta(cls, "name", "") or cls.__name__.lower()),
            description=description,
            epilog=epilog,
            version=version,
            catch_exceptions=catch_exceptions,
            formatter=formatter,
            command=cls,
            enable_agent_flags=enable_agent_flags,
            agent_mode=agent_mode,
        ).run(args)

    @classmethod
    async def run_async(
        cls,
        args: Sequence[str] | None = None,
        *,
        prog: str | None = None,
        description: str | None = None,
        epilog: str | None = None,
        version: str | None = None,
        catch_exceptions: Iterable[type[Exception]] = (),
        formatter: HelpFormatter = HelpFormatter.DEFAULT,
        enable_agent_flags: bool = False,
        agent_mode: bool | None = None,
    ) -> Any:
        r"""Asynchronously execute this command class as a standalone single-command CLI on an active event loop."""
        cli_cls = cls._get_cli_cls()
        return await cli_cls(
            prog=prog or str(CommandSpec.get_cmd_meta(cls, "name", "") or cls.__name__.lower()),
            description=description,
            epilog=epilog,
            version=version,
            catch_exceptions=catch_exceptions,
            formatter=formatter,
            command=cls,
            enable_agent_flags=enable_agent_flags,
            agent_mode=agent_mode,
        ).run_async(args)

    @classmethod
    def from_dataclass(
        cls,
        dc_cls: type[Any],
        handler: Callable[[Any], Any] | None = None,
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
    ) -> DataclassCommand:
        r"""Construct an executable `Command` directly from a `@dataclass` class (including parameterized `__call__`)."""
        if not isinstance(dc_cls, type) or not dataclasses.is_dataclass(dc_cls):
            raise TypeError(f"Expected a @dataclass type, got {dc_cls!r}")
        if handler is None and not DocstringParser.has_custom_call(dc_cls):
            raise TypeError(
                f"Dataclass {dc_cls.__name__!r} is not callable; pass a 'handler' function or define '__call__'."
            )
        return DataclassCommand(
            dc_cls=dc_cls,
            handler=handler,
            name=name,
            aliases=aliases,
            description=description,
            help_text=help_text,
        )

    @classmethod
    def from_function(
        cls,
        fn: Callable[..., Any],
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
    ) -> FunctionCommand:
        r"""Construct an executable `Command` directly from a plain synchronous or `async` callable."""
        return FunctionCommand(
            fn=fn,
            name=name,
            aliases=aliases,
            description=description,
            help_text=help_text,
        )

    @classmethod
    def from_method(
        cls,
        owner_cls: type[Any],
        method_name: str,
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
    ) -> BoundMethodCommand:
        r"""Construct an executable `Command` fusing `owner_cls` constructor fields with unbound `method_name`."""
        return BoundMethodCommand(
            owner_cls=owner_cls,
            method_name=method_name,
            name=name,
            aliases=aliases,
            description=description,
            help_text=help_text,
        )


class DataclassCommand(Command):
    r"""Executable `Command` adapter backed by a `@dataclass` specification (with optional parameterized `__call__`)."""

    def __init__(
        self,
        dc_cls: type[Any],
        handler: Callable[[Any], Any] | None = None,
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
    ) -> None:
        r"""Initialize a `DataclassCommand` from a target `@dataclass` type."""
        self._dc_cls = dc_cls
        self._handler = handler
        doc_desc, doc_help = DocstringParser.parse_description(dc_cls)

        if handler is None and DocstringParser.has_custom_call(dc_cls):
            compiled = DocstringParser.compile_callable(
                dc_cls.__call__,
                owner=dc_cls,
                doc_source=dc_cls,
                self_dc_cls=dc_cls,
            )
            assert compiled.self_dc_tree is not None
            self._specs = compiled.specs
            self._dc_binding = DataclassBinding.from_tree(compiled.self_dc_tree)
            self._skip_init_fields = compiled.skip_init_fields
            has_call_args = bool(compiled.pos_params or compiled.kw_params or compiled.dc_trees or compiled.has_var_kw)
            self._call_plan: CallPlan | None = (
                CallPlan.from_compiled(dataclasses.replace(compiled, self_dc_tree=None)) if has_call_args else None
            )
        else:
            dc_specs, dc_tree = DocstringParser.compile_dataclass(dc_cls)
            self._specs = dc_specs
            self._dc_binding = DataclassBinding.from_tree(dc_tree)
            self._skip_init_fields = frozenset()
            self._call_plan = None

        self._scan_plan = ScanPlan.compile(self._specs)
        self.name = str(name or CommandSpec.get_cmd_meta(dc_cls, "name", "") or dc_cls.__name__.lower())
        self.aliases = list(aliases or CommandSpec.get_cmd_meta(dc_cls, "aliases", ()) or ())
        self.description = str(description or CommandSpec.get_cmd_meta(dc_cls, "description", "") or doc_desc)
        self.help_text = str(
            help_text
            or CommandSpec.get_cmd_meta(dc_cls, "help_text", "")
            or doc_help
            or (self.description.strip().split("\n", 1)[0] if self.description else "")
        )
        super().__init__()

    @override
    def get_scan_plan(self) -> ScanPlan:
        r"""Return the compiled `ScanPlan` for the wrapped `@dataclass`."""
        return self._scan_plan

    @override
    def get_parameter_specs(self) -> tuple[ParameterSpec, ...]:
        r"""Return the introspected `ParameterSpec` items from the wrapped `@dataclass`."""
        return self._specs

    @override
    def validate_scanned_values(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> list[str]:
        r"""Return missing conditional required flags across dataclass fields and `__call__` bindings."""
        missing = self._dc_binding.missing_required_flags(provided, values, skip_fields=self._skip_init_fields)
        if self._call_plan is not None:
            missing.extend(self._call_plan.missing_required_flags(values, provided))
        return missing

    @override
    def _inactive_cli_names(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> frozenset[str]:
        inactive = self._dc_binding.inactive_cli_names(provided, values)
        if self._call_plan is not None:
            inactive.update(self._call_plan.inactive_cli_names(values, provided))
        return frozenset(inactive)

    @override
    def resolve_arguments(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> dict[str, Any]:
        r"""Return the bound `@dataclass` field and `__call__` values from `values`."""
        resolved = self._dc_binding.resolve_fields(values, provided=provided, skip_fields=self._skip_init_fields)
        if self._call_plan is not None:
            resolved.update(self._call_plan.resolve_arguments(values, provided=provided))
        return resolved

    @override
    def _invoke_values(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> Any:
        r"""Instantiate the `@dataclass` from parsed values and execute its handler or `__call__`."""
        instance = self._dc_binding.hydrate(values, provided=provided, skip_fields=self._skip_init_fields)
        if self._handler is not None:
            return self._handler(instance)
        if self._call_plan is not None:
            return self._call_plan.invoke_callable(instance.__call__, values, provided=provided)
        return instance()

    @override
    def __call__(self, **values: Any) -> Any:
        r"""Instantiate the `@dataclass` from keyword values and execute its handler or `__call__`."""
        return self._invoke_values(values)


class FunctionCommand(Command):
    r"""Executable `Command` adapter backed by a standalone synchronous or `async` callable."""

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
    ) -> None:
        r"""Initialize a `FunctionCommand` from a target callable."""
        if not callable(fn) or isinstance(fn, (type, BaseCommand)):
            raise TypeError(f"Expected a standalone callable function or method, got {fn!r}")

        unwrapped = inspect.unwrap(fn)
        raw_name = str(getattr(unwrapped, "__name__", "") or getattr(fn, "__name__", "") or "command")
        if raw_name == "<lambda>":
            raw_name = "lambda"

        owner: Any = (
            fn.__self__
            if inspect.ismethod(fn) and isinstance(fn.__self__, type)
            else (type(fn.__self__) if inspect.ismethod(fn) else unwrapped)
        )
        compiled = DocstringParser.compile_callable(fn, owner=owner)
        doc_desc, doc_help = DocstringParser.parse_description(fn)
        self._fn = fn
        self._specs = compiled.specs
        self._scan_plan = ScanPlan.compile(self._specs)
        self._call_plan = CallPlan.from_compiled(compiled)

        default_aliases: tuple[str, ...] = (
            (raw_name.replace("_", "-"),) if not name and not aliases and "_" in raw_name else ()
        )
        self.name = str(name or raw_name)
        self.aliases = list(aliases or default_aliases)
        self.description = str(description or doc_desc)
        self.help_text = str(
            help_text or doc_help or (self.description.strip().split("\n", 1)[0] if self.description else "")
        )
        super().__init__()

    @override
    def get_scan_plan(self) -> ScanPlan:
        r"""Return the compiled `ScanPlan` for the wrapped callable."""
        return self._scan_plan

    @override
    def get_parameter_specs(self) -> tuple[ParameterSpec, ...]:
        r"""Return the introspected `ParameterSpec` items from the wrapped callable."""
        return self._specs

    @override
    def validate_scanned_values(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> list[str]:
        r"""Return missing conditional required flags across parameter `@dataclass` bindings."""
        return self._call_plan.missing_required_flags(values, provided)

    @override
    def _inactive_cli_names(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> frozenset[str]:
        return self._call_plan.inactive_cli_names(values, provided)

    @override
    def resolve_arguments(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> dict[str, Any]:
        r"""Return resolved parameter and nested `@dataclass` bindings from `values`."""
        return self._call_plan.resolve_arguments(values, provided=provided)

    @override
    def _invoke_values(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> Any:
        r"""Dispatch parsed CLI values to the wrapped callable via the pre-compiled `CallPlan`."""
        return self._call_plan.invoke_callable(self._fn, values, provided=provided)

    @override
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        r"""Forward direct Python calls to the wrapped callable."""
        return self._fn(*args, **kwargs)


class BoundMethodCommand(Command):
    r"""Executable `Command` adapter fusing a class constructor (`@dataclass` or `__init__`) with an instance method."""

    def __init__(
        self,
        owner_cls: type[Any],
        method_name: str,
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
    ) -> None:
        r"""Initialize a `BoundMethodCommand` for `owner_cls.<method_name>`."""
        raw_method = getattr(owner_cls, method_name)
        self._owner_cls = owner_cls
        self._method_name = method_name

        method_compiled, init_compiled = DocstringParser.compile_bound_method(owner_cls, raw_method)
        self._specs = method_compiled.specs
        self._scan_plan = ScanPlan.compile(self._specs)
        self._dc_binding: DataclassBinding | None = (
            DataclassBinding.from_tree(method_compiled.self_dc_tree)
            if method_compiled.self_dc_tree is not None
            else None
        )
        self._skip_init_fields = method_compiled.skip_init_fields
        self._init_plan: CallPlan | None = CallPlan.from_compiled(init_compiled) if init_compiled is not None else None
        self._method_plan = CallPlan.from_compiled(dataclasses.replace(method_compiled, self_dc_tree=None))

        m_desc, m_help = DocstringParser.parse_description(raw_method)
        c_desc, c_help = DocstringParser.parse_description(owner_cls)
        default_aliases: tuple[str, ...] = (
            (method_name.replace("_", "-"),) if not name and not aliases and "_" in method_name else ()
        )
        self.name = str(name or method_name)
        self.aliases = list(aliases or default_aliases)
        self.description = str(description or m_desc or c_desc)
        self.help_text = str(
            help_text or m_help or c_help or (self.description.strip().split("\n", 1)[0] if self.description else "")
        )
        super().__init__()

    @override
    def get_scan_plan(self) -> ScanPlan:
        r"""Return the compiled `ScanPlan` fusing constructor and method parameters."""
        return self._scan_plan

    @override
    def get_parameter_specs(self) -> tuple[ParameterSpec, ...]:
        r"""Return fused constructor and method `ParameterSpec` items."""
        return self._specs

    @override
    def validate_scanned_values(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> list[str]:
        r"""Return missing conditional required flags across constructor and method bindings."""
        missing: list[str] = []
        if self._dc_binding is not None:
            missing.extend(
                self._dc_binding.missing_required_flags(provided, values, skip_fields=self._skip_init_fields)
            )
        elif self._init_plan is not None:
            missing.extend(self._init_plan.missing_required_flags(values, provided))
        missing.extend(self._method_plan.missing_required_flags(values, provided))
        return missing

    @override
    def _inactive_cli_names(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> frozenset[str]:
        inactive: set[str] = set()
        if self._dc_binding is not None:
            inactive.update(self._dc_binding.inactive_cli_names(provided, values))
        elif self._init_plan is not None:
            inactive.update(self._init_plan.inactive_cli_names(values, provided))
        inactive.update(self._method_plan.inactive_cli_names(values, provided))
        return frozenset(inactive)

    @override
    def resolve_arguments(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> dict[str, Any]:
        r"""Return resolved constructor and method argument bindings."""
        resolved: dict[str, Any] = {}
        if self._dc_binding is not None:
            resolved.update(
                self._dc_binding.resolve_fields(values, provided=provided, skip_fields=self._skip_init_fields)
            )
        elif self._init_plan is not None:
            resolved.update(self._init_plan.resolve_arguments(values, provided=provided))
        resolved.update(self._method_plan.resolve_arguments(values, provided=provided))
        return resolved

    @override
    def _invoke_values(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> Any:
        r"""Instantiate `self._owner_cls` and invoke `self._method_name` with bound arguments."""
        if self._dc_binding is not None:
            owner_inst = self._dc_binding.hydrate(values, provided=provided, skip_fields=self._skip_init_fields)
        elif self._init_plan is not None:
            owner_inst = self._init_plan.invoke_callable(self._owner_cls, values, provided=provided)
        else:
            owner_inst = self._owner_cls()
        return self._method_plan.invoke_callable(getattr(owner_inst, self._method_name), values, provided=provided)

    @override
    def __call__(self, **values: Any) -> Any:
        r"""Instantiate `self._owner_cls` and execute `self._method_name`."""
        return self._invoke_values(values)
