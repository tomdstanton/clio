r"""Root CLI application router (`Cli`), immutable settings (`CliConfig`), and installed package metadata (`PackageMeta`)."""

import asyncio
import importlib.metadata
import inspect
import io
import numbers
import os
import sys
import types
from collections.abc import Callable, Generator, Iterable, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from typing import IO, Any, ClassVar, Never, Self

from clio.agent import AgentErrorSpec, AgentMessage, AgentResult, StreamIO, _OutputCaptureContext
from clio.color import BoxStyle, Colors
from clio.command import BaseCommand, Command, CommandTarget, _LazyCommandEntry
from clio.docstr import DocstringParser
from clio.help import HelpFormatter
from clio.markdown import MarkdownWriter
from clio.parser import CliError, EagerAction, ParseError, ScanPlan, ScanResult
from clio.spinner import Spinner, SpinnerConfig


@dataclass(frozen=True, slots=True)
class PackageMeta:
    r"""Installed Python package details loaded from package metadata.

    Reads fields such as version, summary, author, license, and project links from an
    installed package's `pyproject.toml` metadata so a [`Cli`][clio.cli.Cli] can populate
    its name, description, and `--version` output automatically.

    Attributes:
        name (str): Installed package name.
        version (str): Installed version string.
        summary (str): Short one-line package description.
        author (str): Author name or contact email.
        license (str): License name or SPDX identifier.
        homepage (str): Project homepage URL, if provided.
        repository (str): Source code repository URL, if provided.
        documentation (str): Documentation site URL, if provided.
        urls (Mapping[str, str]): Read-only map of all declared project URLs.

    Examples:
        ```python
        from clio.cli import PackageMeta

        meta = PackageMeta.resolve("pyclio")
        if meta is not None:
            print(meta.format_display())
        ```
    """

    _CACHE: ClassVar[dict[str, PackageMeta | None]] = {}

    name: str = ""
    version: str = ""
    summary: str = ""
    author: str = ""
    license: str = ""
    homepage: str = ""
    repository: str = ""
    documentation: str = ""
    urls: Mapping[str, str] = field(default_factory=dict)

    @classmethod
    def resolve(cls, package: str) -> PackageMeta | None:
        r"""Look up and cache metadata for an installed Python package or import name.

        Args:
            package (str): Distribution name (such as `"pyclio"`) or top-level import name (such as `"clio"`).

        Returns:
            PackageMeta | None: Resolved package details, or `None` if the package is not installed.
        """
        if not package:
            return None
        if package in cls._CACHE:
            return cls._CACHE[package]

        try:
            meta = importlib.metadata.metadata(package)
        except importlib.metadata.PackageNotFoundError:
            dists = importlib.metadata.packages_distributions().get(package)
            if not dists:
                cls._CACHE[package] = None
                return None
            try:
                meta = importlib.metadata.metadata(dists[0])
            except importlib.metadata.PackageNotFoundError:  # pragma: no cover
                cls._CACHE[package] = None
                return None

        urls: dict[str, str] = {}
        for raw_url in meta.get_all("Project-URL") or ():
            if "," in raw_url:
                label, url = raw_url.split(",", 1)
                urls[label.strip()] = url.strip()

        lower_urls = {k.lower(): v for k, v in urls.items()}
        result = cls(
            name=meta.get("Name") or package,
            version=meta.get("Version") or "",
            summary=meta.get("Summary") or "",
            author=meta.get("Author") or meta.get("Author-email") or "",
            license=meta.get("License-Expression") or meta.get("License") or "",
            homepage=lower_urls.get("homepage") or meta.get("Home-page") or "",
            repository=lower_urls.get("repository") or lower_urls.get("source") or "",
            documentation=lower_urls.get("documentation") or lower_urls.get("docs") or "",
            urls=types.MappingProxyType(urls),
        )
        cls._CACHE[package] = result
        return result

    def to_dict(self) -> dict[str, Any]:
        r"""Convert package metadata into a plain dictionary omitting empty optional fields.

        Returns:
            dict[str, Any]: JSON-ready dictionary containing `name`, `version`, `summary`, and any populated links.
        """
        payload: dict[str, Any] = {"name": self.name, "version": self.version, "summary": self.summary}
        for attr in ("author", "license", "homepage", "repository", "documentation"):
            if val := getattr(self, attr):
                payload[attr] = val
        return payload

    def format_display(self, *, agent_mode: bool | None = None) -> str:
        r"""Format package details as a bordered terminal card or plain key-value lines.

        Args:
            agent_mode (bool | None): Force plain compact text (`True`) or bordered panel output (`False`).
                When `None`, follows `CLIO_AGENT` environment detection.

        Returns:
            str: Formatted metadata display string.
        """
        title = f"{self.name} v{self.version}" if self.version else self.name
        fields = (
            ("Summary", self.summary),
            ("Author", self.author),
            ("License", self.license),
            ("Homepage", self.homepage),
            ("Repository", self.repository),
            ("Docs", self.documentation),
        )
        rows = [(k, v) for k, v in fields if v]
        eff_agent = AgentResult.detect_agent_mode() if agent_mode is None else agent_mode
        if not eff_agent and HelpFormatter.DEFAULT.should_box(agent_mode=False):
            if rows:
                label_w = max(len(label) for label, _ in rows)
                content: str | list[str] = [
                    f"{Colors.cyan(f'{k}:', bold=True)}{' ' * (label_w - len(k) + 1)}{v}" for k, v in rows
                ]
            else:
                content = title
            return Colors.box(
                content,
                title=title if rows else "",
                box_style=BoxStyle.ROUNDED,
                border_style=HelpFormatter.PANEL_BORDER_STYLE,
                title_style=HelpFormatter.PANEL_TITLE_STYLE,
            )
        if not rows:
            return title
        plain_lines = "\n".join(f"{label}: {val}" for label, val in rows)
        return f"{title}\n{plain_lines}"

    @classmethod
    def emit(cls, package: str, *, version: str = "0.1.0", summary: str = "") -> dict[str, Any]:
        r"""Display package metadata in interactive runs and return it as a dictionary.

        Suppresses direct printing when `--json` capture is active so callers can return the
        dictionary cleanly inside the structured JSON result.

        Args:
            package (str): Installed package or import name to inspect.
            version (str): Fallback version string if the package is not installed.
            summary (str): Fallback summary text if the package is not installed.

        Returns:
            dict[str, Any]: JSON-ready package metadata dictionary.
        """
        resolved = cls.resolve(package)
        if resolved is None:
            meta = cls(name=package, version=version, summary=summary)
        elif (not resolved.version and version) or (not resolved.summary and summary):
            meta = replace(
                resolved,
                name=resolved.name or package,
                version=resolved.version or version,
                summary=resolved.summary or summary,
            )
        else:
            meta = resolved
        if not AgentResult.is_capturing():
            StreamIO.write(meta.format_display())
        return meta.to_dict()


