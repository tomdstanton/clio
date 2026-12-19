r"""Command base classes (`BaseCommand`, `CommandGroup`, `Command`) and adapters for dataclasses, functions, and methods."""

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
    r"""Shared base class for all commands and subcommand groups.

    Provides command naming, aliases, lazy subcommand routing, help/Markdown/JSON Schema
    generation, and terminal-safety guards. Inherit from [`Command`][clio.command.Command]
    for runnable commands or [`CommandGroup`][clio.command.CommandGroup] for pure subcommand
    containers.

    Attributes:
        name (str): Name typed on the command line to invoke this command.
        aliases (Sequence[str]): Alternative short names or abbreviations for this command.
        description (str): Full description shown at the top of the command's `--help` output.
        help_text (str): Short one-line summary shown in the parent command's table.
        examples (str | Sequence[str] | None): Usage examples shown in `--help` and Markdown docs.
            Strings are treated as Markdown; sequences of shell commands are fenced in ```` ```bash ````.
            Set to `""` or `()` to suppress docstring examples.
        sections (Mapping[str, str] | None): Optional per-section documentation overrides keyed by
            `notes`, `tips`, `important`, `warnings`, `examples`, `see_also`, or `references`.
        subcommands (Sequence[CommandTarget]): Child subcommands declared directly on the class.
        cli (Any): Parent [`Cli`][clio.cli.Cli] application once attached, or `None`.
    """

    _spec: ClassVar[CommandSpec | None] = None
    _CLI_CLS: ClassVar[type[Any] | None] = None

    name: str = ""
    aliases: Sequence[str] = ()
    description: str = ""
    help_text: str = ""
    examples: str | Sequence[str] | None = None
    sections: Mapping[str, str] | None = None
    subcommands: Sequence[CommandTarget] = ()
    cli: Any
    _base_sections: Mapping[str, str]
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
        r"""Check whether a class is a static namespace of `@staticmethod` / `@classmethod` helpers.

        Static namespace classes can be passed directly to `Cli(commands=[...])` or
        `add_subcommand(...)` and are wrapped automatically as a [`CommandGroup`][clio.command.CommandGroup].

        Args:
            target (Any): Candidate object or class to test.

        Returns:
            bool: `True` when `target` is a non-command, non-dataclass class exposing public
                static or class methods.
        """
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
        r"""Convert any supported command target into a ready-to-use `BaseCommand` instance.

        Accepts an existing `BaseCommand` instance or subclass, a callable `@dataclass`, a
        static namespace class, or a plain synchronous/`async` function.

        Args:
            cmd (CommandTarget): Command target to instantiate or wrap.

        Returns:
            BaseCommand: Normalized command or command group instance.

        Raises:
            TypeError: If `cmd` is not a supported command class, dataclass, namespace, or callable.
        """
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
        r"""Return the compiled [`CommandSpec`][clio.plan.CommandSpec] for this class, building it on first access.

        Returns:
            CommandSpec: Cached metadata, argument scanner, and call dispatch plan.
        """
        spec = cls.__dict__.get("_spec")
        if spec is None:
            spec = CommandSpec.compile(cls)
            cls._spec = spec
        return spec

    @abstractmethod
    def _is_executable(self) -> bool:
        r"""Return whether this command class defines an executable action handler."""

    def __init__(self) -> None:
        r"""Initialize command metadata and index any declared subcommands without compiling them."""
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
        if getattr(self, "_base_sections", None) is None:
            object.__setattr__(self, "_base_sections", spec.sections)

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
        r"""Optional hook subclasses can override to add child commands via [`add_subcommand`][clio.command.BaseCommand.add_subcommand]."""

    def add_subcommand(self, *commands: CommandTarget) -> Self:
        r"""Register one or more child subcommands on this command without inspecting them upfront.

        Args:
            *commands (CommandTarget): Functions, dataclasses, namespace classes, or `BaseCommand`s to attach.

        Returns:
            Self: This command instance so calls can be chained.
        """
        for cmd in commands:
            entry = _LazyCommandEntry(cmd)
            self._sub_entries.append(entry)
            self._sub_route_map[entry.name] = entry
            for alias in entry.aliases:
                self._sub_route_map[alias] = entry
        return self

    def has_subcommands(self) -> bool:
        r"""Check whether any child subcommands are registered on this command.

        Returns:
            bool: `True` if at least one child subcommand is attached.
        """
        return bool(self._sub_entries)

    def get_subcommands(self) -> tuple[BaseCommand, ...]:
        r"""Resolve and return all registered child subcommands in registration order.

        Returns:
            tuple[BaseCommand, ...]: Materialized child command instances.
        """
        return tuple(entry.resolve(self.cli) for entry in self._sub_entries)

    def _match_subcommand(self, token: str) -> BaseCommand | None:
        r"""Resolve and return the matching child subcommand for `token`, or `None`."""
        entry = self._sub_route_map.get(token)
        if entry is None:
            return None
        return entry.resolve(self.cli)

    def _subcommand_names(self) -> tuple[str, ...]:
        r"""Return canonical child subcommand names without instantiating them."""
        return tuple(entry.name for entry in self._sub_entries)

    def _subcommand_help_rows(self) -> tuple[tuple[str, Sequence[str], str], ...]:
        r"""Return `(name, aliases, summary)` rows for `--help` without evaluating child type hints."""
        return tuple((entry.name, entry.aliases, entry.summary()) for entry in self._sub_entries)

    def get_scan_plan(self) -> ScanPlan:
        r"""Return the compiled argument scanner for this command.

        Returns:
            ScanPlan: Pre-built flag and positional argument scanner.
        """
        return type(self).get_spec().scan_plan

    def get_parameter_specs(self) -> tuple[ParameterSpec, ...]:
        r"""Return all CLI parameter definitions for this command.

        Returns:
            tuple[ParameterSpec, ...]: Ordered tuple of parameter specifications.
        """
        return type(self).get_spec().docstring_spec.specs

    def format_usage(
        self,
        *,
        prog_prefix: str = "",
        formatter: HelpFormatter | None = None,
    ) -> str:
        r"""Format the single-line `usage: ...` summary for this command.

        Args:
            prog_prefix (str): Parent program or group path placed before this command's name.
            formatter (HelpFormatter | None): Custom help formatter (defaults to the parent CLI's formatter).

        Returns:
            str: Styled usage line ending with a newline.
        """
        fmt = formatter or (self.cli.config.formatter if self.cli is not None else HelpFormatter.DEFAULT)
        full_prog = f"{prog_prefix} {self.name}".strip() if self.name else prog_prefix.strip()
        scan_plan = self.get_scan_plan()
        return fmt.format_usage(
            full_prog,
            positionals=scan_plan.positionals,
            has_options=True,
            has_subcommands=self.has_subcommands(),
        )

    def resolved_sections(self) -> Mapping[str, str]:
        r"""Return merged documentation sections (`notes`, `tips`, `important`, `warnings`, `examples`, `see_also`, `references`).

        Combines sections extracted from docstrings with any class-level or instance-level
        `sections` and `examples` overrides.

        Returns:
            Mapping[str, str]: Read-only mapping of canonical section keys to Markdown bodies.
        """
        base = getattr(self, "_base_sections", None)
        if base is None:
            base = type(self).get_spec().sections
        inst_dict = getattr(self, "__dict__", None)
        if inst_dict is not None:
            raw_sections = inst_dict.get("sections", CommandSpec.get_cmd_meta(type(self), "sections", None))
            raw_examples = inst_dict.get("examples", CommandSpec.get_cmd_meta(type(self), "examples", None))
        else:
            raw_sections = CommandSpec.get_cmd_meta(type(self), "sections", None)
            raw_examples = CommandSpec.get_cmd_meta(type(self), "examples", None)
        return DocstringParser.merge_sections(base, overrides=raw_sections, examples=raw_examples)

    def format_help(
        self,
        *,
        prog_prefix: str = "",
        formatter: HelpFormatter | None = None,
    ) -> str:
        r"""Render the full terminal `--help` screen for this command.

        Args:
            prog_prefix (str): Parent program or group path placed before this command's name.
            formatter (HelpFormatter | None): Custom help formatter (defaults to the parent CLI's formatter).

        Returns:
            str: Complete formatted help output ending with a newline.
        """
        fmt = formatter or (self.cli.config.formatter if self.cli is not None else HelpFormatter.DEFAULT)
        enable_agent = self.cli.config.enable_agent_flags if self.cli is not None else False
        is_agent = self.cli.agent_mode if self.cli is not None else None
        full_prog = f"{prog_prefix} {self.name}".strip() if self.name else prog_prefix.strip()
        return fmt.format_help(
            full_prog,
            description=self.description,
            examples=self.resolved_sections().get("examples"),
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
        r"""Render GitHub-Flavored Markdown documentation for this command and any nested subcommands.

        Args:
            heading_level (int): Starting Markdown heading level (`2` for `##`, `3` for `###`, etc.).
            prog_prefix (str): Parent program or group path placed before this command's name.
            include_global_options (bool): Include built-in global flags (`-h`, `-V`) in the options table.

        Returns:
            str: Rendered Markdown section for this command tree.
        """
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
            sections=self.resolved_sections(),
        )

    def validate_scanned_values(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> list[str]:
        r"""Check for missing required flags inside any active optional `@dataclass` parameter.

        Args:
            values (Mapping[str, Any]): Parsed parameter values keyed by Python parameter name.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            list[str]: Missing flag names (empty when all active required fields are present).
        """
        return type(self).get_spec().call_plan.missing_required_flags(values, provided)

    def _inactive_cli_names(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> frozenset[str]:
        r"""Return CLI parameter names owned by unactivated optional `@dataclass` subtrees."""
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
        r"""Validate all `Arg(block_tty=...)` terminal-safety guards on active parameters.

        Args:
            values (Mapping[str, Any]): Parsed parameter values keyed by Python parameter name.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.
            prog (str): Full command path included in any raised [`ParseError`][clio.parser.ParseError].
            usage (str): Plain usage line included in any raised [`ParseError`][clio.parser.ParseError].
            json_capture (bool): Skip `"stdout"` terminal guards when `--json` is capturing output.

        Raises:
            ParseError: If an active guarded parameter targets an interactive terminal stream.
        """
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
        r"""Refuse reading from or writing binary data to an interactive terminal at run time.

        Use this inside a command body when terminal safety depends on another flag (for
        example, only blocking stdout when `--format binary` is selected).

        Args:
            kind (PipeStreamName): Stream direction to guard (`"stdin"` or `"stdout"`).
            value (Any): Path, string, or sequence of paths to check for `"-"`, `"stdin"`, or `"stdout"`.
            label (str | None): Optional flag or argument name included in the default error message.
            message (str | None): Custom error message overriding the built-in guidance.

        Raises:
            ParseError: If `value` refers to `kind` while that stream is an interactive terminal.
        """
        ScanPlan.guard_tty(kind, value, label=label, message=message)

    def resolve_arguments(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> dict[str, Any]:
        r"""Assemble parsed CLI values into the final Python arguments without running the command.

        Used by `--dry-run` to preview exactly what values and `@dataclass` instances the
        command will receive.

        Args:
            values (Mapping[str, Any]): Parsed parameter values keyed by Python parameter name.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            dict[str, Any]: Resolved argument dictionary ready for display or inspection.
        """
        return type(self).get_spec().call_plan.resolve_arguments(values, provided=provided)

    def to_json_schema(self) -> dict[str, Any]:
        r"""Generate a JSON Schema object describing this command's parameters and subcommands.

        Returns:
            dict[str, Any]: JSON Schema dictionary with `properties`, `required`, and optional `subcommands`.
        """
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
        r"""Generate an Agent `SKILL.md` guide (with YAML frontmatter) for this command.

        Args:
            prog_prefix (str): Parent program or group path placed before this command's name.
            enable_agent_flags (bool): Include tips for `--json`, `--dry-run`, and `--schema`.

        Returns:
            str: Rendered `SKILL.md` document.
        """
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
    r"""Non-executable branch command that groups related subcommands under a shared name.

    Examples:
        ```python
        from clio.cli import Cli
        from clio.command import Command, CommandGroup


        class Status(Command):
            '''Show cluster health.'''

            def __call__(self) -> str:
                return "ok"


        class Cluster(CommandGroup):
            '''Manage cluster operations.'''

            subcommands = [Status]


        cli = Cli(prog="ops", commands=[Cluster])
        cli.run(["cluster", "status"])
        ```
    """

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
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
    ) -> CommandGroup:
        r"""Build a `CommandGroup` from a class containing public `@staticmethod` / `@classmethod` functions.

        Args:
            namespace_cls (type[Any]): Static namespace class whose public methods become subcommands.
            name (str): Override the group command name (defaults to `namespace_cls.__name__.lower()`).
            aliases (Sequence[str]): Alternative trigger names for the group.
            description (str): Override the full help description.
            help_text (str): Override the short one-line summary.
            examples (str | Sequence[str] | None): Optional usage examples override for `--help` and Markdown.
            sections (Mapping[str, str] | None): Optional per-section documentation overrides.

        Returns:
            CommandGroup: Group populated with all public static and class methods of `namespace_cls`.

        Examples:
            ```python
            from clio.command import CommandGroup


            class Math:
                '''Basic arithmetic tools.'''

                @staticmethod
                def add(a: int, b: int) -> int:
                    return a + b


            group = CommandGroup.from_namespace(Math)
            ```
        """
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
        group._base_sections = DocstringParser.merge_sections(
            DocstringParser.parse_sections(namespace_cls),
            overrides=CommandSpec.get_cmd_meta(namespace_cls, "sections", None),
            examples=CommandSpec.get_cmd_meta(namespace_cls, "examples", None),
        )
        if sections is not None:
            group.sections = sections
        if examples is not None:
            group.examples = examples
        for attr_name, raw_val in namespace_cls.__dict__.items():
            if attr_name.startswith("_"):
                continue
            if isinstance(raw_val, (staticmethod, classmethod)):
                bound_fn = getattr(namespace_cls, attr_name)
                if callable(bound_fn):
                    group.add_subcommand(bound_fn)
        return group


class Command(BaseCommand, ABC):
    r"""Base class for runnable synchronous or `async` CLI commands.

    Subclass `Command` and define `__call__` with normal Python type hints and docstrings.
    `clio` automatically turns those parameters into CLI positional arguments, flags, and
    help text.

    Examples:
        ```python
        from typing import Annotated
        from clio.arg import Arg
        from clio.command import Command


        class Deploy(Command):
            '''Deploy a service to an environment.'''

            def __call__(
                self,
                env: Annotated[str, Arg(help="Target environment name.")],
                workers: Annotated[int, Arg(short="-w", help="Number of parallel workers.")] = 4,
            ) -> str:
                return f"{env}:{workers}"


        assert Deploy.run(["prod", "-w", "8"]) == "prod:8"
        ```
    """

    @override
    def _is_executable(self) -> bool:
        r"""Indicate that this command defines an executable `__call__` handler."""
        return True

    @abstractmethod
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        r"""Run the command with parsed arguments.

        Args:
            *args (Any): Positional arguments defined by the subclass.
            **kwargs (Any): Keyword arguments defined by the subclass.

        Returns:
            Any: Optional command result (serialized in `--json` mode).
        """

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
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
        version: str | None = None,
        catch_exceptions: Iterable[type[Exception]] = (),
        formatter: HelpFormatter = HelpFormatter.DEFAULT,
        enable_agent_flags: bool = False,
        agent_mode: bool | None = None,
    ) -> Any:
        r"""Run this command class directly as a standalone single-command CLI.

        Args:
            args (Sequence[str] | None): Argument tokens to parse. Defaults to `sys.argv[1:]`.
            prog (str | None): Program name shown in usage output.
            description (str | None): Override top-level description text.
            epilog (str | None): Footer text shown at the bottom of `--help`.
            examples (str | Sequence[str] | None): Optional usage examples override for `--help` and Markdown.
            sections (Mapping[str, str] | None): Optional per-section documentation overrides.
            version (str | None): Version string printed by `-v` / `--version`.
            catch_exceptions (Iterable[type[Exception]]): Extra exception types to display cleanly.
            formatter (HelpFormatter): Custom help and error formatter.
            enable_agent_flags (bool): Enable `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill`.
            agent_mode (bool | None): Override `CLIO_AGENT` compact output detection.

        Returns:
            Any: Return value produced by the command handler.
        """
        cli_cls = cls._get_cli_cls()
        return cli_cls(
            prog=prog or str(CommandSpec.get_cmd_meta(cls, "name", "") or cls.__name__.lower()),
            description=description,
            epilog=epilog,
            examples=examples,
            sections=sections,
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
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
        version: str | None = None,
        catch_exceptions: Iterable[type[Exception]] = (),
        formatter: HelpFormatter = HelpFormatter.DEFAULT,
        enable_agent_flags: bool = False,
        agent_mode: bool | None = None,
    ) -> Any:
        r"""Asynchronously run this command class as a standalone CLI on the active event loop.

        Args:
            args (Sequence[str] | None): Argument tokens to parse. Defaults to `sys.argv[1:]`.
            prog (str | None): Program name shown in usage output.
            description (str | None): Override top-level description text.
            epilog (str | None): Footer text shown at the bottom of `--help`.
            examples (str | Sequence[str] | None): Optional usage examples override for `--help` and Markdown.
            sections (Mapping[str, str] | None): Optional per-section documentation overrides.
            version (str | None): Version string printed by `-v` / `--version`.
            catch_exceptions (Iterable[type[Exception]]): Extra exception types to display cleanly.
            formatter (HelpFormatter): Custom help and error formatter.
            enable_agent_flags (bool): Enable `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill`.
            agent_mode (bool | None): Override `CLIO_AGENT` compact output detection.

        Returns:
            Any: Return value produced by awaiting the command handler.
        """
        cli_cls = cls._get_cli_cls()
        return await cli_cls(
            prog=prog or str(CommandSpec.get_cmd_meta(cls, "name", "") or cls.__name__.lower()),
            description=description,
            epilog=epilog,
            examples=examples,
            sections=sections,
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
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
    ) -> DataclassCommand:
        r"""Wrap a `@dataclass` class as a runnable CLI command.

        If `dc_cls` defines `__call__` (with or without extra parameters), `handler` may be
        omitted; otherwise pass a `handler(instance)` function that receives the populated
        dataclass instance.

        Args:
            dc_cls (type[Any]): Target `@dataclass` class.
            handler (Callable[[Any], Any] | None): Optional function called with the constructed dataclass.
            name (str): Override the CLI command name.
            aliases (Sequence[str]): Alternative trigger names for the command.
            description (str): Override the full help description.
            help_text (str): Override the short one-line summary.
            examples (str | Sequence[str] | None): Optional usage examples override for `--help` and Markdown.
            sections (Mapping[str, str] | None): Optional per-section documentation overrides.

        Returns:
            DataclassCommand: Runnable command backed by `dc_cls`.

        Raises:
            TypeError: If `dc_cls` is not a dataclass, or neither `handler` nor `__call__` is provided.

        Examples:
            ```python
            from dataclasses import dataclass
            from clio.command import Command


            @dataclass
            class Serve:
                host: str = "127.0.0.1"
                port: int = 8000

                def __call__(self) -> str:
                    return f"{self.host}:{self.port}"


            cmd = Command.from_dataclass(Serve)
            ```
        """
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
            examples=examples,
            sections=sections,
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
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
    ) -> FunctionCommand:
        r"""Wrap a plain synchronous or `async` Python function as a CLI command.

        Args:
            fn (Callable[..., Any]): Target function or bound method.
            name (str): Override the CLI command name (defaults to `fn.__name__`).
            aliases (Sequence[str]): Alternative trigger names (underscore names get a kebab-case alias by default).
            description (str): Override the full help description.
            help_text (str): Override the short one-line summary.
            examples (str | Sequence[str] | None): Optional usage examples override for `--help` and Markdown.
            sections (Mapping[str, str] | None): Optional per-section documentation overrides.

        Returns:
            FunctionCommand: Runnable command backed by `fn`.

        Examples:
            ```python
            from clio.command import Command


            def greet(name: str) -> str:
                '''Greet a user by name.'''
                return f"Hi, {name}!"


            cmd = Command.from_function(greet)
            ```
        """
        return FunctionCommand(
            fn=fn,
            name=name,
            aliases=aliases,
            description=description,
            help_text=help_text,
            examples=examples,
            sections=sections,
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
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
    ) -> BoundMethodCommand:
        r"""Wrap an instance method by combining its parameters with `owner_cls`'s constructor.

        When the command runs, `clio` builds an instance of `owner_cls` from the constructor
        flags and then calls `instance.<method_name>(...)` with the method flags.

        Args:
            owner_cls (type[Any]): Class (regular or `@dataclass`) that defines the method.
            method_name (str): Name of the instance method on `owner_cls`.
            name (str): Override the CLI command name (defaults to `method_name`).
            aliases (Sequence[str]): Alternative trigger names.
            description (str): Override the full help description.
            help_text (str): Override the short one-line summary.
            examples (str | Sequence[str] | None): Optional usage examples override for `--help` and Markdown.
            sections (Mapping[str, str] | None): Optional per-section documentation overrides.

        Returns:
            BoundMethodCommand: Runnable command combining `owner_cls` and `method_name`.

        Examples:
            ```python
            from dataclasses import dataclass
            from clio.command import Command


            @dataclass
            class Greeter:
                prefix: str = "Hello"

                def say(self, who: str) -> str:
                    return f"{self.prefix}, {who}!"


            cmd = Command.from_method(Greeter, "say")
            ```
        """
        return BoundMethodCommand(
            owner_cls=owner_cls,
            method_name=method_name,
            name=name,
            aliases=aliases,
            description=description,
            help_text=help_text,
            examples=examples,
            sections=sections,
        )


