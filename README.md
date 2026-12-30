<div align="center">
  <img alt="clio" src="https://raw.githubusercontent.com/tomdstanton/clio/main/docs/assets/logo.svg" width="557" height="150">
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

<a href="https://commons.wikimedia.org/wiki/File:Palestra_grande_di_pompei,_affreschi_di_Moregine,_primo_triclinio_,_IV_stile,_epoca_neroniana,_le_muse_03_clio.jpg" title="Clio (Moregine fresco, Pompeii), photo by Sailko, CC BY-SA 4.0"><img align="right" src="https://raw.githubusercontent.com/tomdstanton/clio/main/docs/assets/clio-fresco.jpg" alt="Clio" width="200"></a>

**clio** ([pyclio](https://pypi.org/project/pyclio/)) turns normal Python functions, [dataclasses](https://docs.python.org/3/library/dataclasses.html), and classes into fast, friendly command-line tools using the [type hints](https://docs.python.org/3/library/typing.html) and [docstrings](https://peps.python.org/pep-0257/) you already write, with **zero third-party dependencies**.

When you run a tool in your terminal, you get clear help boxes, helpful suggestions when you mistype an option, and built-in progress [spinners](https://tomdstanton.github.io/clio/reference/clio/spinner/#clio.spinner.Spinner). You can also run any existing Python function straight from the terminal without editing the file, and turn on optional flags like `--json` and `--dry-run` whenever a script or AI assistant needs structured output.

<br clear="right"/>

## Motivation

Building a command-line tool in Python usually forces an annoying choice:

- [argparse](https://docs.python.org/3/library/argparse.html) comes built into Python and starts quickly, yet makes you write repetitive setup code that duplicates your function's parameter names, types, default values, and help text by hand.
- Third-party libraries like [Click](https://click.palletsprojects.com/), [Typer](https://typer.tiangolo.com/), and [Cyclopts](https://cyclopts.readthedocs.io/) cut down that repetition, yet pull in extra packages (such as [Rich](https://rich.readthedocs.io/)) that add more dependencies to manage and slow down startup every time someone runs your tool.

Python 3.14 added fast, built-in [type-hint inspection](https://docs.python.org/3/library/annotationlib.html) to the [standard library](https://docs.python.org/3/library/index.html). clio builds directly on modern Python so you get clean, readable command-line tools with near-instant startup and nothing extra to install. See the [Comparisons](https://tomdstanton.github.io/clio/tutorials/comparisons/) tutorial for side-by-side examples with [argparse](https://docs.python.org/3/library/argparse.html), [Click](https://click.palletsprojects.com/), and [Typer](https://typer.tiangolo.com/).

## Installation

Requires **Python 3.14+**. Install from [PyPI](https://pypi.org/project/pyclio/) with [uv](https://docs.astral.sh/uv/) or [pip](https://pip.pypa.io/):

```bash
uv add pyclio
# or
pip install pyclio
```

> [!TIP]
> **Explicit submodule imports:** clio keeps `__init__.py` empty (0 bytes) on purpose, so importing one class never slows down startup by loading the rest of the library. Import classes directly from their defining module, such as [Cli](https://tomdstanton.github.io/clio/reference/clio/cli/#clio.cli.Cli) (`from clio.cli import Cli`), [Arg](https://tomdstanton.github.io/clio/reference/clio/arg/#clio.arg.Arg), [Command](https://tomdstanton.github.io/clio/reference/clio/command/#clio.command.Command), and [Spinner](https://tomdstanton.github.io/clio/reference/clio/spinner/#clio.spinner.Spinner).

## Basic Usage

### I. Turn a function into a command-line tool

Write a normal Python function with [type hints](https://docs.python.org/3/library/typing.html) and a [docstring](https://peps.python.org/pep-0257/), then pass it to [Cli](https://tomdstanton.github.io/clio/reference/clio/cli/#clio.cli.Cli):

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
    Cli(prog="greet", command=greet)()
```

<!-- termynal -->

```console
$ python greet.py Alice --times 2 --shout
HELLO, ALICE!
HELLO, ALICE!
$ python greet.py --help
usage: greet [options] NAME

Greet someone from the terminal.

╭─ Positional arguments ─────────────────────────────────────────────────╮
│ *  name  TEXT               Person to greet.                           │
╰────────────────────────────────────────────────────────────────────────╯
╭─ Options ──────────────────────────────────────────────────────────────╮
│    --times  INT             Number of times to repeat the greeting.    │
│                             [default: 1]                               │
│    --shout                  Print the greeting in uppercase.           │
│                             [default: False]                           │
╰────────────────────────────────────────────────────────────────────────╯
╭─ 🌎 Global options ────────────────────────────────────────────────────╮
│    --help     -h            Show this help message and exit            │
│    --verbose  -V            Enable verbose output/progress             │
╰────────────────────────────────────────────────────────────────────────╯
```

### II. Group subcommands and share settings with a dataclass

Organize larger tools into [Command](https://tomdstanton.github.io/clio/reference/clio/command/#clio.command.Command) subclasses, customize short flags with [Arg](https://tomdstanton.github.io/clio/reference/clio/arg/#clio.arg.Arg), and group reusable options inside a standard Python [dataclass](https://docs.python.org/3/library/dataclasses.html). Every field in the dataclass automatically becomes a command-line option:

```python
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated

from clio.arg import Arg
from clio.cli import Cli
from clio.command import Command


@dataclass(frozen=True, slots=True)
class TableOptions:
    """Shared settings for reading delimited text files.

    Args:
        delimiter: Character separating columns in each row.
        skip_header: Exclude the first line from the row count.
    """

    delimiter: Annotated[str, Arg(short="-d")] = ","
    skip_header: bool = False


class SummarizeCommand(Command):
    """Count rows and columns in a delimited text file."""

    name = "summarize"

    def __call__(self, path: Path, options: TableOptions) -> dict[str, int]:
        """Read a table file and print its dimensions.

        Args:
            path: Path to the input text file.
            options: Table formatting settings.
        """
        lines = path.read_text(encoding="utf-8").splitlines()
        columns = len(lines[0].split(options.delimiter)) if lines else 0
        rows = max(0, len(lines) - int(options.skip_header))
        print(f"{path.name}: {rows} rows, {columns} columns")
        return {"rows": rows, "columns": columns}


if __name__ == "__main__":
    Cli(prog="tabletool", version="0.1.0", commands=[SummarizeCommand], enable_agent_flags=True)()
```

<!-- termynal -->

```console
$ python tabletool.py summarize sales.csv -d ";" --skip-header
sales.csv: 128 rows, 5 columns
$ python tabletool.py summarize sales.csv --delmiter ";"
usage: tabletool summarize [options] PATH
Try 'tabletool summarize --help' for help.

╭─ Error ────────────────────────────────────────────────────────────────╮
│ unrecognized arguments: --delmiter                                     │
│ 💡 Did you mean '--delimiter'?                                         │
╰────────────────────────────────────────────────────────────────────────╯
```

### III. Run existing Python files, plus flags for scripts and AI tools

You can call any existing Python function, dataclass, or module straight from the terminal without even importing clio. When a script or AI assistant needs machine-readable output, clio also provides optional flags out of the box:

<!-- termynal -->

```console
# Run any Python function directly from a file or installed module
$ clio greet.py:greet Alice --times 2 --shout
HELLO, ALICE!
HELLO, ALICE!
# Check parsed arguments without running the command
$ python tabletool.py summarize sales.csv -d ";" --dry-run
{"ok":true,"command":"summarize","dry_run":true,"arguments":{"path":"sales.csv","options":{"delimiter":";","skip_header":false}},"messages":[],"error":null}
# Output structured JSON from the exact same command
$ python tabletool.py summarize sales.csv --json
{"ok":true,"command":"summarize","result":{"rows":128,"columns":5},"messages":[{"level":"stdout","text":"sales.csv: 128 rows, 5 columns"}],"error":null}
```

## Design

- **Nothing extra to install**: Uses only Python 3.14's [standard library](https://docs.python.org/3/library/index.html), so your tools stay light and never break when a third-party dependency updates.
- **Fast startup, even with many subcommands**: clio only reads the [type hints](https://docs.python.org/3/library/typing.html) and [docstrings](https://peps.python.org/pep-0257/) of the single subcommand you actually run, leaving unused subcommands untouched (see [Benchmarks](https://tomdstanton.github.io/clio/benchmarks/)).
- **Friendly for people and scripts alike**: One command definition gives people readable help boxes, typo hints, and animated [spinners](https://tomdstanton.github.io/clio/reference/clio/spinner/#clio.spinner.Spinner), while giving scripts and AI assistants `--json`, `--dry-run`, [JSON Schema](https://json-schema.org/) output (`--schema`), [Markdown](https://daringfireball.net/projects/markdown/) docs (`--help-md` and `--skill`), and concise errors when `CLIO_AGENT=1` is set.
- **Safe with pipes and files**: Writes consistent [UTF-8](https://en.wikipedia.org/wiki/UTF-8) text across operating systems, exits cleanly when output is piped into tools like `head`, and lets [Arg](https://tomdstanton.github.io/clio/reference/clio/arg/#clio.arg.Arg) prevent scripts from hanging on empty terminal input or printing raw binary data to your screen.

Browse the [online documentation](https://tomdstanton.github.io/clio/) for [Real-World Examples](https://tomdstanton.github.io/clio/tutorials/examples/), [Comparisons](https://tomdstanton.github.io/clio/tutorials/comparisons/), [Architecture](https://tomdstanton.github.io/clio/architecture/), [Benchmarks](https://tomdstanton.github.io/clio/benchmarks/), and the full Python API reference.

## Roadmap

clio's roadmap is **guided by user demand** through [GitHub Issues](https://github.com/tomdstanton/clio/issues), while keeping zero third-party dependencies and fast startup on Python 3.14+. Currently planned:

- **[Pydantic](https://docs.pydantic.dev/) model support**: Turn [BaseModel](https://docs.pydantic.dev/latest/concepts/models/) fields into command-line options automatically and convert returned models to [JSON](https://www.json.org/) when `--json` is used, without adding any runtime dependencies.

See [ROADMAP.md](https://github.com/tomdstanton/clio/blob/main/ROADMAP.md) for details, or open an issue to suggest what should be built next.