@dataclass(frozen=True, slots=True)
class CliConfig:
    r"""Read-only configuration settings for a [`Cli`][clio.cli.Cli] application.

    Attributes:
        prog (str | None): Program name shown in usage and help lines.
        description (str | None): Introductory description shown at the top of `--help`.
        epilog (str | None): Closing notes or examples shown at the bottom of `--help`.
        version (str | None): Version string printed by `-v` / `--version`.
        catch_exceptions (tuple[type[Exception], ...]): Exception types shown as clean error messages instead of tracebacks.
        formatter (HelpFormatter): Layout and color formatter used for help screens and error boxes.
        package_meta (PackageMeta | None): Auto-loaded package metadata, when available.
        enable_agent_flags (bool): Whether built-in automation flags (`--json`, `--dry-run`, `--schema`,
            `--help-md`, `--skill`) are enabled.
        sections (Mapping[str, str]): Merged top-level documentation sections (`notes`, `tips`,
            `important`, `warnings`, `examples`, `see_also`, `references`).

    Examples:
        ```python
        from clio.cli import CliConfig
        from clio.help import HelpFormatter

        cfg = CliConfig(prog="mytool", version="1.2.0", formatter=HelpFormatter(boxed=False))
        ```
    """

    prog: str | None = None
    description: str | None = None
    epilog: str | None = None
    version: str | None = None
    catch_exceptions: tuple[type[Exception], ...] = (CliError,)
    formatter: HelpFormatter = HelpFormatter.DEFAULT
    package_meta: PackageMeta | None = None
    enable_agent_flags: bool = False
    sections: Mapping[str, str] = field(default_factory=dict)

    @property
    def examples(self) -> str:
        r"""Resolved top-level `examples` section Markdown body, or `""` when none is defined."""
        return self.sections.get("examples", "")


@dataclass(frozen=True, slots=True)
class _PreparedExecution:
    r"""Internal resolved leaf command and scan state ready for sync or async execution."""

    command: Command
    cmd_label: str
    scan: ScanResult
    is_json: bool
    prog_path: str
    prog_prefix: str
    leaf_usage: str
    is_single_root: bool


