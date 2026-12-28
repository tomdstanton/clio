# Changelog

All notable changes to `pyclio` (`clio`) will be documented in this file.

## [Unreleased]

## [0.0.5] - 2026-12-28

### Added

- **Callable `Cli.__call__`**: Invoke `cli(...)` directly (`cli()`, `cli([...])`, or `await cli([...])` inside a running `asyncio` event loop), with PEP 621 `[project.scripts]` return normalization when `args=None` so console entry points can target a `Cli` instance directly.
- **Zero-thread `Progress` bar & `Spinner(..., transient=True)`**: Added TTY-, `CLIO_AGENT=1`-, and `--json`-gated `Progress` / `ProgressConfig` (`cli.progress(...)`) with 20 Hz `perf_counter_ns` cadence throttling, automatic `unit="B"` byte scaling, ETA/rate formatting, outer `Spinner` pause/resume coordination, `Colors.for_stream(...)`, and lazy `Cli.msg(lambda: ...)`.
- **Binary UTF-8 `StreamIO` & terminal safety guards**: Upgraded `--json`, `--dry-run`, and `--schema` output to single-pass binary UTF-8 writes, added `Arg(block_tty="stdin" | "stdout")` and dynamic `Command.guard_tty(...)` checks, and added POSIX `SIGPIPE` (`141`) handling for piped commands.
- **Recursive `@dataclass` unpacking & class-native dispatch**: Added recursive `@dataclass` flattening with minimal auto-prefixing on collisions, `Dataclass | None` lazy hydration, `Arg(group=...)` inheritance, `Arg(parser=...)` custom parsers, static namespace groups (`CommandGroup.from_namespace`), and `:Cls.method` instance dispatch (`Command.from_method`).
- **First-class doc sections, benchmarks, & tutorials**: Added Google/NumPy prose section extraction (`Notes`, `Tips`, `Important`, `Warnings`, `Examples`, `See Also`, `References`), `pytest-benchmark` regression gating with interactive `xy` charts, and Roman-themed Zensical documentation with real-world Termynal examples and framework comparisons.

### Changed & Removed

- **Purged redundant execution and inspection APIs**: Removed `Cli.run`, `Cli.run_async`, `Command.run`, `Command.run_async`, `Runner.run_async`, `Cli.from_package`, `Cli.add_commands` (`Cli.add_command(*commands)` is now variadic), `Cli.__del__`, `BaseCommand.register_subcommands`, `DocstringSpec`, and `DataclassTree`.
- **Unified compilation and internal primitives**: Unified `DataclassBinding` in `clio.docstr`, made `CommandSpec.compile` single-pass, collapsed `DataclassCommand`/`FunctionCommand`/`BoundMethodCommand` into one `CompiledCommand`, added `Cli.__slots__`, defaulted `PackageMeta.emit(..., version="")`, and consolidated built-in flags on `ScanPlan`, interactive TTY detection on `StreamIO.is_interactive`, and error rendering on `HelpFormatter.emit_error`.
- **100% class-encapsulated architecture**: Enforced zero floating functions/globals, a `0`-byte `src/clio/__init__.py`, explicit submodule imports, and `ast-grep` + LOC budget checks via `just arch`.