class DataclassCommand(Command):
    r"""Adapter that turns a `@dataclass` (and optional `__call__` or handler) into a `Command`.

    Prefer constructing via [`Command.from_dataclass`][clio.command.Command.from_dataclass]
    or passing a callable `@dataclass` directly to [`Cli`][clio.cli.Cli].

    Examples:
        ```python
        from dataclasses import dataclass
        from clio.command import DataclassCommand


        @dataclass
        class Config:
            path: str
            verbose: bool = False


        cmd = DataclassCommand(Config, handler=lambda cfg: cfg.path)
        ```
    """

    def __init__(
        self,
        dc_cls: type[Any],
        handler: Callable[[Any], Any] | None = None,
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
    ) -> None:
        r"""Create a command adapter from a `@dataclass` class.

        Args:
            dc_cls (type[Any]): Target `@dataclass` class.
            handler (Callable[[Any], Any] | None): Function called with the built instance, or `None` to call `instance()`.
            name (str): Override the CLI command name.
            aliases (Sequence[str]): Alternative trigger names.
            description (str): Override the full help description.
            help_text (str): Override the short one-line summary.
            examples (str | Sequence[str] | None): Optional usage examples override for `--help` and Markdown.
            sections (Mapping[str, str] | None): Optional per-section documentation overrides.
        """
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
        self._base_sections = DocstringParser.merge_sections(
            DocstringParser.parse_sections(dc_cls),
            overrides=CommandSpec.get_cmd_meta(dc_cls, "sections", None),
            examples=CommandSpec.get_cmd_meta(dc_cls, "examples", None),
        )
        if sections is not None:
            self.sections = sections
        if examples is not None:
            self.examples = examples
        super().__init__()

    @override
    def get_scan_plan(self) -> ScanPlan:
        r"""Return the compiled argument scanner for the wrapped `@dataclass`.

        Returns:
            ScanPlan: Pre-built scanner for dataclass and `__call__` flags.
        """
        return self._scan_plan

    @override
    def get_parameter_specs(self) -> tuple[ParameterSpec, ...]:
        r"""Return all CLI parameter definitions for the wrapped `@dataclass`.

        Returns:
            tuple[ParameterSpec, ...]: Ordered parameter specifications.
        """
        return self._specs

    @override
    def validate_scanned_values(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> list[str]:
        r"""Check for missing required flags across active optional nested dataclasses.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            list[str]: Missing required flag labels, if any.
        """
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
        r"""Assemble the resolved `@dataclass` field and `__call__` arguments without running them.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            dict[str, Any]: Combined mapping of resolved dataclass and call arguments.
        """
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
        r"""Build the `@dataclass` from parsed values and run its handler or `__call__`."""
        instance = self._dc_binding.hydrate(values, provided=provided, skip_fields=self._skip_init_fields)
        if self._handler is not None:
            return self._handler(instance)
        if self._call_plan is not None:
            return self._call_plan.invoke_callable(instance.__call__, values, provided=provided)
        return instance()

    @override
    def __call__(self, **values: Any) -> Any:
        r"""Build the `@dataclass` directly from keyword arguments and execute it.

        Args:
            **values (Any): Field and `__call__` keyword arguments.

        Returns:
            Any: Return value from the handler or `instance()`.
        """
        return self._invoke_values(values)


class FunctionCommand(Command):
    r"""Adapter that wraps a standalone synchronous or `async` Python function as a `Command`.

    Prefer constructing via [`Command.from_function`][clio.command.Command.from_function]
    or passing the function directly to [`Cli`][clio.cli.Cli].

    Examples:
        ```python
        from clio.command import FunctionCommand


        def double(x: int) -> int:
            return x * 2


        cmd = FunctionCommand(double)
        assert cmd(5) == 10
        ```
    """

    def __init__(
        self,
        fn: Callable[..., Any],
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
    ) -> None:
        r"""Create a command adapter from a Python function or bound method.

        Args:
            fn (Callable[..., Any]): Target callable to wrap.
            name (str): Override the CLI command name.
            aliases (Sequence[str]): Alternative trigger names.
            description (str): Override the full help description.
            help_text (str): Override the short one-line summary.
            examples (str | Sequence[str] | None): Optional usage examples override for `--help` and Markdown.
            sections (Mapping[str, str] | None): Optional per-section documentation overrides.

        Raises:
            TypeError: If `fn` is a class, a `BaseCommand`, or not callable.
        """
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
        self._base_sections = DocstringParser.parse_sections(fn)
        if sections is not None:
            self.sections = sections
        if examples is not None:
            self.examples = examples
        super().__init__()

    @override
    def get_scan_plan(self) -> ScanPlan:
        r"""Return the compiled argument scanner for the wrapped function.

        Returns:
            ScanPlan: Pre-built flag and positional scanner.
        """
        return self._scan_plan

    @override
    def get_parameter_specs(self) -> tuple[ParameterSpec, ...]:
        r"""Return all CLI parameter definitions for the wrapped function.

        Returns:
            tuple[ParameterSpec, ...]: Ordered parameter specifications.
        """
        return self._specs

    @override
    def validate_scanned_values(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> list[str]:
        r"""Check for missing required flags inside any active optional `@dataclass` parameter.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            list[str]: Missing required flag labels, if any.
        """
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
        r"""Assemble parsed CLI values into the wrapped function's Python arguments.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            dict[str, Any]: Resolved argument mapping.
        """
        return self._call_plan.resolve_arguments(values, provided=provided)

    @override
    def _invoke_values(
        self,
        values: Mapping[str, Any],
        *,
        provided: frozenset[str] | None = None,
    ) -> Any:
        r"""Dispatch parsed CLI values to the wrapped function via the pre-compiled `CallPlan`."""
        return self._call_plan.invoke_callable(self._fn, values, provided=provided)

    @override
    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        r"""Call the wrapped Python function directly.

        Args:
            *args (Any): Positional arguments forwarded to the function.
            **kwargs (Any): Keyword arguments forwarded to the function.

        Returns:
            Any: Return value of the wrapped function.
        """
        return self._fn(*args, **kwargs)


class BoundMethodCommand(Command):
    r"""Adapter that combines a class constructor (`@dataclass` or `__init__`) with an instance method.

    Prefer constructing via [`Command.from_method`][clio.command.Command.from_method].

    Examples:
        ```python
        from dataclasses import dataclass
        from clio.command import BoundMethodCommand


        @dataclass
        class Multiplier:
            factor: int = 2

            def apply(self, value: int) -> int:
                return value * self.factor


        cmd = BoundMethodCommand(Multiplier, "apply")
        ```
    """

    def __init__(
        self,
        owner_cls: type[Any],
        method_name: str,
        *,
        name: str = "",
        aliases: Sequence[str] = (),
        description: str = "",
        help_text: str = "",
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
    ) -> None:
        r"""Create a command adapter for `owner_cls.<method_name>`.

        Args:
            owner_cls (type[Any]): Class that defines the instance method.
            method_name (str): Name of the instance method to expose.
            name (str): Override the CLI command name.
            aliases (Sequence[str]): Alternative trigger names.
            description (str): Override the full help description.
            help_text (str): Override the short one-line summary.
            examples (str | Sequence[str] | None): Optional usage examples override for `--help` and Markdown.
            sections (Mapping[str, str] | None): Optional per-section documentation overrides.
        """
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
        self._base_sections = DocstringParser.merge_sections(
            DocstringParser.parse_sections(owner_cls),
            overrides=DocstringParser.parse_sections(raw_method),
        )
        if sections is not None:
            self.sections = sections
        if examples is not None:
            self.examples = examples
        super().__init__()

    @override
    def get_scan_plan(self) -> ScanPlan:
        r"""Return the compiled argument scanner covering both constructor and method flags.

        Returns:
            ScanPlan: Combined scanner for `owner_cls` and `method_name`.
        """
        return self._scan_plan

    @override
    def get_parameter_specs(self) -> tuple[ParameterSpec, ...]:
        r"""Return all combined constructor and method CLI parameter specifications.

        Returns:
            tuple[ParameterSpec, ...]: Ordered parameter specifications.
        """
        return self._specs

    @override
    def validate_scanned_values(
        self,
        values: Mapping[str, Any],
        provided: frozenset[str] | None = None,
    ) -> list[str]:
        r"""Check for missing required flags across active constructor and method dataclasses.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            list[str]: Missing required flag labels, if any.
        """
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
        r"""Assemble the resolved constructor and method arguments without running them.

        Args:
            values (Mapping[str, Any]): Parsed CLI parameter values.
            provided (frozenset[str] | None): Parameter names explicitly supplied via CLI or environment.

        Returns:
            dict[str, Any]: Combined mapping of constructor and method argument values.
        """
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
        r"""Instantiate the owning class and call the target method using keyword arguments.

        Args:
            **values (Any): Combined constructor and method keyword arguments.

        Returns:
            Any: Return value of the invoked method.
        """
        return self._invoke_values(values)