class Cli:
    r"""Main entry point for building and running a command-line application.

    Supports both single-command tools (`Cli(command=my_fn)`) and multi-command tools
    (`Cli(commands=[cmd_a, cmd_b])`). Subcommands are loaded only when matched, so large
    CLIs stay fast at startup. Also works as a `with Cli(...) as cli:` context manager to
    close files opened via [`open_file`][clio.cli.Cli.open_file] and handle interrupts cleanly.

    Examples:
        Single-command CLI from a plain function:

        ```python
        from clio.cli import Cli


        def greet(name: str, excited: bool = False) -> str:
            return f"Hello, {name}{'!' if excited else '.'}"


        cli = Cli(prog="greet", command=greet)
        cli.run(["Ada", "--excited"])
        ```

        Multi-command CLI with automation flags enabled:

        ```python
        from clio.cli import Cli


        def build(release: bool = False) -> str:
            return "release" if release else "debug"


        def test(pattern: str = "*") -> str:
            return pattern


        cli = Cli(prog="dev", commands=[build, test], enable_agent_flags=True)
        cli.run(["build", "--release"])
        ```
    """

    @staticmethod
    def has_unquoted_json_flag(tokens: Sequence[str], *, enabled: bool) -> bool:
        r"""Check whether `--json` appears before any `--` end-of-options marker.

        Args:
            tokens (Sequence[str]): Raw command-line argument tokens.
            enabled (bool): Whether built-in agent flags are enabled for this CLI.

        Returns:
            bool: `True` if `--json` should activate structured JSON output.
        """
        if not enabled:
            return False
        for tok in tokens:
            if tok == "--":
                break
            if tok == "--json":
                return True
        return False

    @staticmethod
    def _builtin_pool(*, has_version: bool, enable_agent_flags: bool) -> tuple[str, ...]:
        r"""Return built-in global/agent flags valid at a non-leaf routing level."""
        flags: list[str] = ["-h", "--help", "-V", "--verbose"]
        if has_version:
            flags.extend(("-v", "--version"))
        if enable_agent_flags:
            flags.extend(("--json", "--dry-run", "--schema", "--help-md", "--skill"))
        return tuple(flags)

    def _infer_package(self, prog: str | None) -> str | None:
        r"""Infer installed package name from explicit `prog`, subclass module, or caller frame."""
        if prog is not None:
            return prog
        if type(self) is not Cli:
            mod_root = type(self).__module__.split(".", 1)[0]
            if mod_root not in ("__main__", "builtins", "clio"):
                return mod_root
        if (frame := inspect.currentframe()) is not None:
            caller = frame.f_back.f_back if frame.f_back is not None else None
            while caller is not None:
                caller_pkg = caller.f_globals.get("__package__")
                if isinstance(caller_pkg, str) and caller_pkg:
                    pkg_root = caller_pkg.split(".", 1)[0]
                    if pkg_root == "clio":
                        caller = caller.f_back
                        continue
                    if pkg_root not in ("__main__", "builtins"):
                        return pkg_root
                break
        return None

    def __init__(
        self,
        prog: str | None = None,
        description: str | None = None,
        epilog: str | None = None,
        version: str | None = None,
        catch_exceptions: Iterable[type[Exception]] = (),
        formatter: HelpFormatter = HelpFormatter.DEFAULT,
        commands: Iterable[CommandTarget] = (),
        package: str | None = None,
        *,
        command: CommandTarget | None = None,
        examples: str | Sequence[str] | None = None,
        sections: Mapping[str, str] | None = None,
        enable_agent_flags: bool = False,
        agent_mode: bool | None = None,
    ) -> None:
        r"""Create a CLI application with optional package metadata auto-detection.

        Args:
            prog (str | None): Program name shown in usage lines. Defaults to package metadata,
                single-command name, or `sys.argv[0]`.
            description (str | None): Top-level summary shown in `--help`.
            epilog (str | None): Footer text shown at the end of `--help`.
            version (str | None): Version string printed by `-v` / `--version`.
            catch_exceptions (Iterable[type[Exception]]): Extra exception classes to report cleanly
                instead of printing a traceback. [`CliError`][clio.parser.CliError] is always caught.
            formatter (HelpFormatter): Custom help and error box formatter.
            commands (Iterable[CommandTarget]): Top-level subcommands (functions, dataclasses,
                [`Command`][clio.command.Command] subclasses, or [`CommandGroup`][clio.command.CommandGroup]s).
            package (str | None): Installed package name to auto-populate `prog`, `description`, and `version`.
            command (CommandTarget | None): Single root command for tools without subcommands.
            examples (str | Sequence[str] | None): Usage examples shown in `--help` and Markdown docs.
                Strings are rendered as Markdown; sequences of shell commands are fenced in ```` ```bash ````.
                Pass `""` or `()` to suppress inherited docstring examples.
            sections (Mapping[str, str] | None): Optional top-level documentation sections keyed by
                `notes`, `tips`, `important`, `warnings`, `examples`, `see_also`, or `references`.
            enable_agent_flags (bool): Opt in to built-in `--json`, `--dry-run`, `--schema`,
                `--help-md`, and `--skill` flags.
            agent_mode (bool | None): Explicitly enable (`True`) or disable (`False`) compact output mode.
                When `None`, reads the `CLIO_AGENT` environment variable.

        Raises:
            ValueError: If both `command` and `commands` are passed at the same time.
        """
        self._open_handles: list[IO[Any]] = []
        cmd_list = list(commands)
        if command is not None and cmd_list:
            raise ValueError("Cannot specify both 'command' (single-command mode) and 'commands' (subcommand mode).")

        candidate_pkg = package if package is not None else self._infer_package(prog)
        pkg_meta = PackageMeta.resolve(candidate_pkg) if candidate_pkg else None

        cli_doc_sections: dict[str, str] = {}
        if type(self) is not Cli:
            if description is None:
                parsed_desc, _ = DocstringParser.parse_description(type(self))
                if parsed_desc:
                    description = parsed_desc
            cli_doc_sections = DocstringParser.parse_sections(type(self))

        if pkg_meta is not None:
            prog = prog or pkg_meta.name or None
            description = description or pkg_meta.summary or None
            version = version or pkg_meta.version or None

        self._root_entry: _LazyCommandEntry | None = _LazyCommandEntry(command) if command is not None else None
        self._entries: list[_LazyCommandEntry] = []
        self._route_map: dict[str, _LazyCommandEntry] = {}
        self._cli_doc_sections: Mapping[str, str] = cli_doc_sections
        self._sections_override: Mapping[str, str] | None = sections
        self._examples_override: str | Sequence[str] | None = examples
        merged_sections = DocstringParser.merge_sections(cli_doc_sections, overrides=sections, examples=examples)

        self.config = CliConfig(
            prog=prog,
            description=description,
            epilog=epilog,
            version=version,
            catch_exceptions=(CliError, *catch_exceptions),
            formatter=formatter,
            package_meta=pkg_meta,
            enable_agent_flags=enable_agent_flags,
            sections=merged_sections,
        )
        self.prog: str = (
            self.config.prog
            or (self._root_entry.name if self._root_entry is not None else "")
            or os.path.basename(sys.argv[0])
            or "cli"
        )
        self.verbose = False
        self._agent_mode_override = agent_mode
        self.catch_exceptions: tuple[type[Exception], ...] = self.config.catch_exceptions

        if cmd_list:
            self.add_commands(*cmd_list)

    @property
    def agent_mode(self) -> bool:
        r"""Whether compact, plain-text agent output mode (`CLIO_AGENT=1`) is active."""
        if self._agent_mode_override is not None:
            return self._agent_mode_override
        return AgentResult.detect_agent_mode()

    @property
    def root_command(self) -> BaseCommand | None:
        r"""The resolved single root command when configured via `Cli(command=...)`, or `None`."""
        return None if self._root_entry is None else self._root_entry.resolve(self)

    @property
    def commands(self) -> tuple[BaseCommand, ...]:
        r"""All registered top-level subcommands in registration order."""
        return tuple(entry.resolve(self) for entry in self._entries)

    @classmethod
    def from_package(cls, package: str, **kwargs: Any) -> Self:
        r"""Create a [`Cli`][clio.cli.Cli] pre-filled with name, summary, and version from an installed package.

        Args:
            package (str): Installed distribution or import name.
            **kwargs (Any): Additional keyword arguments forwarded to [`Cli.__init__`][clio.cli.Cli].

        Returns:
            Self: Configured CLI application instance.
        """
        return cls(package=package, **kwargs)

    def add_command(self, command: CommandTarget) -> Self:
        r"""Register a top-level subcommand without inspecting its parameters until it is invoked.

        Args:
            command (CommandTarget): Function, callable `@dataclass`, static namespace class,
                [`Command`][clio.command.Command], or [`CommandGroup`][clio.command.CommandGroup].

        Returns:
            Self: This `Cli` instance so calls can be chained.

        Raises:
            ValueError: If this `Cli` was created in single-command mode (`Cli(command=...)`).
        """
        if self._root_entry is not None:
            raise ValueError("Cannot add subcommands to a single-command Cli(command=...) instance.")
        entry = _LazyCommandEntry(command)
        self._entries.append(entry)
        self._route_map[entry.name] = entry
        for alias in entry.aliases:
            self._route_map[alias] = entry
        return self

    def add_commands(self, *commands: CommandTarget) -> Self:
        r"""Register multiple top-level subcommands in one call.

        Args:
            *commands (CommandTarget): Subcommands to register.

        Returns:
            Self: This `Cli` instance so calls can be chained.
        """
        for command in commands:
            self.add_command(command)
        return self

    def spinner(
        self,
        message: str,
        *,
        config: SpinnerConfig = SpinnerConfig.DEFAULT,
        stream: IO[Any] | None = None,
        show_elapsed: bool = True,
    ) -> Spinner:
        r"""Create a progress [`Spinner`][clio.spinner.Spinner] that inherits this CLI's `agent_mode` setting.

        Args:
            message (str): Status text displayed next to the spinner.
            config (SpinnerConfig): Animation frames, speed, and completion symbols.
            stream (IO[Any] | None): Output stream to write to (defaults to `sys.stderr`).
            show_elapsed (bool): Append elapsed seconds when the spinner finishes.

        Returns:
            Spinner: Ready-to-use context manager and decorator spinner.
        """
        return Spinner(
            message,
            config=config,
            stream=stream,
            agent_mode=self._agent_mode_override,
            show_elapsed=show_elapsed,
        )

    def format_usage(self) -> str:
        r"""Build the single-line `usage: ...` summary for this CLI.

        Returns:
            str: Styled usage line ending with a newline.
        """
        root_cmd = self.root_command
        positionals = root_cmd.get_scan_plan().positionals if root_cmd is not None else ()
        has_subs = root_cmd.has_subcommands() if root_cmd is not None else bool(self._entries)
        return self.config.formatter.format_usage(
            self.prog, positionals=positionals, has_options=True, has_subcommands=has_subs
        )

    def _effective_sections(self, root_cmd: BaseCommand | None = None) -> Mapping[str, str]:
        r"""Resolve effective top-level prose sections, inheriting any single root command's sections."""
        if root_cmd is None:
            return self.config.sections
        base = DocstringParser.merge_sections(root_cmd.resolved_sections(), overrides=self._cli_doc_sections)
        return DocstringParser.merge_sections(
            base,
            overrides=self._sections_override,
            examples=self._examples_override,
        )

    def format_help(self) -> str:
        r"""Render the full terminal help screen for this CLI.

        Returns:
            str: Formatted help output ending with a newline.
        """
        root_cmd = self.root_command
        if root_cmd is not None:
            desc = self.config.description if self.config.description is not None else root_cmd.description
            scan_plan: ScanPlan | None = root_cmd.get_scan_plan()
            sub_rows = root_cmd._subcommand_help_rows()
        else:
            desc = self.config.description
            scan_plan = None
            sub_rows = tuple((entry.name, entry.aliases, entry.summary()) for entry in self._entries)
        eff_sections = self._effective_sections(root_cmd)
        return self.config.formatter.format_help(
            self.prog,
            description=desc,
            epilog=self.config.epilog,
            examples=eff_sections.get("examples"),
            scan_plan=scan_plan,
            subcommands=sub_rows,
            subcommands_title="💬 Commands",
            has_version=self.config.version is not None,
            enable_agent_flags=self.config.enable_agent_flags,
            agent_mode=self.agent_mode,
        )

    def to_markdown(self, *, heading_level: int = 1, include_global_options: bool = False) -> str:
        r"""Generate GitHub-Flavored Markdown documentation for the CLI and all subcommands.

        Args:
            heading_level (int): Starting Markdown heading level (`1` for `#`, `2` for `##`, etc.).
            include_global_options (bool): Repeat global flags inside each subcommand's option table.

        Returns:
            str: Complete Markdown reference document.

        Examples:
            ```python
            md = cli.to_markdown(heading_level=2)
            ```
        """
        prog = self.prog
        root_cmd = self.root_command
        desc_text = self.config.description or (root_cmd.description if root_cmd is not None else None)
        eff_sections = self._effective_sections(root_cmd)
        title = f"`{prog}` `v{self.config.version}`" if self.config.version else f"`{prog}`"
        md = (
            MarkdownWriter()
            .heading(title, level=heading_level)
            .paragraph(desc_text)
            .admonition_sections(eff_sections)
            .code_block(self.format_usage())
        )

        if root_cmd is not None:
            scan_plan = root_cmd.get_scan_plan()
            extra_rows = MarkdownWriter.global_option_rows(
                shadowed=scan_plan.flag_map,
                version=self.config.version,
                enable_agent_flags=self.config.enable_agent_flags,
            )
            md.parameter_sections(scan_plan.positionals, scan_plan.options, extra_option_rows=extra_rows)
            md.trailing_sections(eff_sections)
        else:
            global_rows = MarkdownWriter.global_option_rows(
                version=self.config.version, enable_agent_flags=self.config.enable_agent_flags
            )
            md.option_table((), extra_rows=global_rows, title="Global Options")
            resolved_cmds = self.commands
            md.command_table(
                [(c.name, c.aliases, c.help_text or c.description) for c in resolved_cmds], anchor_prefix=prog
            )
            md.trailing_sections(eff_sections)
            for cmd in resolved_cmds:
                md.raw(
                    cmd.to_markdown(
                        heading_level=heading_level + 1,
                        prog_prefix=prog,
                        include_global_options=include_global_options,
                    )
                )

        if self.config.epilog:
            md.rule().paragraph(self.config.epilog)

        return md.render()

    def to_json_schema(self) -> dict[str, Any]:
        r"""Generate a JSON Schema manifest describing every command and parameter in this CLI.

        Returns:
            dict[str, Any]: JSON Schema Draft 2020-12 dictionary with `prog`, `description`, `version`, and `commands`.

        Examples:
            ```python
            schema = cli.to_json_schema()
            print(list(schema["commands"]))
            ```
        """
        if self.root_command is not None:
            root_cmd = self.root_command
            desc = Colors.strip_ansi(self.config.description or root_cmd.description or "").strip()
            commands_map = {root_cmd.name: root_cmd.to_json_schema()}
        else:
            desc = Colors.strip_ansi(self.config.description or "").strip()
            commands_map = {cmd.name: cmd.to_json_schema() for cmd in self.commands}

        return {
            "$schema": "https://json-schema.org/draft/2020-12/schema",
            "prog": self.prog,
            "description": desc,
            "version": self.config.version,
            "commands": commands_map,
        }

    def to_skill_md(self) -> str:
        r"""Generate a ready-to-use `SKILL.md` guide (with YAML frontmatter) for AI coding agents.

        Returns:
            str: Markdown skill document summarizing usage tips and every command in this CLI.
        """
        prog = self.prog or "cli"
        root_cmd = self.root_command
        raw_desc = (
            self.config.description
            or (root_cmd.description if root_cmd is not None else "")
            or f"Execute {prog} CLI commands."
        )
        tips = [
            r"Set `CLIO_AGENT=1` in the environment for concise, token-efficient error messages and to disable interactive `\r` progress spinners.",
        ]
        if self.config.enable_agent_flags:
            cmd_placeholder = "" if root_cmd is not None else " <command>"
            tips.extend(
                (
                    f"Pass `--json` (e.g. `{prog}{cmd_placeholder} --json`) to receive a structured JSON envelope (`ok`, `command`, `result`, `messages`, `error`).",
                    f"Pass `--dry-run` (e.g. `{prog}{cmd_placeholder} ... --dry-run`) to validate arguments and inspect resolved parameter bindings without side effects.",
                    f"Run `{prog} --schema` to inspect the full JSON Schema specification.",
                    f"Run `{prog} --help-md` to render Markdown reference documentation.",
                )
            )
        return MarkdownWriter.render_skill_docs(
            prog=prog,
            description=raw_desc,
            section_title="Agent Execution & Introspection",
            tips=tips,
            reference_md=self.to_markdown(heading_level=2),
        )

    def _emit_eager_action(
        self,
        action: EagerAction,
        *,
        target_cmd: BaseCommand | None,
        prog_prefix: str,
        is_single_root: bool,
    ) -> None:
        r"""Execute an eager zero-argument introspection flag and exit with status 0."""
        use_root = target_cmd is None or is_single_root
        match action:
            case "help":
                help_out = self.format_help() if use_root else target_cmd.format_help(prog_prefix=prog_prefix)  # type: ignore[union-attr]
                StreamIO.write(help_out, end=b"")
            case "version":
                StreamIO.write(f"{self.prog} {self.config.version}")
            case "schema":
                payload = self.to_json_schema() if use_root else target_cmd.to_json_schema()  # type: ignore[union-attr]
                StreamIO.write_json(payload)
            case "help_md":
                md = self.to_markdown() if use_root else target_cmd.to_markdown(prog_prefix=prog_prefix)  # type: ignore[union-attr]
                StreamIO.write(md)
            case "skill":
                skill = (
                    self.to_skill_md()
                    if use_root
                    else target_cmd.to_skill_md(  # type: ignore[union-attr]
                        prog_prefix=prog_prefix,
                        enable_agent_flags=self.config.enable_agent_flags,
                    )
                )
                StreamIO.write(skill)
        sys.exit(0)

    def _handle_parse_error(
        self,
        err: ParseError,
        *,
        json_requested: bool,
        target_cmd: BaseCommand | None,
        prog_prefix: str,
        is_single_root: bool,
        messages: Sequence[AgentMessage] = (),
    ) -> None:
        r"""Format a `ParseError` according to `--json`, `CLIO_AGENT=1`, or interactive TTY mode and exit(2)."""
        if json_requested:
            err_result = AgentResult(
                ok=False,
                command=err.command_path or self.prog,
                messages=tuple(messages),
                error=AgentErrorSpec(
                    message=Colors.strip_ansi(str(err)).strip(),
                    exit_code=err.exit_code,
                    usage=err.usage or None,
                    suggestions=err.suggestions,
                ),
            )
            StreamIO.write_json(err_result)
            sys.exit(err.exit_code)

        cmd_path_str = err.command_path or self.prog
        display_msg = str(err)
        if err.suggestions:
            display_msg += f"\n    💡 Did you mean '{Colors.info(err.suggestions[0])}'?"
        if self.agent_mode:
            usage_line = err.usage or Colors.strip_ansi(self.format_usage()).strip()
            hint_line = f"    Run '{cmd_path_str} --help' for full help."
            StreamIO.write_err(f"{usage_line}\n{Colors.error('❌ Error:')} {display_msg}\n{hint_line}")
            sys.exit(err.exit_code)

        styled_usage = (
            self.format_usage().rstrip("\n")
            if (target_cmd is None or is_single_root)
            else target_cmd.format_usage(prog_prefix=prog_prefix).rstrip("\n")
        )
        fmt = self.config.formatter
        hint_text = Colors.muted(f"Try '{cmd_path_str} --help' for help.")
        if fmt.should_box(agent_mode=False):
            error_panel = fmt.format_error_box(str(err), suggestions=err.suggestions)
            StreamIO.write_err(f"{styled_usage}\n{hint_text}\n\n{error_panel}")
            sys.exit(err.exit_code)

        StreamIO.write_err(f"{styled_usage}\n{hint_text}\n\n{Colors.error('❌ Error:')} {display_msg}")
        sys.exit(err.exit_code)

    _AGENT_EAGER_MAP: ClassVar[Mapping[str, EagerAction]] = {
        "--schema": "schema",
        "--help-md": "help_md",
        "--skill": "skill",
    }

    def _consume_routing_flag(
        self,
        tok: str,
        *,
        allow_version: bool,
        allow_agent: bool,
        target_cmd: BaseCommand | None,
        prog_prefix: str,
        is_single_root: bool,
        modes: list[bool],
    ) -> bool:
        r"""Handle eager actions and global routing flags (`-V`, `--json`, `--dry-run`)."""
        action: EagerAction | None = None
        if tok in ("-h", "--help"):
            action = "help"
        elif allow_version and tok in ("-v", "--version"):
            action = "version"
        elif allow_agent:
            action = self._AGENT_EAGER_MAP.get(tok)
        if action is not None:
            self._emit_eager_action(
                action,
                target_cmd=target_cmd,
                prog_prefix=prog_prefix,
                is_single_root=is_single_root,
            )
        if tok in ("-V", "--verbose"):
            modes[0] = True
            return True
        if allow_agent and tok == "--json":
            modes[1] = True
            return True
        if allow_agent and tok == "--dry-run":
            modes[2] = True
            return True
        return False

    def _raise_unknown_routing_flag(self, tok: str, *, allow_version: bool, usage: str, command_path: str) -> None:
        r"""Raise a `ParseError` with fuzzy suggestions for an unrecognized routing-level flag."""
        pool = self._builtin_pool(has_version=allow_version, enable_agent_flags=self.config.enable_agent_flags)
        raise ParseError(
            f"unrecognized arguments: {tok}",
            usage=usage,
            suggestions=ScanPlan.fuzzy_suggest(tok.split("=", 1)[0], pool),
            command_path=command_path,
        )

    def _prepare_execution(self, args: Sequence[str] | None) -> _PreparedExecution | AgentResult | None:
        r"""Route subcommands lazily, scan tokens, and resolve dry-run or eager actions."""
        raw_tokens = list(sys.argv[1:] if args is None else args)
        enable_agent = self.config.enable_agent_flags
        has_version = self.config.version is not None
        json_requested = self.has_unquoted_json_flag(raw_tokens, enabled=enable_agent)

        modes = [False, False, False]  # [verbose, json_mode, dry_run]
        target_cmd: BaseCommand | None = None
        prog_prefix = ""
        is_single_root = self._root_entry is not None

        try:
            if is_single_root:
                current_cmd = self.root_command
                assert current_cmd is not None
                target_cmd = current_cmd
                prog_path = self.prog
                cmd_path: tuple[str, ...] = (current_cmd.name or self.prog,)
                tokens: Sequence[str] = raw_tokens
            else:
                root_usage = Colors.strip_ansi(self.format_usage()).strip()
                idx, total_root, after_dash = 0, len(raw_tokens), False
                matched_entry: _LazyCommandEntry | None = None

                while idx < total_root:
                    tok = raw_tokens[idx]
                    if not after_dash and tok == "--":
                        after_dash = True
                        idx += 1
                        continue
                    if not after_dash:
                        if self._consume_routing_flag(
                            tok,
                            allow_version=has_version,
                            allow_agent=enable_agent,
                            target_cmd=None,
                            prog_prefix="",
                            is_single_root=False,
                            modes=modes,
                        ):
                            idx += 1
                            continue
                        if len(tok) > 1 and tok[0] == "-":
                            self._raise_unknown_routing_flag(
                                tok, allow_version=has_version, usage=root_usage, command_path=self.prog
                            )

                    matched_entry = self._route_map.get(tok)
                    if matched_entry is None:
                        all_names = [name for e in self._entries for name in (e.name, *e.aliases)]
                        choices_str = ", ".join(repr(e.name) for e in self._entries)
                        msg = (
                            f"argument command: invalid choice: {tok!r} (choose from {choices_str})"
                            if choices_str
                            else f"unrecognized arguments: {tok}"
                        )
                        raise ParseError(
                            msg,
                            usage=root_usage,
                            suggestions=ScanPlan.fuzzy_suggest(tok, all_names),
                            command_path=self.prog,
                        )
                    idx += 1
                    break

                if matched_entry is None:
                    if not self._entries:
                        StreamIO.write(self.format_help(), end=b"")
                        return None
                    raise ParseError(
                        "the following arguments are required: command", usage=root_usage, command_path=self.prog
                    )

                current_cmd = matched_entry.resolve(self)
                target_cmd = current_cmd
                prog_prefix = self.prog
                prog_path = f"{self.prog} {current_cmd.name}"
                cmd_path = (current_cmd.name,)
                tokens = raw_tokens[idx:]

            while current_cmd.has_subcommands():
                sub_idx, sub_total, descended = 0, len(tokens), False
                cur_usage = Colors.strip_ansi(
                    self.format_usage() if is_single_root else current_cmd.format_usage(prog_prefix=prog_prefix)
                ).strip()

                while sub_idx < sub_total:
                    tok = tokens[sub_idx]
                    if tok == "--":
                        break
                    if self._consume_routing_flag(
                        tok,
                        allow_version=is_single_root and has_version,
                        allow_agent=enable_agent,
                        target_cmd=current_cmd,
                        prog_prefix=prog_prefix,
                        is_single_root=is_single_root,
                        modes=modes,
                    ):
                        sub_idx += 1
                        continue
                    if len(tok) > 1 and tok[0] == "-":
                        if current_cmd._is_executable():
                            break
                        self._raise_unknown_routing_flag(
                            tok,
                            allow_version=is_single_root and has_version,
                            usage=cur_usage,
                            command_path=prog_path,
                        )

                    child = current_cmd._match_subcommand(tok)
                    if child is not None:
                        prog_prefix = prog_path
                        prog_path = f"{prog_path} {child.name}"
                        cmd_path = (*cmd_path, child.name)
                        current_cmd = target_cmd = child
                        tokens = tokens[sub_idx + 1 :]
                        is_single_root = False
                        descended = True
                        break
                    if current_cmd._is_executable():
                        break

                    all_sub_names = [name for e in current_cmd._sub_entries for name in (e.name, *e.aliases)]
                    choices_str = ", ".join(repr(n) for n in current_cmd._subcommand_names())
                    raise ParseError(
                        f"argument {current_cmd.name}_subcommand: invalid choice: {tok!r} (choose from {choices_str})",
                        usage=cur_usage,
                        suggestions=ScanPlan.fuzzy_suggest(tok, all_sub_names),
                        command_path=prog_path,
                    )

                if descended:
                    continue
                if not current_cmd._is_executable():
                    raise ParseError(
                        f"the following arguments are required: {current_cmd.name}_subcommand",
                        usage=cur_usage,
                        command_path=prog_path,
                    )
                tokens = tokens[sub_idx:]
                break

            scan_plan = current_cmd.get_scan_plan()
            leaf_usage = Colors.strip_ansi(
                self.format_usage() if is_single_root else current_cmd.format_usage(prog_prefix=prog_prefix)
            ).strip()
            if "--json" in scan_plan.flag_map and not modes[1]:
                json_requested = False

            scan = scan_plan.parse(
                tokens,
                prog=prog_path,
                usage=leaf_usage,
                allow_version=is_single_root and has_version,
                enable_agent_flags=enable_agent,
            )
            if scan.eager_action is None:
                missing_cond = current_cmd.validate_scanned_values(scan.values, scan.provided)
                if missing_cond:
                    raise ParseError(
                        f"the following arguments are required: {', '.join(missing_cond)}",
                        usage=leaf_usage,
                        command_path=prog_path,
                    )

        except ParseError as err:
            self._handle_parse_error(
                err,
                json_requested=json_requested,
                target_cmd=target_cmd,
                prog_prefix=prog_prefix,
                is_single_root=is_single_root,
            )
            raise AssertionError("unreachable") from err  # pragma: no cover

        if scan.eager_action is not None:
            self._emit_eager_action(
                scan.eager_action,
                target_cmd=current_cmd,
                prog_prefix=prog_prefix,
                is_single_root=is_single_root,
            )

        self.verbose = modes[0] or scan.verbose
        is_json = modes[1] or scan.json_mode
        is_dry_run = modes[2] or scan.dry_run
        cmd_label = " ".join(cmd_path)

        if is_dry_run:
            resolved = current_cmd.resolve_arguments(scan.values, provided=scan.provided)
            dry_result = AgentResult(ok=True, command=cmd_label, dry_run=True, arguments=resolved)
            StreamIO.write_json(dry_result)
            return dry_result

        try:
            current_cmd.enforce_tty_guards(
                scan.values, provided=scan.provided, prog=prog_path, usage=leaf_usage, json_capture=is_json
            )
        except ParseError as err:
            self._handle_parse_error(
                err,
                json_requested=is_json,
                target_cmd=current_cmd,
                prog_prefix=prog_prefix,
                is_single_root=is_single_root,
            )

        assert isinstance(current_cmd, Command)
        return _PreparedExecution(
            current_cmd, cmd_label, scan, is_json, prog_path, prog_prefix, leaf_usage, is_single_root
        )

    def _handle_runtime_parse_error(
        self, err: ParseError, prepared: _PreparedExecution, messages: Sequence[AgentMessage] = ()
    ) -> None:
        cmd_path = err.command_path or (prepared.cmd_label if prepared.is_json else prepared.prog_path)
        norm = ParseError(
            str(err), usage=err.usage or prepared.leaf_usage, suggestions=err.suggestions, command_path=cmd_path
        )
        self._handle_parse_error(
            norm,
            json_requested=prepared.is_json,
            target_cmd=prepared.command,
            prog_prefix=prepared.prog_prefix,
            is_single_root=prepared.is_single_root,
            messages=messages,
        )

    def _finish_json_run(
        self,
        prepared: _PreparedExecution,
        ret: Any,
        messages: Sequence[AgentMessage],
        caught_parse: ParseError | None,
        caught_exc: Exception | None,
    ) -> AgentResult:
        r"""Route post-capture parse errors or finalize the `--json` execution envelope."""
        if caught_parse is not None:
            self._handle_runtime_parse_error(caught_parse, prepared, messages)
        if caught_exc is not None:
            exit_code = getattr(caught_exc, "exit_code", 1)
            err_env = AgentResult(
                ok=False,
                command=prepared.cmd_label,
                messages=tuple(messages),
                error=AgentErrorSpec(message=str(caught_exc), exit_code=exit_code),
            )
            StreamIO.write_json(err_env)
            sys.exit(exit_code)
        ok_env = AgentResult(ok=True, command=prepared.cmd_label, result=ret, messages=tuple(messages))
        StreamIO.write_json(ok_env)
        return ok_env

    def _exit_broken_pipe(self) -> Never:
        r"""Close tracked files, silence broken stdout, and exit with POSIX SIGPIPE code 141."""
        self.cleanup()
        if hasattr(sys.stdout, "fileno"):
            try:
                fd = sys.stdout.fileno()
                devnull = os.open(os.devnull, os.O_WRONLY)
                try:
                    os.dup2(devnull, fd)
                finally:
                    os.close(devnull)
            except OSError, ValueError, io.UnsupportedOperation:
                pass
        sys.exit(141)

    def run(self, args: Sequence[str] | None = None) -> Any:
        r"""Parse command-line arguments and execute the matched command.

        Automatically runs `async def` command handlers with `asyncio.run()`.

        Args:
            args (Sequence[str] | None): Argument list to parse. Defaults to `sys.argv[1:]`.

        Returns:
            Any: Return value of the executed command, an [`AgentResult`][clio.agent.AgentResult]
                when `--json` or `--dry-run` is used, or `None` when empty help is printed.

        Examples:
            ```python
            from clio.cli import Cli


            def add(a: int, b: int) -> int:
                return a + b


            assert Cli(command=add).run(["2", "3"]) == 5
            ```
        """
        try:
            prepared = self._prepare_execution(args)
            if not isinstance(prepared, _PreparedExecution):
                return prepared

            if prepared.is_json:
                caught_parse: ParseError | None = None
                caught_exc: Exception | None = None
                ret: Any = None
                with _OutputCaptureContext() as cap:
                    try:
                        ret = prepared.command._invoke_values(prepared.scan.values, provided=prepared.scan.provided)
                        if inspect.iscoroutine(ret):
                            ret = asyncio.run(ret)
                    except BrokenPipeError:
                        raise
                    except ParseError as p_err:
                        caught_parse = p_err
                    except self.catch_exceptions as exc:
                        caught_exc = exc
                return self._finish_json_run(prepared, ret, cap.messages, caught_parse, caught_exc)

            try:
                ret = prepared.command._invoke_values(prepared.scan.values, provided=prepared.scan.provided)
                return asyncio.run(ret) if inspect.iscoroutine(ret) else ret
            except BrokenPipeError:
                raise
            except ParseError as p_err:
                self._handle_runtime_parse_error(p_err, prepared)
            except self.catch_exceptions as exc:
                self.exit(str(exc), code=getattr(exc, "exit_code", 1))
        except BrokenPipeError:
            self._exit_broken_pipe()

    async def run_async(self, args: Sequence[str] | None = None) -> Any:
        r"""Parse command-line arguments and await the matched command on the running event loop.

        Use this instead of [`run`][clio.cli.Cli.run] when calling from inside an active
        `async` function.

        Args:
            args (Sequence[str] | None): Argument list to parse. Defaults to `sys.argv[1:]`.

        Returns:
            Any: Return value of the executed command or an [`AgentResult`][clio.agent.AgentResult]
                in `--json` / `--dry-run` mode.
        """
        try:
            prepared = self._prepare_execution(args)
            if not isinstance(prepared, _PreparedExecution):
                return prepared

            if prepared.is_json:
                caught_parse: ParseError | None = None
                caught_exc: Exception | None = None
                ret: Any = None
                with _OutputCaptureContext() as cap:
                    try:
                        ret = prepared.command._invoke_values(prepared.scan.values, provided=prepared.scan.provided)
                        if inspect.iscoroutine(ret):
                            ret = await ret
                    except BrokenPipeError:
                        raise
                    except ParseError as p_err:
                        caught_parse = p_err
                    except self.catch_exceptions as exc:
                        caught_exc = exc
                return self._finish_json_run(prepared, ret, cap.messages, caught_parse, caught_exc)

            try:
                ret = prepared.command._invoke_values(prepared.scan.values, provided=prepared.scan.provided)
                return await ret if inspect.iscoroutine(ret) else ret
            except BrokenPipeError:
                raise
            except ParseError as p_err:
                self._handle_runtime_parse_error(p_err, prepared)
            except self.catch_exceptions as exc:
                self.exit(str(exc), code=getattr(exc, "exit_code", 1))
        except BrokenPipeError:
            self._exit_broken_pipe()

    def __enter__(self) -> Self:
        r"""Enter the CLI context manager so tracked files and errors are handled on exit."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        r"""Close tracked files and convert common terminal/OS errors into clean exits."""
        self.cleanup()
        if exc_type is None:
            return
        match exc_type:
            case _ if issubclass(exc_type, KeyboardInterrupt):
                StreamIO.write_err("\n🛑 Cancelled by user.")
                sys.exit(1)
            case _ if issubclass(exc_type, BrokenPipeError):
                self._exit_broken_pipe()
            case _ if issubclass(exc_type, PermissionError):
                StreamIO.write_err(f"🔒 Permission denied: {exc_val}")
                sys.exit(1)
            case _ if issubclass(exc_type, FileNotFoundError):
                StreamIO.write_err(f"📄 File not found: {exc_val}")
                sys.exit(1)

    def exit(self, msg: str, code: int = 1) -> None:
        r"""Print an error message to standard error and exit the process.

        Args:
            msg (str): Error message to display.
            code (int): Non-zero exit status code.
        """
        StreamIO.write_err(f"❌ {msg}")
        sys.exit(code)

    def __del__(self) -> None:
        r"""Close any remaining tracked file handles when the CLI is garbage-collected."""
        self.cleanup()

    def cleanup(self) -> None:
        r"""Close all file handles opened through [`open_file`][clio.cli.Cli.open_file] except standard streams."""
        if not self._open_handles:
            return
        std_streams = (sys.stdout, sys.stdin, sys.stderr)
        protected = (*std_streams, *(getattr(s, "buffer", None) for s in std_streams))
        for handle in self._open_handles:
            if handle not in protected:
                handle.close()
        self._open_handles.clear()

    def is_tty_stderr(self) -> bool:
        r"""Return `True` when `stderr` is a live TTY and neither agent nor `--json` capture mode is active.

        Returns:
            bool: `True` if interactive ANSI progress and colors are safe on `stderr`.
        """
        return not self.agent_mode and not AgentResult.is_capturing() and StreamIO.is_tty("stderr")

    @contextmanager
    def stderr_color(self) -> Generator[None]:
        r"""Temporarily enable ANSI colors for live TTY `stderr` output even when `stdout` is piped.

        Respects `NO_COLOR` and `TERM=dumb`, and always restores the previous `Colors.ENABLED` state.

        Yields:
            None: Active context with `stderr`-appropriate `Colors.ENABLED`.
        """
        prev = Colors.ENABLED
        if os.environ.get("NO_COLOR") or os.environ.get("TERM") == "dumb":
            Colors.ENABLED = False
        elif not prev and self.is_tty_stderr():
            Colors.ENABLED = True
        try:
            yield
        finally:
            Colors.ENABLED = prev

    def emit_step(
        self,
        step: str,
        elapsed_s: float,
        metrics: Mapping[str, Any] | None = None,
        *,
        prefix: str | None = None,
    ) -> None:
        r"""Emit an aligned verbose pipeline step line to `stderr` (or the active `--json` sink).

        Args:
            step (str): Step name (such as `"filter"`, `"download"`, or `"align"`).
            elapsed_s (float): Step duration in seconds (`< 1.0` formatted in `ms`, otherwise `s`).
            metrics (Mapping[str, Any] | None): Optional key-value counters formatted with thousands commas for integers.
            prefix (str | None): Optional command prefix rendered as `"{prefix} · {step}"` for piped multi-stage runs.
        """
        if not self.verbose:
            return
        label = f"{prefix} · {step}" if prefix else step
        width = 22 if prefix else 18
        dur = f"{elapsed_s * 1000:7.1f} ms" if elapsed_s < 1.0 else f"{elapsed_s:8.2f} s"
        metrics_str = ", ".join(
            f"{k}={int(v):,}" if isinstance(v, numbers.Integral) and not isinstance(v, bool) else f"{k}={v}"
            for k, v in (metrics or {}).items()
        )
        suffix = f"  ({metrics_str})" if metrics_str else ""
        clear = "\r\033[2K" if self.is_tty_stderr() else ""
        with self.stderr_color():
            self.msg(f"{clear}  {Colors.cyan(f'{label:<{width}}')} {dur}{suffix}")

    def emit_box(self, title: str, lines: Sequence[str], *, enabled: bool = True) -> None:
        r"""Emit a rounded summary panel to `stderr` in verbose mode when `enabled` is `True`.

        Args:
            title (str): Box header title.
            lines (Sequence[str]): Body lines rendered inside the box.
            enabled (bool): Skip rendering when `False` (for example when output is piped downstream).
        """
        if not enabled or not self.verbose:
            return
        clear = "\r\033[2K" if self.is_tty_stderr() else ""
        with self.stderr_color():
            self.msg(f"{clear}{Colors.box('\n'.join(lines), title=title)}")

    @contextmanager
    def live_status(
        self,
        initial: str,
        *,
        is_piped: bool = False,
    ) -> Generator[tuple[Callable[[str], None] | None, Callable[[Any], None] | None]]:
        r"""Manage a live `stderr` spinner and step-event callback, suppressing animation when piped.

        When `is_piped=True` (`stdin` or `stdout` is a pipe) or `stderr` is not an interactive
        TTY, suppresses the cursor-parking spinner and prefixes verbose step lines with the
        stage name before `" · "` in `initial`. Otherwise runs an interactive spinner and
        updates its label on each completed step.

        Args:
            initial (str): Initial status label (such as `"fetch · resolving"`).
            is_piped (bool): Set `True` when `stdin` or `stdout` is attached to a pipe.

        Yields:
            tuple[Callable[[str], None] | None, Callable[[Any], None] | None]: A `(update_fn, on_step)`
                pair where `update_fn` updates spinner text (or `None` when suppressed) and
                `on_step` accepts any event exposing `.step`, `.elapsed_s`, and `.metrics`.
        """
        if is_piped or not self.is_tty_stderr():
            prefix = initial.split(" · ", 1)[0] if is_piped else None

            def _on_piped_step(ev: Any) -> None:
                self.emit_step(ev.step, ev.elapsed_s, ev.metrics, prefix=prefix)

            yield None, (_on_piped_step if self.verbose else None)
            return

        with self.spinner(initial) as sp:

            def _on_tty_step(ev: Any) -> None:
                sp.update(f"{ev.step} · complete")
                if self.verbose:
                    with sp._lock:
                        self.emit_step(ev.step, ev.elapsed_s, ev.metrics)

            yield sp.update, _on_tty_step

    def msg(self, msg: str | None) -> None:
        r"""Write a status message to standard error when verbose mode (`-V` / `--verbose`) is active.

        In `--json` mode, records the message in the structured `messages` list instead of
        writing to standard error.

        Args:
            msg (str | None): Message text to emit.
        """
        if self.verbose:
            if (sink := AgentResult._ACTIVE_MESSAGE_SINK.get()) is not None and msg is not None:
                sink.append(AgentMessage(level="info", text=Colors.strip_ansi(str(msg)).strip()))
                return
            StreamIO.write_err("" if msg is None else str(msg))

    def progress(self, iterable: Iterable[Any], msg: str) -> Iterable[Any]:
        r"""Yield items from an iterable while displaying a progress counter in verbose mode.

        Args:
            iterable (Iterable[Any]): Items to iterate over.
            msg (str): Prefix label printed before the `current/total` counter.

        Yields:
            Any: Each item from `iterable` unchanged.
        """
        if not self.verbose:
            yield from iterable
            return

        try:
            total: int | str = len(iterable)  # type: ignore
        except TypeError:
            total = "?"

        if (sink := AgentResult._ACTIVE_MESSAGE_SINK.get()) is not None:
            sink.append(AgentMessage(level="info", text=f"{Colors.strip_ansi(msg).strip()} ({total})"))
            yield from iterable
            return

        if self.agent_mode:
            StreamIO.write_err(f"{msg} ({total})")
            yield from iterable
            return

        for i, item in enumerate(iterable, start=1):
            StreamIO.write_err(f"\r{msg} {i}/{total}", end=b"")
            yield item

        StreamIO.write_err(b"")

    def open_file(self, file: str | os.PathLike[str], mode: str = "rb") -> IO[Any]:
        r"""Open a filesystem path or standard stream (`"-"`, `"stdin"`, `"stdout"`) with automatic cleanup.

        When `file` is `"-"`, opens `sys.stdin` (or `sys.stdin.buffer` in binary mode) for read
        modes, and `sys.stdout` (or `sys.stdout.buffer`) for write/append/create modes. All
        real files opened by this method are closed automatically by [`cleanup`][clio.cli.Cli.cleanup].

        Args:
            file (str | os.PathLike[str]): Path to open, or `"-"` / `"stdin"` / `"stdout"`.
            mode (str): Standard Python file mode string (such as `"rb"`, `"r"`, `"wb"`, `"w"`).

        Returns:
            IO[Any]: Opened file object or standard stream handle.

        Examples:
            ```python
            with Cli(prog="demo") as cli:
                fh = cli.open_file("-", "wb")
            ```
        """
        raw_path = os.fspath(file)
        is_bin = "b" in mode
        is_write = any(ch in mode for ch in ("w", "a", "x"))
        if raw_path in ("stdout", "/dev/stdout") or (raw_path == "-" and is_write):
            return sys.stdout.buffer if is_bin and hasattr(sys.stdout, "buffer") else sys.stdout
        if raw_path in ("stdin", "/dev/stdin") or (raw_path == "-" and not is_write):
            return sys.stdin.buffer if is_bin and hasattr(sys.stdin, "buffer") else sys.stdin

        handle = open(file, mode)
        self._open_handles.append(handle)
        return handle


BaseCommand._CLI_CLS = Cli
