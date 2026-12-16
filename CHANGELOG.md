# Changelog

All notable changes to `pyclio` (`clio`) will be documented in this file.

## [Unreleased]

- Refactored `src/clio/` to a strict `100%` class-encapsulated acyclic DAG with a `0`-byte `__init__.py` and explicit submodule imports (`clio.cli`, `clio.arg`, `clio.command`, `clio.spinner`, `clio.runner`, etc.).
- Added full class-native dispatch: static namespace classes (`CommandGroup.from_namespace`), fused `@dataclass` + parameterized `__call__`, `:Cls.method` instance dispatch (`BoundMethodCommand` / `Command.from_method`), and `App.CLI` discovery in `@final class Runner`.
- Added `Arg(parser=...)` custom scalar parsers, smart `@dataclass` auto-flattening (`DocstringParser.is_flattenable_dataclass`), `@Spinner("...")` callable decorator syntax, and expanded `AgentResult.serialize()` protocol precedence (`numbers.Integral`/`Real`, `.to_dict()`, `bytes`/`memoryview`, `.tolist()`).
- Added Copier-aligned CI, `justfile`, `ast-grep` architecture enforcement (`sgconfig.yml`, `scripts/check_architecture.py`), standalone `benchmarks/bench_clio.py`, and Zensical `llms.txt` documentation build.
