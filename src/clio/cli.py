r"""Root CLI application router (`Cli`), immutable configuration (`CliConfig`), and `PackageMeta` metadata helper."""

import asyncio
import importlib.metadata
import inspect
import os
import sys
import types
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import IO, Any, ClassVar, Self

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
    r"""Immutable package distribution metadata extracted via `importlib.metadata`.

    Attributes:
        name (str): Distribution package name.
        version (str): Installed distribution version string.
        summary (str): One-line package summary from `pyproject.toml` / `METADATA`.
        author (str): Package author name or email contact.
        license (str): Package license identifier.
        homepage (str): Homepage URL if declared in distribution metadata.
        repository (str): Source repository URL if declared in distribution metadata.
        documentation (str): Documentation URL if declared in distribution metadata.
        urls (Mapping[str, str]): Read-only mapping of all `Project-URL` entries.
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
        r"""Resolve and cache distribution metadata for an installed Python package."""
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
        homepage = lower_urls.get("homepage") or meta.get("Home-page") or ""
        repository = lower_urls.get("repository") or lower_urls.get("source") or ""
        documentation = lower_urls.get("documentation") or lower_urls.get("docs") or ""

        result = cls(
            name=meta.get("Name") or package,
            version=meta.get("Version") or "",
            summary=meta.get("Summary") or "",
            author=meta.get("Author") or meta.get("Author-email") or "",
            license=meta.get("License-Expression") or meta.get("License") or "",
            homepage=homepage,
            repository=repository,
            documentation=documentation,
            urls=types.MappingProxyType(urls),
        )
        cls._CACHE[package] = result
        return result

    def to_dict(self) -> dict[str, Any]:
        r"""Serialize package metadata into a JSON-ready dictionary."""
        payload: dict[str, Any] = {
            "name": self.name,
            "version": self.version,
            "summary": self.summary,
        }
        for attr in ("author", "license", "homepage", "repository", "documentation"):
            if val := getattr(self, attr):
                payload[attr] = val
        return payload

    def format_display(self, *, agent_mode: bool | None = None) -> str:
        r"""Render package metadata for human terminals or compact agent output."""
        title = f"{self.name} v{self.version}" if self.version else self.name
        rows = [
            (label, value)
            for label, value in (
                ("Summary", self.summary),
                ("Author", self.author),
                ("License", self.license),
                ("Homepage", self.homepage),
                ("Repository", self.repository),
                ("Docs", self.documentation),
            )
            if value
        ]
        eff_agent = AgentResult.detect_agent_mode() if agent_mode is None else agent_mode
        if not eff_agent and HelpFormatter.DEFAULT.should_box(agent_mode=False):
            if not rows:
                return Colors.box(
                    title,
                    box_style=BoxStyle.ROUNDED,
                    border_style=HelpFormatter.PANEL_BORDER_STYLE,
                    title_style=HelpFormatter.PANEL_TITLE_STYLE,
                )
            label_w = max(len(label) for label, _ in rows)
            lines = [
                f"{Colors.cyan(f'{label}:', bold=True)}{' ' * (label_w - len(label) + 1)}{val}" for label, val in rows
            ]
            return Colors.box(
                lines,
                title=title,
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
        r"""Resolve package metadata, print it in interactive terminal mode, and return a dict."""
        resolved = cls.resolve(package)
        if resolved is None:
            meta = cls(name=package, version=version, summary=summary)
        elif (not resolved.version and version) or (not resolved.summary and summary):
            meta = cls(
                name=resolved.name or package,
                version=resolved.version or version,
                summary=resolved.summary or summary,
                author=resolved.author,
                license=resolved.license,
                homepage=resolved.homepage,
                repository=resolved.repository,
                documentation=resolved.documentation,
                urls=resolved.urls,
            )
        else:
            meta = resolved
        if AgentResult._ACTIVE_MESSAGE_SINK.get() is None:
            StreamIO.write(meta.format_display())
        return meta.to_dict()


@dataclass(frozen=True, slots=True)
class CliConfig:
    r"""Immutable configuration specification for a [`Cli`][clio.cli.Cli] application.

    Attributes:
        prog (str | None): Program name displayed in usage.
        description (str | None): Header description text displayed in top-level help.
        epilog (str | None): Footer epilog text displayed in top-level help.
        version (str | None): Program version string.
        catch_exceptions (tuple[type[Exception], ...]): Exception classes trapped cleanly without traceback.
        formatter (HelpFormatter): Immutable ANSI help and usage formatter specification.
        package_meta (PackageMeta | None): Resolved `importlib.metadata` package specification, if any.
        enable_agent_flags (bool): Whether opt-in agent CLI flags (`--json`, `--dry-run`, `--schema`,
            `--help-md`, `--skill`) are registered.
    """

    prog: str | None = None
    description: str | None = None
    epilog: str | None = None
    version: str | None = None
    catch_exceptions: tuple[type[Exception], ...] = (CliError,)
    formatter: HelpFormatter = HelpFormatter.DEFAULT
    package_meta: PackageMeta | None = None
    enable_agent_flags: bool = False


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
    r"""Root Command Line Interface runner, lazy subcommand router, and context manager.

    Coordinates zero-`argparse` lazy subcommand routing, single-command execution,
    synchronous and `async` command invocation, structured agent introspection, safe file
    handle tracking, error trapping, and progress/spinner reporting.
    """

    @staticmethod
    def has_unquoted_json_flag(tokens: Sequence[str], *, enabled: bool) -> bool:
        r"""Return `True` if `--json` appears before any `--` end-of-options sentinel."""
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
        enable_agent_flags: bool = False,
        agent_mode: bool | None = None,
    ) -> None:
        r"""Initialize root CLI application instance with optional `importlib.metadata` auto-population."""
        self._open_handles: list[IO[Any]] = []
        cmd_list = list(commands)
        if command is not None and cmd_list:
            raise ValueError("Cannot specify both 'command' (single-command mode) and 'commands' (subcommand mode).")

        candidate_pkg = package
        if candidate_pkg is None:
            if prog is not None:
                candidate_pkg = prog
            else:
                if type(self) is not Cli:
                    mod_root = type(self).__module__.split(".", 1)[0]
                    if mod_root not in ("__main__", "builtins", "clio"):
                        candidate_pkg = mod_root
                if candidate_pkg is None and (frame := inspect.currentframe()) is not None:
                    caller = frame.f_back
                    while caller is not None:
                        caller_pkg = caller.f_globals.get("__package__")
                        if isinstance(caller_pkg, str) and caller_pkg:
                            pkg_root = caller_pkg.split(".", 1)[0]
                            if pkg_root == "clio":
                                caller = caller.f_back
                                continue
                            if pkg_root not in ("__main__", "builtins"):
                                candidate_pkg = pkg_root
                        break

        pkg_meta = PackageMeta.resolve(candidate_pkg) if candidate_pkg else None

        if description is None and type(self) is not Cli:
            parsed_desc, _ = DocstringParser.parse_description(type(self))
            if parsed_desc:
                description = parsed_desc

        if pkg_meta is not None:
            if prog is None and pkg_meta.name:
                prog = pkg_meta.name
            if description is None and pkg_meta.summary:
                description = pkg_meta.summary
            if version is None and pkg_meta.version:
                version = pkg_meta.version

        self._root_entry: _LazyCommandEntry | None = _LazyCommandEntry(command) if command is not None else None
        self._entries: list[_LazyCommandEntry] = []
        self._route_map: dict[str, _LazyCommandEntry] = {}

        self.config = CliConfig(
            prog=prog,
            description=description,
            epilog=epilog,
            version=version,
            catch_exceptions=(CliError, *catch_exceptions),
            formatter=formatter,
            package_meta=pkg_meta,
            enable_agent_flags=enable_agent_flags,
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
        r"""Whether token-efficient agent runtime mode (`CLIO_AGENT=1`) is active."""
        if self._agent_mode_override is not None:
            return self._agent_mode_override
        return AgentResult.detect_agent_mode()

    @property
    def root_command(self) -> BaseCommand | None:
        r"""Materialize and return the single root command when configured via `Cli(command=...)`, else `None`."""
        if self._root_entry is None:
            return None
        return self._root_entry.resolve(self)

    @property
    def commands(self) -> tuple[BaseCommand, ...]:
        r"""Materialize and return all registered top-level subcommands."""
        return tuple(entry.resolve(self) for entry in self._entries)

    @classmethod
    def from_package(cls, package: str, **kwargs: Any) -> Self:
        r"""Construct a `Cli` instance pre-populated from an installed package's `importlib.metadata`."""
        return cls(package=package, **kwargs)

    def add_command(self, command: CommandTarget) -> Self:
        r"""Lazily index and attach a top-level command without compiling parameter specs."""
        if self._root_entry is not None:
            raise ValueError("Cannot add subcommands to a single-command Cli(command=...) instance.")
        entry = _LazyCommandEntry(command)
        self._entries.append(entry)
        self._route_map[entry.name] = entry
        for alias in entry.aliases:
            self._route_map[alias] = entry
        return self

    def add_commands(self, *commands: CommandTarget) -> Self:
        r"""Lazily index and attach multiple top-level commands."""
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
        r"""Create an agent-aware [`Spinner`][clio.spinner.Spinner] inheriting this CLI's `agent_mode` setting."""
        return Spinner(
            message,
            config=config,
            stream=stream,
            agent_mode=self._agent_mode_override,
            show_elapsed=show_elapsed,
        )

    def format_usage(self) -> str:
        r"""Render the single-line ANSI usage synopsis for the root CLI."""
        root_cmd = self.root_command
        positionals = root_cmd.get_scan_plan().positionals if root_cmd is not None else ()
        has_subs = root_cmd.has_subcommands() if root_cmd is not None else bool(self._entries)
        return self.config.formatter.format_usage(
            self.prog, positionals=positionals, has_options=True, has_subcommands=has_subs
        )

    def format_help(self) -> str:
        r"""Render complete ANSI help output for the root CLI without evaluating subcommand annotations."""
        root_cmd = self.root_command
        if root_cmd is not None:
            desc = self.config.description if self.config.description is not None else root_cmd.description
            scan_plan: ScanPlan | None = root_cmd.get_scan_plan()
            sub_rows = root_cmd._subcommand_help_rows()
        else:
            desc = self.config.description
            scan_plan = None
            sub_rows = tuple((entry.name, entry.aliases, entry.summary()) for entry in self._entries)
        return self.config.formatter.format_help(
            self.prog,
            description=desc,
            epilog=self.config.epilog,
            scan_plan=scan_plan,
            subcommands=sub_rows,
            subcommands_title="💬 Commands",
            has_version=self.config.version is not None,
            enable_agent_flags=self.config.enable_agent_flags,
            agent_mode=self.agent_mode,
        )

    def to_markdown(self, *, heading_level: int = 1, include_global_options: bool = False) -> str:
        r"""Generate zero-dependency GitHub-flavored Markdown documentation for the entire CLI application."""
        prog = self.prog
        root_cmd = self.root_command
        desc_text = self.config.description or (root_cmd.description if root_cmd is not None else None)
        title = f"`{prog}` `v{self.config.version}`" if self.config.version else f"`{prog}`"
        md = MarkdownWriter().heading(title, level=heading_level).paragraph(desc_text).code_block(self.format_usage())

        if root_cmd is not None:
            scan_plan = root_cmd.get_scan_plan()
            extra_rows = MarkdownWriter.global_option_rows(
                shadowed=scan_plan.flag_map,
                version=self.config.version,
                enable_agent_flags=self.config.enable_agent_flags,
            )
            md.parameter_sections(scan_plan.positionals, scan_plan.options, extra_option_rows=extra_rows)
        else:
            global_rows = MarkdownWriter.global_option_rows(
                version=self.config.version,
                enable_agent_flags=self.config.enable_agent_flags,
            )
            md.option_table((), extra_rows=global_rows, title="Global Options")
            resolved_cmds = self.commands
            md.command_table(
                [(c.name, c.aliases, c.help_text or c.description) for c in resolved_cmds],
                anchor_prefix=prog,
            )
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
        r"""Generate a complete JSON Schema manifest for the CLI application."""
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
        r"""Generate a zero-dependency Agent `SKILL.md` file (with YAML frontmatter) for the entire CLI."""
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
        if self.agent_mode:
            display_msg = str(err)
            if err.suggestions:
                display_msg += f"\n    💡 Did you mean '{Colors.info(err.suggestions[0])}'?"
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

        display_msg = str(err)
        if err.suggestions:
            display_msg += f"\n    💡 Did you mean '{Colors.info(err.suggestions[0])}'?"
        StreamIO.write_err(f"{styled_usage}\n{hint_text}\n\n{Colors.error('❌ Error:')} {display_msg}")
        sys.exit(err.exit_code)

    def _check_eager_token(
        self,
        tok: str,
        *,
        allow_version: bool,
        allow_agent: bool,
        target_cmd: BaseCommand | None,
        prog_prefix: str,
        is_single_root: bool,
    ) -> None:
        r"""Dispatch eager introspection tokens (`-h`, `-v`, `--schema`, `--help-md`, `--skill`) immediately."""
        action: EagerAction | None = None
        if tok in ("-h", "--help"):
            action = "help"
        elif allow_version and tok in ("-v", "--version"):
            action = "version"
        elif allow_agent:
            match tok:
                case "--schema":
                    action = "schema"
                case "--help-md":
                    action = "help_md"
                case "--skill":
                    action = "skill"
        if action is not None:
            self._emit_eager_action(
                action,
                target_cmd=target_cmd,
                prog_prefix=prog_prefix,
                is_single_root=is_single_root,
            )

    @staticmethod
    def _finalize_json_run(
        cmd_label: str,
        ret: Any,
        messages: Sequence[AgentMessage],
        caught_exc: Exception | None,
    ) -> AgentResult:
        r"""Emit JSON `AgentResult` envelope for success or trapped exception."""
        if caught_exc is not None:
            exit_code = getattr(caught_exc, "exit_code", 1)
            err_env = AgentResult(
                ok=False,
                command=cmd_label,
                messages=tuple(messages),
                error=AgentErrorSpec(message=str(caught_exc), exit_code=exit_code),
            )
            StreamIO.write_json(err_env)
            sys.exit(exit_code)
        ok_env = AgentResult(ok=True, command=cmd_label, result=ret, messages=tuple(messages))
        StreamIO.write_json(ok_env)
        return ok_env

    def _prepare_execution(self, args: Sequence[str] | None) -> _PreparedExecution | AgentResult | None:
        r"""Route subcommands lazily, scan tokens, and resolve dry-run or eager actions."""
        raw_tokens = list(sys.argv[1:] if args is None else args)
        enable_agent = self.config.enable_agent_flags
        has_version = self.config.version is not None
        json_requested = self.has_unquoted_json_flag(raw_tokens, enabled=enable_agent)

        verbose = False
        json_mode = False
        dry_run = False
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
                idx = 0
                total_root = len(raw_tokens)
                after_dash = False
                matched_entry: _LazyCommandEntry | None = None

                while idx < total_root:
                    tok = raw_tokens[idx]
                    if not after_dash and tok == "--":
                        after_dash = True
                        idx += 1
                        continue
                    if not after_dash:
                        self._check_eager_token(
                            tok,
                            allow_version=has_version,
                            allow_agent=enable_agent,
                            target_cmd=None,
                            prog_prefix="",
                            is_single_root=False,
                        )
                        if tok in ("-V", "--verbose"):
                            verbose = True
                            idx += 1
                            continue
                        if enable_agent and tok == "--json":
                            json_mode = True
                            idx += 1
                            continue
                        if enable_agent and tok == "--dry-run":
                            dry_run = True
                            idx += 1
                            continue

                        if len(tok) > 1 and tok[0] == "-":
                            flag_part = tok.split("=", 1)[0]
                            pool = self._builtin_pool(
                                has_version=has_version,
                                enable_agent_flags=enable_agent,
                            )
                            raise ParseError(
                                f"unrecognized arguments: {tok}",
                                usage=root_usage,
                                suggestions=ScanPlan.fuzzy_suggest(flag_part, pool),
                                command_path=self.prog,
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
                        "the following arguments are required: command",
                        usage=root_usage,
                        command_path=self.prog,
                    )

                current_cmd = matched_entry.resolve(self)
                target_cmd = current_cmd
                prog_prefix = self.prog
                prog_path = f"{self.prog} {current_cmd.name}"
                cmd_path = (current_cmd.name,)
                tokens = raw_tokens[idx:]

            while current_cmd.has_subcommands():
                sub_idx = 0
                sub_total = len(tokens)
                descended = False
                cur_usage = Colors.strip_ansi(
                    self.format_usage() if is_single_root else current_cmd.format_usage(prog_prefix=prog_prefix)
                ).strip()

                while sub_idx < sub_total:
                    tok = tokens[sub_idx]
                    if tok == "--":
                        break
                    self._check_eager_token(
                        tok,
                        allow_version=is_single_root and has_version,
                        allow_agent=enable_agent,
                        target_cmd=current_cmd,
                        prog_prefix=prog_prefix,
                        is_single_root=is_single_root,
                    )
                    if tok in ("-V", "--verbose"):
                        verbose = True
                        sub_idx += 1
                        continue
                    if enable_agent and tok == "--json":
                        json_mode = True
                        sub_idx += 1
                        continue
                    if enable_agent and tok == "--dry-run":
                        dry_run = True
                        sub_idx += 1
                        continue

                    if len(tok) > 1 and tok[0] == "-":
                        if current_cmd._is_executable():
                            break
                        flag_part = tok.split("=", 1)[0]
                        pool = self._builtin_pool(
                            has_version=is_single_root and has_version,
                            enable_agent_flags=enable_agent,
                        )
                        raise ParseError(
                            f"unrecognized arguments: {tok}",
                            usage=cur_usage,
                            suggestions=ScanPlan.fuzzy_suggest(flag_part, pool),
                            command_path=prog_path,
                        )

                    child = current_cmd._match_subcommand(tok)
                    if child is not None:
                        prog_prefix = prog_path
                        prog_path = f"{prog_path} {child.name}"
                        cmd_path = (*cmd_path, child.name)
                        current_cmd = child
                        target_cmd = child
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

            if "--json" in scan_plan.flag_map and not json_mode:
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

        self.verbose = verbose or scan.verbose
        is_json = json_mode or scan.json_mode
        is_dry_run = dry_run or scan.dry_run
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
            str(err),
            usage=err.usage or prepared.leaf_usage,
            suggestions=err.suggestions,
            command_path=cmd_path,
        )
        self._handle_parse_error(
            norm,
            json_requested=prepared.is_json,
            target_cmd=prepared.command,
            prog_prefix=prepared.prog_prefix,
            is_single_root=prepared.is_single_root,
            messages=messages,
        )

    def run(self, args: Sequence[str] | None = None) -> Any:
        r"""Parse CLI tokens and execute the matched command handler."""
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
                except ParseError as p_err:
                    caught_parse = p_err
                except self.catch_exceptions as exc:
                    caught_exc = exc
            if caught_parse is not None:
                self._handle_runtime_parse_error(caught_parse, prepared, cap.messages)
            return self._finalize_json_run(prepared.cmd_label, ret, cap.messages, caught_exc)

        try:
            ret = prepared.command._invoke_values(prepared.scan.values, provided=prepared.scan.provided)
            return asyncio.run(ret) if inspect.iscoroutine(ret) else ret
        except ParseError as p_err:
            self._handle_runtime_parse_error(p_err, prepared)
        except self.catch_exceptions as exc:
            self.exit(str(exc), code=getattr(exc, "exit_code", 1))

    async def run_async(self, args: Sequence[str] | None = None) -> Any:
        r"""Parse CLI tokens and asynchronously execute the matched command on the active event loop."""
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
                except ParseError as p_err:
                    caught_parse = p_err
                except self.catch_exceptions as exc:
                    caught_exc = exc
            if caught_parse is not None:
                self._handle_runtime_parse_error(caught_parse, prepared, cap.messages)
            return self._finalize_json_run(prepared.cmd_label, ret, cap.messages, caught_exc)

        try:
            ret = prepared.command._invoke_values(prepared.scan.values, provided=prepared.scan.provided)
            return await ret if inspect.iscoroutine(ret) else ret
        except ParseError as p_err:
            self._handle_runtime_parse_error(p_err, prepared)
        except self.catch_exceptions as exc:
            self.exit(str(exc), code=getattr(exc, "exit_code", 1))

    def __enter__(self) -> Self:
        r"""Enter context manager scope returning CLI instance."""
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: types.TracebackType | None,
    ) -> None:
        r"""Exit context manager scope and clean up allocated resources."""
        self.cleanup()
        if exc_type is None:
            return
        match exc_type:
            case _ if issubclass(exc_type, KeyboardInterrupt):
                StreamIO.write_err("\n🛑 Cancelled by user.")
                sys.exit(1)
            case _ if issubclass(exc_type, BrokenPipeError):
                devnull = os.open(os.devnull, os.O_WRONLY)
                os.dup2(devnull, sys.stdout.fileno())
                sys.exit(130)
            case _ if issubclass(exc_type, PermissionError):
                StreamIO.write_err(f"🔒 Permission denied: {exc_val}")
                sys.exit(1)
            case _ if issubclass(exc_type, FileNotFoundError):
                StreamIO.write_err(f"📄 File not found: {exc_val}")
                sys.exit(1)

    def exit(self, msg: str, code: int = 1) -> None:
        r"""Write error message to stderr and terminate process."""
        StreamIO.write_err(f"❌ {msg}")
        sys.exit(code)

    def __del__(self) -> None:
        r"""Clean up resource handles upon garbage collection."""
        self.cleanup()

    def cleanup(self) -> None:
        r"""Close any open file handles tracked by this CLI instance."""
        if not self._open_handles:
            return
        std_streams = (sys.stdout, sys.stdin, sys.stderr)
        protected = (*std_streams, *(getattr(s, "buffer", None) for s in std_streams))
        for handle in self._open_handles:
            if handle not in protected:
                handle.close()
        self._open_handles.clear()

    def msg(self, msg: str | None) -> None:
        r"""Write UTF-8 informational message to stderr if verbose mode is enabled."""
        if self.verbose:
            if (sink := AgentResult._ACTIVE_MESSAGE_SINK.get()) is not None and msg is not None:
                sink.append(AgentMessage(level="info", text=Colors.strip_ansi(str(msg)).strip()))
                return
            StreamIO.write_err("" if msg is None else str(msg))

    def progress(self, iterable: Iterable[Any], msg: str) -> Iterable[Any]:
        r"""Wrap iterable to display live progress counter on stderr when verbose mode is active."""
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
        r"""Open file path or return standard `stdin`/`stdout` stream handle with tracking."""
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
