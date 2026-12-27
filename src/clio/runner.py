r"""Zero-edit command runner (`TargetSpec`, `Runner`) for executing existing Python files, modules, classes, and functions directly from the terminal."""

import dataclasses
import importlib
import importlib.util
import inspect
import os
import sys
import types
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar, Never, Self, final

from clio.agent import AgentErrorSpec, AgentResult, StreamIO
from clio.arg import Arg, ParameterSpec
from clio.cli import Cli, PackageMeta
from clio.color import Colors
from clio.command import BaseCommand, Command, CommandGroup, CommandTarget
from clio.docstr import DocstringParser
from clio.help import HelpFormatter
from clio.parser import CliError, ParseError, ScanPlan


@dataclass(frozen=True, slots=True)
class TargetSpec:
    r"""Parsed representation of a `clio` command-line target such as `script.py:my_fn` or `pkg.mod:Cls.run`.

    Attributes:
        module_or_path (str): Python file path (`path/to/script.py`) or dotted import path (`pkg.mod`).
        symbol (str | None): Optional function, class, or `Class.method` path after `:`.
        is_file (bool): `True` when `module_or_path` points to a file on disk rather than an importable module name.

    Examples:
        ```python
        from clio.runner import TargetSpec

        spec = TargetSpec.parse("tools/build.py:compile_assets")
        assert spec.is_file is True
        assert spec.symbol == "compile_assets"
        ```
    """

    module_or_path: str
    symbol: str | None = None
    is_file: bool = False

    @classmethod
    def parse(cls, raw: str) -> Self:
        r"""Parse a target specifier string into a [`TargetSpec`][clio.runner.TargetSpec].

        Preserves Windows drive letters (such as `C:\repo\script.py:fn`) when splitting on `:`.

        Args:
            raw (str): Target specifier (`path/to/script.py[:symbol]` or `pkg.mod[:symbol]`).

        Returns:
            Self: Parsed `TargetSpec` instance.

        Raises:
            CliError: If the target string, module/path part, or symbol part after `:` is empty.
        """
        cleaned = raw.strip()
        if not cleaned:
            raise CliError("Target specification cannot be empty.", exit_code=2)

        colon_search_start = 2 if (len(cleaned) >= 2 and cleaned[1] == ":" and cleaned[0].isalpha()) else 0
        colon_idx = cleaned.find(":", colon_search_start)

        if colon_idx == -1:
            mod_part = cleaned
            sym_part: str | None = None
        else:
            mod_part = cleaned[:colon_idx].strip()
            raw_sym = cleaned[colon_idx + 1 :].strip()
            if not mod_part:
                raise CliError(
                    f"Invalid target {raw!r}: module or file path before ':' cannot be empty.",
                    exit_code=2,
                )
            if not raw_sym:
                raise CliError(
                    f"Invalid target {raw!r}: symbol name after ':' cannot be empty.",
                    exit_code=2,
                )
            sym_part = raw_sym

        is_file = mod_part.lower().endswith(".py") or "/" in mod_part or "\\" in mod_part or Path(mod_part).is_file()
        return cls(module_or_path=mod_part, symbol=sym_part, is_file=is_file)


