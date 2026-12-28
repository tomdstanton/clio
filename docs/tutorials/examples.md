---
title: Real-World Examples
subtitle: Complete Everyday Command-Line Tools with Interactive Terminal Demos
description: Three complete, domain-general Python scripts showing subcommands, shared dataclass settings, progress bars, spinners, and running plain files with clio.
author: Tom Stanton
icon: lucide/terminal
---

# Real-World Examples

Each example on this page is a complete Python script you can save and run right away, paired with an interactive terminal replay showing clio's real output. Every Python block is executed automatically when this documentation is built.

## I. Inspecting and Filtering CSV Tables (`tabletool.py`)

When a tool has more than one subcommand, put shared options inside a standard Python [dataclass](https://docs.python.org/3/library/dataclasses.html) and pass it to each [Command][clio.command.Command]. Here, `TableOptions` automatically supplies `-d` / `--delimiter` and `--skip-header` to both `summarize` and `filter`, while [Arg][clio.arg.Arg] adds the short flag.

```python exec="on" source="above"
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


class FilterCommand(Command):
    """Keep rows containing a search term."""

    name = "filter"

    def __call__(self, path: Path, options: TableOptions, *, contains: str) -> dict[str, object]:
        """Print rows matching a case-insensitive substring.

        Args:
            path: Path to the input text file.
            options: Table formatting settings.
            contains: Substring to match in each row.
        """
        lines = path.read_text(encoding="utf-8").splitlines()
        body = lines[1:] if options.skip_header and lines else lines
        needle = contains.lower()
        matches = [row for row in body if needle in row.lower()]
        for row in matches:
            print(row)
        return {"matched": len(matches), "contains": contains}


if __name__ == "__main__":
    Cli(
        prog="tabletool",
        version="0.1.0",
        description="Inspect and filter delimited text tables.",
        commands=[SummarizeCommand, FilterCommand],
        enable_agent_flags=True,
    ).run()

import sys as _sys, tempfile as _tf  # markdown-exec: hide
_sys.modules[__name__].__dict__.update(globals())  # markdown-exec: hide
_printed: list[str] = []  # markdown-exec: hide
print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
with _tf.TemporaryDirectory() as _tmp:  # markdown-exec: hide
    _csv = Path(_tmp) / "sales.csv"  # markdown-exec: hide
    _csv.write_text("id,status,amount\n1,Paid,45\n2,Pending,19\n3,Paid,80\n", encoding="utf-8")  # markdown-exec: hide
    _cli = Cli(prog="tabletool", version="0.1.0", commands=[SummarizeCommand, FilterCommand], enable_agent_flags=True)  # markdown-exec: hide
    assert _cli.run(["summarize", str(_csv), "--skip-header"]) == {"rows": 3, "columns": 3}  # markdown-exec: hide
    assert _cli.run(["filter", str(_csv), "--contains", "Paid", "--skip-header"]) == {"matched": 2, "contains": "Paid"}  # markdown-exec: hide
assert _printed == ["sales.csv: 3 rows, 3 columns", "1,Paid,45", "3,Paid,80"]  # markdown-exec: hide
```

Watch how clio frames `--help` cleanly, runs both subcommands, and catches a mistyped flag (`--delmiter`) with a helpful suggestion:

<!-- termynal -->

```console
$ python tabletool.py --help
usage: tabletool [options] [subcommand]

Inspect and filter delimited text tables.

╭─ 💬 Commands ──────────────────────────────────────────────────────────╮
│ summarize                   Count rows and columns in a delimited text │
│                             file.                                      │
│ filter                      Keep rows containing a search term.        │
╰────────────────────────────────────────────────────────────────────────╯
╭─ 🌎 Global options ────────────────────────────────────────────────────╮
│    --help     -h            Show this help message and exit            │
│    --verbose  -V            Enable verbose output/progress             │
│    --version  -v            Show program's version number and exit     │
╰────────────────────────────────────────────────────────────────────────╯
╭─ 🤖 Agent options ─────────────────────────────────────────────────────╮
│    --json                   Emit structured JSON execution envelope    │
│    --dry-run                Validate arguments and inspect resolved    │
│                             CallPlan without executing                 │
│    --schema                 Print JSON Schema specification and exit   │
│    --help-md                Print Markdown reference documentation and │
│                             exit                                       │
│    --skill                  Print Agent SKILL.md specification and     │
│                             exit                                       │
╰────────────────────────────────────────────────────────────────────────╯
$ python tabletool.py summarize sales.csv --skip-header
sales.csv: 128 rows, 5 columns
$ python tabletool.py filter sales.csv --contains Paid --skip-header
104,Paid,240.00,2026-12-10,North
107,Paid,185.50,2026-12-12,West
$ python tabletool.py summarize sales.csv --delmiter ";"
usage: tabletool summarize [options] PATH
Try 'tabletool summarize --help' for help.

╭─ Error ────────────────────────────────────────────────────────────────╮
│ unrecognized arguments: --delmiter                                     │
│ 💡 Did you mean '--delimiter'?                                         │
╰────────────────────────────────────────────────────────────────────────╯
```

## II. Archiving Files with a Progress Bar and Spinner (`archiver.py`)

For longer jobs like packing folders or downloading files, combine [Spinner][clio.spinner.Spinner], [Progress][clio.progress.Progress], and lazy [Cli.msg][clio.cli.Cli.msg] calls. Passing `enabled=self.cli.verbose` turns the byte progress bar on only when `-V` is passed (leaving zero callback overhead otherwise), while `transient=self.cli.verbose` erases the outer spinner cleanly once verbose progress lines take over.

```python exec="on" source="above"
import tarfile
from pathlib import Path
from typing import Annotated

from clio.arg import Arg
from clio.cli import Cli
from clio.command import Command


class BundleCommand(Command):
    """Pack a folder of files into a compressed .tar.gz archive."""

    name = "bundle"

    def __call__(
        self,
        source: Path,
        *,
        output: Annotated[Path, Arg(short="-o")] = Path("archive.tar.gz"),
    ) -> dict[str, object]:
        """Archive every file inside source into output.

        Args:
            source: Folder containing files to pack.
            output: Destination .tar.gz archive path.
        """
        assert self.cli is not None
        files = sorted(p for p in source.rglob("*") if p.is_file())
        total_bytes = sum(p.stat().st_size for p in files)

        with self.cli.spinner("Creating archive", transient=self.cli.verbose) as sp:
            with self.cli.progress("Packing files", total=total_bytes, unit="B", enabled=self.cli.verbose) as bar:
                with tarfile.open(output, "w:gz") as tar:
                    for path in files:
                        rel = path.relative_to(source)
                        tar.add(path, arcname=str(rel))
                        size = path.stat().st_size
                        bar.update(advance=size)
                        self.cli.msg(lambda r=rel, s=size: f"  added {r} ({s:,} B)")
            sp.succeed(f"Packed {len(files)} files into {output.name}")

        return {"archive": str(output), "files": len(files), "bytes": total_bytes}


if __name__ == "__main__":
    Cli(prog="archiver", commands=[BundleCommand], enable_agent_flags=True).run()

import io as _io, sys as _sys, tempfile as _tf  # markdown-exec: hide
with _tf.TemporaryDirectory() as _tmp:  # markdown-exec: hide
    _src = Path(_tmp) / "reports"  # markdown-exec: hide
    _src.mkdir()  # markdown-exec: hide
    (_src / "q1.csv").write_text("a,b\n1,2\n", encoding="utf-8")  # markdown-exec: hide
    (_src / "q2.csv").write_text("a,b\n3,4\n", encoding="utf-8")  # markdown-exec: hide
    _out = Path(_tmp) / "reports.tar.gz"  # markdown-exec: hide
    _old_err = _sys.stderr  # markdown-exec: hide
    try:  # markdown-exec: hide
        _sys.stderr = _io.StringIO()  # markdown-exec: hide
        _res = Cli(prog="archiver", commands=[BundleCommand], agent_mode=False).run(["bundle", str(_src), "-o", str(_out)])  # markdown-exec: hide
    finally:  # markdown-exec: hide
        _sys.stderr = _old_err  # markdown-exec: hide
    assert _out.is_file() and _res["files"] == 2 and _res["bytes"] == 16  # markdown-exec: hide
```

In default mode, the spinner prints one concise completion line; with `-V`, the progress bar animates across bytes and clears itself cleanly as verbose file lines appear:

<!-- termynal -->

```console
# Default run: compact spinner with elapsed timing
$ python archiver.py bundle reports/ -o reports.tar.gz
✔ Packed 12 files into reports.tar.gz (0.14s)
# Verbose run (-V): live byte progress bar and per-file details
$ python archiver.py -V bundle reports/ -o reports.tar.gz
  added q1_summary.csv (148,210 B)
  added q2_summary.csv (162,400 B)
  added q3_summary.csv (159,880 B)
---> 100%
  added q4_summary.csv (171,920 B)
```

## III. Running Plain Python Scripts and `--json` Automation (`stats.py`)

Sometimes you have a normal Python helper file with zero command-line code and you do not want to modify it at all. clio's built-in [Runner][clio.runner.Runner] reads the function's [type hints](https://docs.python.org/3/library/typing.html) and [docstring](https://peps.python.org/pep-0257/) directly from the file and exposes `--dry-run`, `--json`, and `--schema` automatically.

```python exec="on" source="above"
def describe(numbers: list[float], *, precision: int = 2) -> dict[str, float]:
    """Compute basic summary statistics for a sequence of numbers.

    Args:
        numbers: One or more numeric values to summarize.
        precision: Decimal places to keep in the rounded output.
    """
    mean = sum(numbers) / len(numbers)
    result = {
        "count": float(len(numbers)),
        "mean": round(mean, precision),
        "min": round(min(numbers), precision),
        "max": round(max(numbers), precision),
    }
    print(f"count={len(numbers)} mean={result['mean']} min={result['min']} max={result['max']}")
    return result

import io as _io, json as _json, sys as _sys  # markdown-exec: hide
from clio.cli import Cli as _Cli  # markdown-exec: hide
_printed: list[str] = []  # markdown-exec: hide
print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
_cli = _Cli(prog="stats.py:describe", command=describe, enable_agent_flags=True)  # markdown-exec: hide
assert _cli.run(["12.5", "18.0", "22.4", "19.1", "--precision", "1"]) == {"count": 4.0, "mean": 18.0, "min": 12.5, "max": 22.4}  # markdown-exec: hide
_raw = _io.BytesIO()  # markdown-exec: hide
_old_out = _sys.stdout  # markdown-exec: hide
try:  # markdown-exec: hide
    _sys.stdout = _io.TextIOWrapper(_raw, encoding="utf-8")  # markdown-exec: hide
    _cli.run(["12.5", "18.0", "22.4", "19.1", "--json"])  # markdown-exec: hide
    _sys.stdout.flush()  # markdown-exec: hide
    _payload = _json.loads(_raw.getvalue())  # markdown-exec: hide
finally:  # markdown-exec: hide
    _sys.stdout = _old_out  # markdown-exec: hide
assert _payload["ok"] is True and _payload["result"]["mean"] == 18.0  # markdown-exec: hide
```

Call `describe` straight from the terminal without touching `stats.py`:

<!-- termynal -->

```console
# Run the plain function directly from its file path
$ clio stats.py:describe 12.5 18.0 22.4 19.1 --precision 1
count=4 mean=18.0 min=12.5 max=22.4
# Validate and inspect parsed arguments without executing
$ clio stats.py:describe 12.5 18.0 --dry-run
{"ok":true,"command":"describe","dry_run":true,"arguments":{"numbers":[12.5,18.0],"precision":2},"messages":[],"error":null}
# Emit structured JSON for shell pipelines or AI tools
$ clio stats.py:describe 12.5 18.0 22.4 19.1 --json
{"ok":true,"command":"describe","result":{"count":4.0,"mean":18.0,"min":12.5,"max":22.4},"messages":[{"level":"stdout","text":"count=4 mean=18.0 min=12.5 max=22.4"}],"error":null}
```
