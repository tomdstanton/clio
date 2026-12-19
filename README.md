<div align="center">
  <h1>clio</h1>
  <p><b>Fast, lightweight, agent-native CLI framework for modern Python</b></p>
  <p>
    <a href="https://github.com/tomdstanton/clio/actions/workflows/ci.yml"><img
    src="https://img.shields.io/github/actions/workflow/status/tomdstanton/clio/ci.yml?label=CI" alt="CI"></a>
    <a href="https://pypi.org/project/pyclio/"><img src="https://img.shields.io/pypi/v/pyclio" alt="PyPI"></a>
    <a href="https://pypi.org/project/pyclio/"><img src="https://img.shields.io/pypi/pyversions/pyclio" alt="Python 3.14+"></a>
    <a href="https://tomdstanton.github.io/clio/"><img src="https://img.shields.io/badge/docs-online-blue" alt="Docs"></a>
    <a href="https://github.com/tomdstanton/clio/blob/main/LICENSE"><img
    src="https://img.shields.io/badge/license-GPL--3.0-blue" alt="License: GPL-3.0"></a>
  </p>
</div>

---

<img align="right" src="https://upload.wikimedia.org/wikipedia/commons/a/a2/Palestra_grande_di_pompei%2C_affreschi_di_Moregine%2C_primo_triclinio_%2C_IV_stile%2C_epoca_neroniana%2C_le_muse_03_clio.jpg" alt="Clio" width="200">

**clio** (`pyclio`) turns ordinary Python functions, dataclasses, and classes into fast, polished command-line tools using the type hints and docstrings you already write, with **zero third-party runtime dependencies**.

A single command definition serves both people and automation. Interactive terminals get clean help panels, typo suggestions, and progress spinners; scripts and AI coding agents get structured `--json` output, `--dry-run` argument validation, `--schema` JSON Schemas, and Markdown / `SKILL.md` docs out of the box. You can also run any existing Python function directly from the terminal with the built-in `clio` runner, no boilerplate or file edits required.

<br clear="right"/>

## Motivation

Building a command-line interface in Python has long meant choosing between two frustrations:

- **`argparse`** ships with Python and starts fast, but requires repetitive boilerplate that duplicates your function signatures, types, defaults, and help text.
- **Type-driven frameworks** like `click`, `typer`, and `cyclopts` eliminate that boilerplate, but pull in large third-party dependency trees (`click`, `rich`, `attrs`, and more) that bloat environments and add noticeable cold-startup lag on every command invocation.

Python 3.14 finally introduced built-in deferred type-hint inspection in the standard library. `clio` builds directly on modern Python so you get concise, type-safe CLIs, along with first-class structured output for automation and AI agents, with zero runtime dependencies and near-instant startup.

## Installation

Requires **Python 3.14+**:

```bash
uv add pyclio
# or
pip install pyclio
```

`clio` keeps its top-level package empty (`__init__.py` is `0` bytes), so import symbols directly from their defining submodule (`from clio.cli import Cli`, `from clio.arg import Arg`, `from clio.command import Command`, `from clio.spinner import Spinner`).

## Basic Usage

### 1. Turn a plain typed function into a CLI

Write a normal Python function with type hints and a docstring, then hand it to `Cli`:

```python
from clio.cli import Cli


def greet(name: str, *, times: int = 1, shout: bool = False) -> None:
    """Greet someone from the terminal.

    Args:
        name: Person to greet.
        times: Number of times to repeat the greeting.
        shout: Print the greeting in uppercase.
    """
    message = f"Hello, {name}!"
    if shout:
        message = message.upper()
    for _ in range(times):
        print(message)


if __name__ == "__main__":
    Cli(prog="greet", command=greet).run()
```

```bash
python greet.py Alice --times 2 --shout
python greet.py --help
```

### 2. Subcommands, `@dataclass` configs, and `Arg` options

Group related commands with `Command` subclasses, add short flags or environment-variable defaults with `Arg(...)`, and pass `@dataclass` configs whose fields automatically unpack into CLI options:

```python
from dataclasses import dataclass
from typing import Annotated

from clio.arg import Arg
from clio.cli import Cli
from clio.command import Command


@dataclass(frozen=True, slots=True)
class ServerConfig:
    """HTTP server settings."""

    host: str = "127.0.0.1"
    port: Annotated[int, Arg(short="-p", env="PORT")] = 8080


class ServeCommand(Command):
    """Start the web server."""

    name = "serve"

    def __call__(self, config: ServerConfig, *, workers: Annotated[int, Arg(short="-w")] = 4) -> dict[str, object]:
        print(f"Listening on http://{config.host}:{config.port} ({workers} workers)")
        return {"host": config.host, "port": config.port, "workers": workers}


if __name__ == "__main__":
    Cli(prog="webctl", version="0.1.0", commands=[ServeCommand], enable_agent_flags=True).run()
```

```bash
python webctl.py serve --host 0.0.0.0 -p 9000 -w 8
```

### 3. Zero-edit `clio` runner and AI agent flags

Run any existing Python script, function, dataclass, or module directly from the terminal without importing `clio`, and use built-in flags whenever scripts or AI agents need structured output:

```bash
# Call any Python function directly from a file or installed module
clio greet.py:greet Alice --times 2 --shout

# Validate and inspect parsed arguments without side effects
clio webctl.py serve -p 9000 --dry-run

# Emit compact UTF-8 JSON envelopes, JSON Schemas, or Markdown/SKILL.md docs
clio webctl.py serve -p 9000 --json
clio webctl.py --schema
clio webctl.py --skill > SKILL.md
```

## Design

- **Zero runtime dependencies**: Built strictly on Python 3.14+'s standard library, nothing extra to install, version-pin, or import at startup.
- **Lazy subcommand inspection**: Routing to a subcommand only evaluates the type hints and docstrings of the command you actually invoked, so large multi-command CLIs stay fast.
- **Humans and AI agents from one definition**: Interactive terminals get readable boxed help, typo suggestions, and animated spinners; automated workflows get `--json`, `--dry-run`, `--schema`, `--help-md`, `--skill`, and compact `CLIO_AGENT=1` errors without maintaining separate interfaces.
- **Binary-first UTF-8 and safe UNIX pipes**: Writes raw UTF-8 bytes directly to output streams (avoiding platform locale encoding quirks) and supports declarative `Arg(block_tty=...)` guards so `-` pipes don't hang waiting on a terminal keyboard or dump binary data onto a live terminal.
- **Explicit submodule imports**: `clio/__init__.py` is intentionally empty (`0` bytes), keeping imports explicit and avoiding unnecessary work on startup.

See the [online documentation](https://tomdstanton.github.io/clio/) for architecture details, benchmarks, and the full Python API reference.

## Roadmap

`clio`'s roadmap is **guided by user demand** via [GitHub Issues](https://github.com/tomdstanton/clio/issues), while preserving zero third-party runtime dependencies and fast Python 3.14+ startup. Currently planned:

- **Pydantic `BaseModel` compatibility** ,  zero-dependency recursive flag unpacking and automatic `--json` serialization for Pydantic models.

See [ROADMAP.md](https://github.com/tomdstanton/clio/blob/main/ROADMAP.md) for details or open an issue to suggest what should be built next.