@final
class Runner:
    r"""Static namespace powering the `clio` and `python -m clio` zero-edit command runner.

    Loads an existing Python script or importable module without running its
    `if __name__ == "__main__":` block, wraps any targeted function, `@dataclass`, class
    method, or public module symbols as a [`Cli`][clio.cli.Cli], and executes it with
    `--help`, `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill` enabled.

    Examples:
        ```python
        from clio.runner import Runner

        cli = Runner.build_cli("my_pkg.tools:summarize")
        result = Runner.run("my_pkg.tools:summarize", ["--limit", "5"])
        ```
    """

    _EXAMPLES: ClassVar[tuple[str, ...]] = (
        "clio path/to/script.py:my_fn --dry-run --json --count 3",
        "clio path/to/script.py --help-md",
        "clio my_pkg.tools:Cls.method --schema",
    )
    _POSITIONALS: ClassVar[tuple[ParameterSpec, ...]] = (
        ParameterSpec(
            name="target",
            annotation=str,
            docstring="Python file or module target (`path/to/script.py[:symbol]` or `pkg.module[:symbol]`).",
            is_optional=False,
            arg_meta=Arg(positional=True, metavar="TARGET"),
        ),
        ParameterSpec(
            name="args",
            annotation=list[str],
            default=(),
            docstring="Arguments forwarded to the target CLI (`--help`, `--json`, `--dry-run`, `--schema`, ...).",
            is_optional=True,
            arg_meta=Arg(positional=True, metavar="ARGS"),
        ),
    )
    _SCAN_PLAN: ClassVar[ScanPlan] = ScanPlan.compile(_POSITIONALS)

    def __new__(cls, *_args: object, **_kwargs: object) -> Never:
        r"""Prevent instantiation of static runner namespace."""
        raise TypeError("Runner is a static namespace class and cannot be instantiated.")

    @staticmethod
    def _identity_handler(instance: Any) -> Any:
        r"""Return a hydrated `@dataclass` instance directly when invoked via `:DataclassName`."""
        return instance

    @staticmethod
    def load_module(spec: TargetSpec) -> types.ModuleType:
        r"""Import or load the Python module identified by `spec` without running `__main__` blocks.

        Automatically resolves enclosing packages when `spec` points to a `.py` file inside a
        package directory so relative imports continue to work.

        Args:
            spec (TargetSpec): Parsed file or module target specifier.

        Returns:
            types.ModuleType: Loaded Python module object.

        Raises:
            CliError: If the file does not exist or importing/loading raises an error.
        """
        if spec.is_file:
            file_path = Path(spec.module_or_path)
            if file_path.is_dir() and (file_path / "__init__.py").is_file():
                file_path = file_path / "__init__.py"
            if not file_path.is_file():
                raise CliError(f"Target file not found: {spec.module_or_path!r}", exit_code=2)

            resolved = file_path.resolve()
            pkg_parts: list[str] = []
            if resolved.name == "__init__.py":
                cur = resolved.parent
                while (cur / "__init__.py").is_file():
                    pkg_parts.append(cur.name)
                    cur = cur.parent
                search_root = cur
                pkg_parts.reverse()
                dotted_name = ".".join(pkg_parts)
            else:
                cur = resolved.parent
                while (cur / "__init__.py").is_file():
                    pkg_parts.append(cur.name)
                    cur = cur.parent
                search_root = cur
                if pkg_parts:
                    pkg_parts.reverse()
                    dotted_name = ".".join((*pkg_parts, resolved.stem))
                else:
                    dotted_name = ""

            try:
                if dotted_name:
                    root_str = str(search_root)
                    if root_str not in sys.path:
                        sys.path.insert(0, root_str)
                    return importlib.import_module(dotted_name)

                parent_str = str(resolved.parent)
                if parent_str not in sys.path:
                    sys.path.insert(0, parent_str)

                mtime_ns = resolved.stat().st_mtime_ns
                mod_name = f"_clio_target_{abs(hash((str(resolved), mtime_ns))):x}_{resolved.stem}"
                if (existing := sys.modules.get(mod_name)) is not None:
                    return existing

                mod_spec = importlib.util.spec_from_file_location(mod_name, resolved)
                if mod_spec is None or mod_spec.loader is None:
                    raise CliError(f"Unable to create module spec for {spec.module_or_path!r}.", exit_code=2)

                module = importlib.util.module_from_spec(mod_spec)
                sys.modules[mod_name] = module
                try:
                    mod_spec.loader.exec_module(module)
                except Exception:
                    sys.modules.pop(mod_name, None)
                    raise
                return module
            except CliError:
                raise
            except Exception as exc:
                raise CliError(f"Failed to load target file {spec.module_or_path!r}: {exc}", exit_code=2) from exc

        cwd = os.getcwd()
        if "" not in sys.path and cwd not in sys.path:
            sys.path.insert(0, cwd)
        try:
            return importlib.import_module(spec.module_or_path)
        except Exception as exc:
            raise CliError(f"Failed to import target module {spec.module_or_path!r}: {exc}", exit_code=2) from exc

    @classmethod
    def _collect_nested_subcommands(cls, cmd_cls: type[BaseCommand], seen: set[type[Any]]) -> None:
        r"""Collect child command classes declared in `cmd_cls.subcommands` so module discovery avoids duplicating them."""
        raw_subs = cmd_cls.__dict__.get("subcommands") or ()
        for item in raw_subs:
            target_cls = item if isinstance(item, type) else type(item)
            if isinstance(item, type) and target_cls not in seen:
                seen.add(target_cls)
                if issubclass(target_cls, BaseCommand):
                    cls._collect_nested_subcommands(target_cls, seen)

    @classmethod
    def _find_embedded_cli(cls, obj: type[Any]) -> Cli | None:
        r"""Return an embedded public `Cli` class attribute (`CLI` or `cli`) on static namespace `obj`, if any."""
        for attr_name in ("CLI", "cli"):
            val = obj.__dict__.get(attr_name)
            if isinstance(val, Cli):
                return val
        for attr_name, val in obj.__dict__.items():
            if not attr_name.startswith("_") and isinstance(val, Cli):
                return val
        return None

    @classmethod
    def discover_targets(cls, module: types.ModuleType) -> list[CommandTarget]:
        r"""Find runnable public functions, commands, callable `@dataclass`es, and namespaces in `module`.

        Ignores imported symbols from other modules, private `_`-prefixed names, abstract
        classes, and child classes already nested inside another command's `subcommands`.

        Args:
            module (types.ModuleType): Loaded Python module to scan.

        Returns:
            list[CommandTarget]: Discovered top-level command targets in definition order.
        """
        mod_name = module.__name__
        nested_children: set[type[Any]] = set()
        for attr_name, obj in module.__dict__.items():
            if attr_name.startswith("_"):
                continue
            if isinstance(obj, type) and obj.__module__ == mod_name and issubclass(obj, BaseCommand):
                cls._collect_nested_subcommands(obj, nested_children)

        targets: list[CommandTarget] = []
        for attr_name, obj in module.__dict__.items():
            if attr_name.startswith("_"):
                continue
            if isinstance(obj, BaseCommand):
                targets.append(obj)
                continue
            if isinstance(obj, type):
                if obj.__module__ != mod_name or obj in nested_children:
                    continue
                if issubclass(obj, BaseCommand):
                    if not inspect.isabstract(obj):
                        targets.append(obj)
                    continue
                if dataclasses.is_dataclass(obj) and DocstringParser.has_custom_call(obj):
                    targets.append(obj)
                    continue
                if BaseCommand.is_static_namespace(obj):
                    targets.append(obj)
                    continue
                continue
            if callable(obj):
                unwrapped = inspect.unwrap(obj)
                if getattr(unwrapped, "__module__", None) == mod_name:
                    targets.append(obj)

        return targets

    @staticmethod
    def _upgrade_existing_cli(
        existing: Cli,
        *,
        prog: str | None = None,
        enable_agent_flags: bool = True,
        agent_mode: bool | None = None,
    ) -> Cli:
        r"""Ensure an existing `Cli` instance has agent flags enabled when run through `Runner`."""
        if enable_agent_flags and not existing.config.enable_agent_flags:
            existing.config = dataclasses.replace(existing.config, enable_agent_flags=True)
        if prog is not None:
            existing.prog = prog
        if agent_mode is not None:
            existing._agent_mode_override = agent_mode
        return existing

    @staticmethod
    def _default_module_prog(spec: TargetSpec) -> str:
        r"""Derive a clean default CLI program name from a file or module `TargetSpec`."""
        if spec.is_file:
            p = Path(spec.module_or_path)
            if p.name == "__init__.py":
                return p.resolve().parent.name or "cli"
            return p.stem or "cli"
        return spec.module_or_path.rsplit(".", 1)[-1] or "cli"

    @classmethod
    def build_cli(
        cls,
        target: str | TargetSpec,
        *,
        prog: str | None = None,
        enable_agent_flags: bool = True,
        agent_mode: bool | None = None,
    ) -> Cli:
        r"""Load `target` and build a ready-to-run [`Cli`][clio.cli.Cli] application for it.

        Supports functions, `async` functions, `@dataclass`es, `Class.method` targets,
        static namespace classes, existing `Cli` instances, and whole modules.

        Args:
            target (str | TargetSpec): Target string (`script.py[:symbol]` or `pkg.mod[:symbol]`) or `TargetSpec`.
            prog (str | None): Override the displayed program name.
            enable_agent_flags (bool): Enable `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill`.
            agent_mode (bool | None): Override `CLIO_AGENT` compact output mode detection.

        Returns:
            Cli: Configured CLI application wrapping the resolved target.

        Raises:
            CliError: If the file/module cannot be loaded or the symbol cannot be turned into a command.
            ParseError: If a requested `:symbol` name does not exist on the target module or class.
        """
        spec = TargetSpec.parse(target) if isinstance(target, str) else target
        module = cls.load_module(spec)

        if spec.symbol is not None:
            cur: Any = module
            parent_obj: Any = None
            last_part = ""
            traversed = spec.module_or_path
            for part in spec.symbol.split("."):
                parent_obj = cur
                last_part = part
                try:
                    cur = getattr(cur, part)
                except AttributeError as exc:
                    public_attrs = [name for name in dir(cur) if not name.startswith("_")]
                    raise ParseError(
                        f"Symbol {part!r} not found in {traversed!r}.",
                        suggestions=ScanPlan.fuzzy_suggest(part, public_attrs),
                        command_path=traversed,
                    ) from exc
                traversed = f"{traversed}:{part}" if traversed == spec.module_or_path else f"{traversed}.{part}"

            if isinstance(parent_obj, type):
                static_attr = inspect.getattr_static(parent_obj, last_part, None)
                if inspect.isfunction(static_attr):
                    method_cmd = Command.from_method(parent_obj, last_part)
                    return Cli(
                        prog=prog or method_cmd.name,
                        command=method_cmd,
                        catch_exceptions=(Exception,),
                        enable_agent_flags=enable_agent_flags,
                        agent_mode=agent_mode,
                    )

            if isinstance(cur, Cli):
                return cls._upgrade_existing_cli(
                    cur,
                    prog=prog,
                    enable_agent_flags=enable_agent_flags,
                    agent_mode=agent_mode,
                )

            if isinstance(cur, BaseCommand):
                return Cli(
                    prog=prog or cur.name or spec.symbol.rsplit(".", 1)[-1],
                    command=cur,
                    catch_exceptions=(Exception,),
                    enable_agent_flags=enable_agent_flags,
                    agent_mode=agent_mode,
                )

            if isinstance(cur, type):
                if issubclass(cur, Cli):
                    return cls._upgrade_existing_cli(
                        cur(),
                        prog=prog,
                        enable_agent_flags=enable_agent_flags,
                        agent_mode=agent_mode,
                    )
                if (embedded := cls._find_embedded_cli(cur)) is not None:
                    return cls._upgrade_existing_cli(
                        embedded,
                        prog=prog,
                        enable_agent_flags=enable_agent_flags,
                        agent_mode=agent_mode,
                    )
                if issubclass(cur, BaseCommand):
                    if inspect.isabstract(cur):
                        raise CliError(f"Target command class {cur.__name__!r} is abstract.", exit_code=2)
                    return Cli(
                        prog=prog,
                        command=cur,
                        catch_exceptions=(Exception,),
                        enable_agent_flags=enable_agent_flags,
                        agent_mode=agent_mode,
                    )
                if dataclasses.is_dataclass(cur):
                    dc_handler = None if DocstringParser.has_custom_call(cur) else cls._identity_handler
                    dc_cmd = Command.from_dataclass(cur, handler=dc_handler)
                    return Cli(
                        prog=prog or dc_cmd.name,
                        command=dc_cmd,
                        catch_exceptions=(Exception,),
                        enable_agent_flags=enable_agent_flags,
                        agent_mode=agent_mode,
                    )
                if BaseCommand.is_static_namespace(cur):
                    ns_group = CommandGroup.from_namespace(cur)
                    return Cli(
                        prog=prog or ns_group.name,
                        command=ns_group,
                        catch_exceptions=(Exception,),
                        enable_agent_flags=enable_agent_flags,
                        agent_mode=agent_mode,
                    )
                if DocstringParser.has_custom_call(cur):
                    try:
                        callable_inst = cur()
                    except TypeError as exc:
                        raise CliError(
                            f"Callable class {cur.__name__!r} requires constructor arguments; "
                            f"decorate it with @dataclass or target a specific method.",
                            exit_code=2,
                        ) from exc
                    fn_cmd = Command.from_function(callable_inst.__call__, name=cur.__name__.lower())
                    return Cli(
                        prog=prog or fn_cmd.name,
                        command=fn_cmd,
                        catch_exceptions=(Exception,),
                        enable_agent_flags=enable_agent_flags,
                        agent_mode=agent_mode,
                    )
                raise CliError(
                    f"Target class {cur.__name__!r} is not a Command, @dataclass, static namespace, or callable class.",
                    exit_code=2,
                )

            if callable(cur):
                fn_cmd = Command.from_function(cur)
                return Cli(
                    prog=prog or fn_cmd.name,
                    command=fn_cmd,
                    catch_exceptions=(Exception,),
                    enable_agent_flags=enable_agent_flags,
                    agent_mode=agent_mode,
                )

            raise CliError(
                f"Target '{spec.module_or_path}:{spec.symbol}' resolved to non-callable object {cur!r}.",
                exit_code=2,
            )

        cli_instances: dict[str, Cli] = {
            k: v for k, v in module.__dict__.items() if not k.startswith("_") and isinstance(v, Cli)
        }
        if cli_instances:
            chosen = cli_instances.get("cli") or cli_instances.get("app") or next(iter(cli_instances.values()))
            return cls._upgrade_existing_cli(
                chosen,
                prog=prog,
                enable_agent_flags=enable_agent_flags,
                agent_mode=agent_mode,
            )

        mod_name = module.__name__
        for attr_name, obj in module.__dict__.items():
            if not attr_name.startswith("_") and isinstance(obj, type) and obj.__module__ == mod_name:
                if (embedded := cls._find_embedded_cli(obj)) is not None:
                    return cls._upgrade_existing_cli(
                        embedded,
                        prog=prog,
                        enable_agent_flags=enable_agent_flags,
                        agent_mode=agent_mode,
                    )

        discovered = cls.discover_targets(module)
        if not discovered:
            raise CliError(
                f"No public functions, Commands, static namespaces, or callable @dataclasses found in {spec.module_or_path!r}.",
                exit_code=2,
            )

        mod_desc, _ = DocstringParser.parse_description(module)
        mod_sections = DocstringParser.parse_sections(module)
        return Cli(
            prog=prog or cls._default_module_prog(spec),
            description=mod_desc or None,
            commands=discovered,
            sections=mod_sections or None,
            catch_exceptions=(Exception,),
            enable_agent_flags=enable_agent_flags,
            agent_mode=agent_mode,
        )

    @classmethod
    def run(
        cls,
        target: str | TargetSpec,
        args: Sequence[str] | None = None,
        *,
        prog: str | None = None,
        enable_agent_flags: bool = True,
        agent_mode: bool | None = None,
    ) -> Any:
        r"""Build a [`Cli`][clio.cli.Cli] for `target` and run it synchronously with `args`.

        Args:
            target (str | TargetSpec): Target string (`script.py[:symbol]` or `pkg.mod[:symbol]`) or `TargetSpec`.
            args (Sequence[str] | None): CLI arguments to pass to the target command (defaults to `[]`).
            prog (str | None): Override the displayed program name.
            enable_agent_flags (bool): Enable `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill`.
            agent_mode (bool | None): Override `CLIO_AGENT` compact output mode detection.

        Returns:
            Any: Return value produced by executing the target command.
        """
        cli = cls.build_cli(
            target,
            prog=prog,
            enable_agent_flags=enable_agent_flags,
            agent_mode=agent_mode,
        )
        return cli.run([] if args is None else args)

    @classmethod
    async def run_async(
        cls,
        target: str | TargetSpec,
        args: Sequence[str] | None = None,
        *,
        prog: str | None = None,
        enable_agent_flags: bool = True,
        agent_mode: bool | None = None,
    ) -> Any:
        r"""Build a [`Cli`][clio.cli.Cli] for `target` and await it on the running event loop.

        Args:
            target (str | TargetSpec): Target string (`script.py[:symbol]` or `pkg.mod[:symbol]`) or `TargetSpec`.
            args (Sequence[str] | None): CLI arguments to pass to the target command (defaults to `[]`).
            prog (str | None): Override the displayed program name.
            enable_agent_flags (bool): Enable `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill`.
            agent_mode (bool | None): Override `CLIO_AGENT` compact output mode detection.

        Returns:
            Any: Return value produced by awaiting the target command.
        """
        cli = cls.build_cli(
            target,
            prog=prog,
            enable_agent_flags=enable_agent_flags,
            agent_mode=agent_mode,
        )
        return await cli.run_async([] if args is None else args)

    @classmethod
    def format_help(cls, formatter: HelpFormatter = HelpFormatter.DEFAULT) -> str:
        r"""Render the top-level `--help` screen for the `clio` target runner itself.

        Args:
            formatter (HelpFormatter): Help formatter used to lay out the output.

        Returns:
            str: Formatted help screen ending with a newline.
        """
        return formatter.format_help(
            "clio",
            description="Zero-edit agent-native CLI target runner for Python functions, classes, and modules.",
            examples=cls._EXAMPLES,
            scan_plan=cls._SCAN_PLAN,
            subcommands=(),
            has_version=True,
        )

    @classmethod
    def _emit_error(
        cls,
        err: CliError,
        *,
        command_label: str,
        json_requested: bool,
        formatter: HelpFormatter = HelpFormatter.DEFAULT,
    ) -> None:
        r"""Emit a runner-level loading or argument error respecting `--json` and `CLIO_AGENT=1`."""
        usage = Colors.strip_ansi(
            formatter.format_usage("clio", positionals=cls._POSITIONALS, has_options=True, has_subcommands=False)
        ).strip()
        suggestions = err.suggestions if isinstance(err, ParseError) else ()

        if json_requested:
            payload = AgentResult(
                ok=False,
                command=command_label,
                error=AgentErrorSpec(
                    message=str(err),
                    exit_code=err.exit_code,
                    usage=usage,
                    suggestions=suggestions,
                ),
            )
            StreamIO.write_json(payload)
            sys.exit(err.exit_code)

        if AgentResult.detect_agent_mode():
            agent_msg = f"{usage}\nclio: error: {err}"
            if suggestions:
                agent_msg += f"\ndid you mean: {', '.join(suggestions)}"
            StreamIO.write_err(agent_msg)
            sys.exit(err.exit_code)

        styled_usage = formatter.format_usage(
            "clio",
            positionals=cls._POSITIONALS,
            has_options=True,
            has_subcommands=False,
        ).rstrip("\n")
        hint_text = Colors.muted("Try 'clio --help' for help.")
        if formatter.should_box(agent_mode=False):
            panel = formatter.format_error_box(str(err), suggestions=suggestions)
            StreamIO.write_err(f"{styled_usage}\n{hint_text}\n\n{panel}")
            sys.exit(err.exit_code)

        err_msg = f"{styled_usage}\n{hint_text}\n\n{Colors.style('Error:', fg=Colors.RED, bold=True)} {err}"
        if suggestions:
            styled = ", ".join(Colors.style(s, fg=Colors.CYAN, bold=True) for s in suggestions)
            err_msg += f"\nDid you mean: {styled}?"
        StreamIO.write_err(err_msg)
        sys.exit(err.exit_code)

    @classmethod
    def main(cls, argv: Sequence[str] | None = None) -> None:
        r"""Run the `clio` console script (`clio <target> [args...]`) and print any returned value.

        Dictionaries and lists are printed as UTF-8 JSON; other non-`None` return values are
        formatted as plain text (unless `--json` already printed a structured envelope).

        Args:
            argv (Sequence[str] | None): Command-line arguments excluding the program name.
                Defaults to `sys.argv[1:]`.

        Examples:
            ```python
            from clio.runner import Runner

            Runner.main(["path/to/script.py:my_fn", "--dry-run", "--json"])
            ```
        """
        tokens = list(sys.argv[1:] if argv is None else argv)
        if not tokens:
            StreamIO.write(cls.format_help(), end=b"")
            return None

        first = tokens[0]
        if first in ("-h", "--help"):
            StreamIO.write(cls.format_help(), end=b"")
            sys.exit(0)

        if first in ("-v", "--version"):
            pkg_meta = PackageMeta.resolve("pyclio") or PackageMeta.resolve("clio")
            ver = (pkg_meta.version if pkg_meta is not None else "") or "0.0.0"
            StreamIO.write(f"clio {ver}")
            sys.exit(0)

        if first.startswith("-"):
            json_req = Cli.has_unquoted_json_flag(tokens, enabled=True)
            err = ParseError(
                f"unrecognized runner option {first!r} before TARGET",
                suggestions=ScanPlan.fuzzy_suggest(first.split("=", 1)[0], ("-h", "--help", "-v", "--version")),
                command_path="clio",
            )
            cls._emit_error(err, command_label="clio", json_requested=json_req)

        target_raw = first
        target_args = tokens[1:]
        json_req = Cli.has_unquoted_json_flag(target_args, enabled=True)

        try:
            cli = cls.build_cli(target_raw, enable_agent_flags=True)
        except CliError as err:
            cls._emit_error(err, command_label=target_raw, json_requested=json_req)
            raise AssertionError("unreachable") from err  # pragma: no cover

        try:
            result = cli.run(target_args)
            if result is not None and not isinstance(result, AgentResult):
                if isinstance(result, (dict, list)):
                    StreamIO.write_json(result)
                else:
                    serialized = AgentResult.serialize(result)
                    if isinstance(serialized, (dict, list)):
                        StreamIO.write_json(serialized)
                    else:
                        StreamIO.write(str(serialized))
        except BrokenPipeError:
            cli._exit_broken_pipe()
        return None
