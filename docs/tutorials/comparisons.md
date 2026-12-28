---
title: Comparisons
subtitle: Side-by-Side Examples with argparse, Click, and Typer
description: Plain-English examples comparing clio with argparse, Click, and Typer across everyday command-line tasks, plus an honest guide on when to choose each library.
author: Tom Stanton
icon: lucide/scale
---

# Comparisons

Python has several well-known libraries for turning scripts into command-line tools. This page puts clio side by side with [argparse](https://docs.python.org/3/library/argparse.html), [Click](https://click.palletsprojects.com/), and [Typer](https://typer.tiangolo.com/) across five everyday tasks, so you can see how the code looks in each library and decide which one fits your project best.

All clio and [argparse](https://docs.python.org/3/library/argparse.html) examples below are executed automatically when this documentation is built.

## At a Glance

| Feature | clio | [argparse](https://docs.python.org/3/library/argparse.html) | [Click](https://click.palletsprojects.com/) | [Typer](https://typer.tiangolo.com/) |
| :--- | :--- | :--- | :--- | :--- |
| **Python version** | **3.14+** | Built into Python | 3.10+ | 3.8+ |
| **Extra packages installed** | **0** ([standard library](https://docs.python.org/3/library/index.html) only) | **0** ([standard library](https://docs.python.org/3/library/index.html) only) | `click` | `typer`, `click`, `rich`, `shellingham`, `typing-extensions` |
| **Where flags & types come from** | Normal function [type hints](https://docs.python.org/3/library/typing.html) and [dataclasses](https://docs.python.org/3/library/dataclasses.html) | Manual `add_argument(...)` calls | Explicit `@click.option(...)` decorators | Function [type hints](https://docs.python.org/3/library/typing.html) plus `typer.Option(...)` |
| **Where `--help` text comes from** | Your existing [docstrings](https://peps.python.org/pep-0257/) (`Args:`) | `help="..."` on every `add_argument` | `help="..."` on every decorator | `help="..."` inside `typer.Option(...)` |
| **`Literal["csv", "json"]` choices** | **Built in** | Manual `choices=(...)` | Manual `click.Choice([...])` | Not supported (requires an [Enum](https://docs.python.org/3/library/enum.html) class) |
| **Shared `@dataclass` option groups** | **Built in** (fields become flags automatically) | Manual helper functions | Custom decorator stacks | Not supported natively |
| **Progress spinners & boxed help** | **Built in** ([Spinner][clio.spinner.Spinner]) | Manual or external package | External package (such as [Rich](https://rich.readthedocs.io/)) | Boxed help via [Rich](https://rich.readthedocs.io/); spinners manual |
| **Run an unedited `.py` file** | **Built in** (`clio script.py:fn`) | Not built in | Not built in | Separate `typer-cli` package |
| **Built-in `--json`, `--dry-run`, and `--schema`** | **Built in** (`enable_agent_flags=True`) | Manual | Manual | Manual |

For startup and parsing timings, see [Performance Benchmarks](../benchmarks.md).

## I. A Single Function and `--help` from Docstrings

Suppose you already wrote a plain Python function with [type hints](https://docs.python.org/3/library/typing.html) and a [docstring](https://peps.python.org/pep-0257/). With clio, you pass that function straight to [Cli][clio.cli.Cli] without repeating parameter names, types, default values, or help descriptions anywhere else.

=== ":lucide-terminal: clio"

    ```python exec="on" source="above"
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

    _printed: list[str] = []  # markdown-exec: hide
    print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
    Cli(prog="greet", command=greet).run(["Alice", "--times", "2", "--shout"])  # markdown-exec: hide
    assert _printed == ["HELLO, ALICE!", "HELLO, ALICE!"]  # markdown-exec: hide
    ```

=== ":lucide-library: argparse"

    ```python exec="on" source="above"
    import argparse


    def greet(name: str, *, times: int = 1, shout: bool = False) -> None:
        message = f"Hello, {name}!"
        if shout:
            message = message.upper()
        for _ in range(times):
            print(message)


    def main(argv: list[str] | None = None) -> None:
        parser = argparse.ArgumentParser(prog="greet", description="Greet someone from the terminal.")
        parser.add_argument("name", help="Person to greet.")
        parser.add_argument("--times", type=int, default=1, help="Number of times to repeat the greeting.")
        parser.add_argument("--shout", action="store_true", help="Print the greeting in uppercase.")
        args = parser.parse_args(argv)
        greet(args.name, times=args.times, shout=args.shout)


    if __name__ == "__main__":
        main()

    _printed: list[str] = []  # markdown-exec: hide
    print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
    main(["Alice", "--times", "2", "--shout"])  # markdown-exec: hide
    assert _printed == ["HELLO, ALICE!", "HELLO, ALICE!"]  # markdown-exec: hide
    ```

=== ":lucide-mouse-pointer-click: Click"

    ```python
    import click


    @click.command()
    @click.argument("name")
    @click.option("--times", default=1, show_default=True, help="Number of times to repeat the greeting.")
    @click.option("--shout", is_flag=True, help="Print the greeting in uppercase.")
    def greet(name: str, times: int, shout: bool) -> None:
        """Greet someone from the terminal."""
        message = f"Hello, {name}!"
        if shout:
            message = message.upper()
        for _ in range(times):
            click.echo(message)


    if __name__ == "__main__":
        greet()
    ```

=== ":lucide-keyboard: Typer"

    ```python
    from typing import Annotated

    import typer


    def greet(
        name: Annotated[str, typer.Argument(help="Person to greet.")],
        times: Annotated[int, typer.Option(help="Number of times to repeat the greeting.")] = 1,
        shout: Annotated[bool, typer.Option("--shout", help="Print the greeting in uppercase.")] = False,
    ) -> None:
        """Greet someone from the terminal."""
        message = f"Hello, {name}!"
        if shout:
            message = message.upper()
        for _ in range(times):
            print(message)


    if __name__ == "__main__":
        typer.run(greet)
    ```

Notice how [argparse](https://docs.python.org/3/library/argparse.html) and [Click](https://click.palletsprojects.com/) make you declare each parameter twice (once in the parser or decorators, and again in the function signature), while [Typer](https://typer.tiangolo.com/) puts help text inside `Annotated[..., typer.Option(...)]` wrappers instead of reading your docstring.

## II. File Paths, Fixed Choices, and Lists

Everyday scripts often accept one or more file [Path](https://docs.python.org/3/library/pathlib.html#pathlib.Path) values and restrict an option to a small set of allowed strings. clio reads standard Python [Literal](https://docs.python.org/3/library/typing.html#typing.Literal), [Enum](https://docs.python.org/3/library/enum.html), `list[Path]`, and [Arg][clio.arg.Arg] short-flag metadata directly.

[Typer](https://typer.tiangolo.com/) does not support [Literal](https://docs.python.org/3/library/typing.html#typing.Literal) types directly, so you have to create a separate [Enum](https://docs.python.org/3/library/enum.html) subclass for fixed string choices.

=== ":lucide-terminal: clio"

    ```python exec="on" source="above"
    from pathlib import Path
    from typing import Annotated, Literal

    from clio.arg import Arg
    from clio.cli import Cli


    def export_rows(
        inputs: list[Path],
        *,
        fmt: Annotated[Literal["csv", "tsv", "json"], Arg(short="-f")] = "csv",
        limit: int = 100,
    ) -> dict[str, object]:
        """Export rows from one or more input files.

        Args:
            inputs: One or more files to process.
            fmt: Output file format.
            limit: Maximum number of rows to keep.
        """
        names = [path.name for path in inputs]
        print(f"Exporting {len(names)} files as {fmt} (limit={limit})")
        return {"files": names, "fmt": fmt, "limit": limit}


    if __name__ == "__main__":
        Cli(prog="exporter", command=export_rows).run()

    _printed: list[str] = []  # markdown-exec: hide
    print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
    _res = Cli(prog="exporter", command=export_rows).run(["a.txt", "b.txt", "-f", "tsv", "--limit", "50"])  # markdown-exec: hide
    assert _res == {"files": ["a.txt", "b.txt"], "fmt": "tsv", "limit": 50}  # markdown-exec: hide
    assert _printed == ["Exporting 2 files as tsv (limit=50)"]  # markdown-exec: hide
    ```

=== ":lucide-library: argparse"

    ```python exec="on" source="above"
    import argparse
    from pathlib import Path


    def export_rows(inputs: list[Path], *, fmt: str = "csv", limit: int = 100) -> dict[str, object]:
        names = [path.name for path in inputs]
        print(f"Exporting {len(names)} files as {fmt} (limit={limit})")
        return {"files": names, "fmt": fmt, "limit": limit}


    def main(argv: list[str] | None = None) -> dict[str, object]:
        parser = argparse.ArgumentParser(prog="exporter", description="Export rows from one or more input files.")
        parser.add_argument("inputs", nargs="+", type=Path, help="One or more files to process.")
        parser.add_argument("-f", "--fmt", choices=("csv", "tsv", "json"), default="csv", help="Output file format.")
        parser.add_argument("--limit", type=int, default=100, help="Maximum number of rows to keep.")
        args = parser.parse_args(argv)
        return export_rows(args.inputs, fmt=args.fmt, limit=args.limit)


    if __name__ == "__main__":
        main()

    _printed: list[str] = []  # markdown-exec: hide
    print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
    _res = main(["a.txt", "b.txt", "-f", "tsv", "--limit", "50"])  # markdown-exec: hide
    assert _res == {"files": ["a.txt", "b.txt"], "fmt": "tsv", "limit": 50}  # markdown-exec: hide
    assert _printed == ["Exporting 2 files as tsv (limit=50)"]  # markdown-exec: hide
    ```

=== ":lucide-mouse-pointer-click: Click"

    ```python
    from pathlib import Path

    import click


    @click.command()
    @click.argument("inputs", nargs=-1, required=True, type=click.Path(path_type=Path))
    @click.option(
        "-f",
        "--fmt",
        type=click.Choice(["csv", "tsv", "json"]),
        default="csv",
        show_default=True,
        help="Output file format.",
    )
    @click.option("--limit", default=100, show_default=True, help="Maximum number of rows to keep.")
    def export_rows(inputs: tuple[Path, ...], fmt: str, limit: int) -> None:
        """Export rows from one or more input files."""
        click.echo(f"Exporting {len(inputs)} files as {fmt} (limit={limit})")


    if __name__ == "__main__":
        export_rows()
    ```

=== ":lucide-keyboard: Typer"

    ```python
    from enum import Enum
    from pathlib import Path
    from typing import Annotated

    import typer


    class OutputFormat(str, Enum):
        CSV = "csv"
        TSV = "tsv"
        JSON = "json"


    def export_rows(
        inputs: Annotated[list[Path], typer.Argument(help="One or more files to process.")],
        fmt: Annotated[OutputFormat, typer.Option("-f", "--fmt", help="Output file format.")] = OutputFormat.CSV,
        limit: Annotated[int, typer.Option(help="Maximum number of rows to keep.")] = 100,
    ) -> None:
        """Export rows from one or more input files."""
        print(f"Exporting {len(inputs)} files as {fmt.value} (limit={limit})")


    if __name__ == "__main__":
        typer.run(export_rows)
    ```

## III. Grouping Subcommands

As a script grows into a multi-command tool (like `git add` and `git status`), you group related actions under subcommands. In clio, each [Command][clio.command.Command] subclass is inspected only when the user actually runs that subcommand, so adding dozens of subcommands does not slow down startup.

=== ":lucide-terminal: clio"

    ```python exec="on" source="above"
    from clio.cli import Cli
    from clio.command import Command


    class AddCommand(Command):
        """Save a new note."""

        name = "add"

        def __call__(self, text: str, *, tag: str = "general") -> None:
            """Add a note with an optional tag.

            Args:
                text: Note message to store.
                tag: Category label for the note.
            """
            print(f"[{tag}] {text}")


    class ListCommand(Command):
        """Show saved notes."""

        name = "list"

        def __call__(self, *, limit: int = 10) -> None:
            """List recent notes.

            Args:
                limit: Maximum number of notes to display.
            """
            print(f"Showing up to {limit} notes")


    if __name__ == "__main__":
        Cli(prog="notes", commands=[AddCommand, ListCommand]).run()

    _printed: list[str] = []  # markdown-exec: hide
    print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
    _app = Cli(prog="notes", commands=[AddCommand, ListCommand])  # markdown-exec: hide
    _app.run(["add", "Buy milk", "--tag", "home"])  # markdown-exec: hide
    _app.run(["list", "--limit", "5"])  # markdown-exec: hide
    assert _printed == ["[home] Buy milk", "Showing up to 5 notes"]  # markdown-exec: hide
    ```

=== ":lucide-library: argparse"

    ```python exec="on" source="above"
    import argparse


    def handle_add(args: argparse.Namespace) -> None:
        print(f"[{args.tag}] {args.text}")


    def handle_list(args: argparse.Namespace) -> None:
        print(f"Showing up to {args.limit} notes")


    def main(argv: list[str] | None = None) -> None:
        parser = argparse.ArgumentParser(prog="notes", description="Manage quick notes.")
        subparsers = parser.add_subparsers(dest="command", required=True)

        add_parser = subparsers.add_parser("add", help="Save a new note.")
        add_parser.add_argument("text", help="Note message to store.")
        add_parser.add_argument("--tag", default="general", help="Category label for the note.")
        add_parser.set_defaults(func=handle_add)

        list_parser = subparsers.add_parser("list", help="Show saved notes.")
        list_parser.add_argument("--limit", type=int, default=10, help="Maximum number of notes to display.")
        list_parser.set_defaults(func=handle_list)

        args = parser.parse_args(argv)
        args.func(args)


    if __name__ == "__main__":
        main()

    _printed: list[str] = []  # markdown-exec: hide
    print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
    main(["add", "Buy milk", "--tag", "home"])  # markdown-exec: hide
    main(["list", "--limit", "5"])  # markdown-exec: hide
    assert _printed == ["[home] Buy milk", "Showing up to 5 notes"]  # markdown-exec: hide
    ```

=== ":lucide-mouse-pointer-click: Click"

    ```python
    import click


    @click.group()
    def notes() -> None:
        """Manage quick notes."""


    @notes.command()
    @click.argument("text")
    @click.option("--tag", default="general", show_default=True, help="Category label for the note.")
    def add(text: str, tag: str) -> None:
        """Save a new note."""
        click.echo(f"[{tag}] {text}")


    @notes.command(name="list")
    @click.option("--limit", default=10, show_default=True, help="Maximum number of notes to display.")
    def list_notes(limit: int) -> None:
        """Show saved notes."""
        click.echo(f"Showing up to {limit} notes")


    if __name__ == "__main__":
        notes()
    ```

=== ":lucide-keyboard: Typer"

    ```python
    from typing import Annotated

    import typer

    app = typer.Typer(help="Manage quick notes.")


    @app.command()
    def add(
        text: Annotated[str, typer.Argument(help="Note message to store.")],
        tag: Annotated[str, typer.Option(help="Category label for the note.")] = "general",
    ) -> None:
        """Save a new note."""
        print(f"[{tag}] {text}")


    @app.command("list")
    def list_notes(
        limit: Annotated[int, typer.Option(help="Maximum number of notes to display.")] = 10,
    ) -> None:
        """Show saved notes."""
        print(f"Showing up to {limit} notes")


    if __name__ == "__main__":
        app()
    ```

## IV. Sharing Settings Across Commands with a Dataclass

When several subcommands share the same options (such as a table delimiter and header flag), repeating those flags on every command quickly drifts out of sync. In clio, put the shared fields in a standard Python [dataclass](https://docs.python.org/3/library/dataclasses.html) and accept it as a normal parameter. clio turns every field into a command-line option automatically, and even adds prefixes cleanly if a command needs two copies of the same dataclass (like `source` and `target`).

=== ":lucide-terminal: clio"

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
            skip_header: Ignore the first row of the file.
        """

        delimiter: Annotated[str, Arg(short="-d")] = ","
        skip_header: bool = False


    class SummarizeCommand(Command):
        """Summarize a table file."""

        name = "summarize"

        def __call__(self, path: Path, options: TableOptions) -> None:
            """Show summary settings for a table file.

            Args:
                path: Input file path.
                options: Table parsing settings.
            """
            print(f"summarize {path.name}: delimiter={options.delimiter!r}, skip_header={options.skip_header}")


    class PreviewCommand(Command):
        """Preview the first few rows of a table file."""

        name = "preview"

        def __call__(self, path: Path, options: TableOptions, *, rows: int = 5) -> None:
            """Show preview settings for a table file.

            Args:
                path: Input file path.
                options: Table parsing settings.
                rows: Number of rows to show.
            """
            print(f"preview {path.name}: rows={rows}, delimiter={options.delimiter!r}")


    if __name__ == "__main__":
        Cli(prog="tabletool", commands=[SummarizeCommand, PreviewCommand]).run()

    import sys as _sys  # markdown-exec: hide
    _sys.modules[__name__].__dict__.update(globals())  # markdown-exec: hide
    _printed: list[str] = []  # markdown-exec: hide
    print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
    _app = Cli(prog="tabletool", commands=[SummarizeCommand, PreviewCommand])  # markdown-exec: hide
    _app.run(["summarize", "sales.csv", "-d", ";", "--skip-header"])  # markdown-exec: hide
    _app.run(["preview", "sales.csv", "-d", "|", "--rows", "3"])  # markdown-exec: hide
    assert _printed == [  # markdown-exec: hide
        "summarize sales.csv: delimiter=';', skip_header=True",  # markdown-exec: hide
        "preview sales.csv: rows=3, delimiter='|'",  # markdown-exec: hide
    ]  # markdown-exec: hide
    ```

=== ":lucide-library: argparse"

    ```python exec="on" source="above"
    import argparse
    from dataclasses import dataclass
    from pathlib import Path


    @dataclass(frozen=True, slots=True)
    class TableOptions:
        delimiter: str = ","
        skip_header: bool = False


    def add_table_options(parser: argparse.ArgumentParser) -> None:
        parser.add_argument("-d", "--delimiter", default=",", help="Character separating columns in each row.")
        parser.add_argument("--skip-header", action="store_true", help="Ignore the first row of the file.")


    def handle_summarize(args: argparse.Namespace) -> None:
        options = TableOptions(delimiter=args.delimiter, skip_header=args.skip_header)
        print(f"summarize {args.path.name}: delimiter={options.delimiter!r}, skip_header={options.skip_header}")


    def handle_preview(args: argparse.Namespace) -> None:
        options = TableOptions(delimiter=args.delimiter, skip_header=args.skip_header)
        print(f"preview {args.path.name}: rows={args.rows}, delimiter={options.delimiter!r}")


    def main(argv: list[str] | None = None) -> None:
        parser = argparse.ArgumentParser(prog="tabletool")
        subparsers = parser.add_subparsers(dest="command", required=True)

        sum_parser = subparsers.add_parser("summarize", help="Summarize a table file.")
        sum_parser.add_argument("path", type=Path, help="Input file path.")
        add_table_options(sum_parser)
        sum_parser.set_defaults(func=handle_summarize)

        prev_parser = subparsers.add_parser("preview", help="Preview the first few rows of a table file.")
        prev_parser.add_argument("path", type=Path, help="Input file path.")
        add_table_options(prev_parser)
        prev_parser.add_argument("--rows", type=int, default=5, help="Number of rows to show.")
        prev_parser.set_defaults(func=handle_preview)

        args = parser.parse_args(argv)
        args.func(args)


    if __name__ == "__main__":
        main()

    _printed: list[str] = []  # markdown-exec: hide
    print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
    main(["summarize", "sales.csv", "-d", ";", "--skip-header"])  # markdown-exec: hide
    main(["preview", "sales.csv", "-d", "|", "--rows", "3"])  # markdown-exec: hide
    assert _printed == [  # markdown-exec: hide
        "summarize sales.csv: delimiter=';', skip_header=True",  # markdown-exec: hide
        "preview sales.csv: rows=3, delimiter='|'",  # markdown-exec: hide
    ]  # markdown-exec: hide
    ```

=== ":lucide-mouse-pointer-click: Click"

    ```python
    from collections.abc import Callable
    from dataclasses import dataclass
    from pathlib import Path
    from typing import Any

    import click


    @dataclass(frozen=True, slots=True)
    class TableOptions:
        delimiter: str = ","
        skip_header: bool = False


    def table_options(func: Callable[..., Any]) -> Callable[..., Any]:
        func = click.option("--skip-header", is_flag=True, help="Ignore the first row of the file.")(func)
        func = click.option("-d", "--delimiter", default=",", help="Character separating columns in each row.")(func)
        return func


    @click.group()
    def tabletool() -> None:
        """Work with delimited text files."""


    @tabletool.command()
    @click.argument("path", type=click.Path(path_type=Path))
    @table_options
    def summarize(path: Path, delimiter: str, skip_header: bool) -> None:
        """Summarize a table file."""
        options = TableOptions(delimiter=delimiter, skip_header=skip_header)
        click.echo(f"summarize {path.name}: delimiter={options.delimiter!r}, skip_header={options.skip_header}")


    @tabletool.command()
    @click.argument("path", type=click.Path(path_type=Path))
    @table_options
    @click.option("--rows", default=5, show_default=True, help="Number of rows to show.")
    def preview(path: Path, delimiter: str, skip_header: bool, rows: int) -> None:
        """Preview the first few rows of a table file."""
        options = TableOptions(delimiter=delimiter, skip_header=skip_header)
        click.echo(f"preview {path.name}: rows={rows}, delimiter={options.delimiter!r}")


    if __name__ == "__main__":
        tabletool()
    ```

=== ":lucide-keyboard: Typer"

    ```python
    from dataclasses import dataclass
    from pathlib import Path
    from typing import Annotated

    import typer

    app = typer.Typer()


    @dataclass(frozen=True, slots=True)
    class TableOptions:
        delimiter: str = ","
        skip_header: bool = False


    # Typer cannot unpack a dataclass parameter directly, so each command
    # repeats the shared options (or moves them onto a top-level @app.callback()).
    @app.command()
    def summarize(
        path: Annotated[Path, typer.Argument(help="Input file path.")],
        delimiter: Annotated[str, typer.Option("-d", "--delimiter", help="Column separator.")] = ",",
        skip_header: Annotated[bool, typer.Option("--skip-header", help="Ignore the first row.")] = False,
    ) -> None:
        """Summarize a table file."""
        options = TableOptions(delimiter=delimiter, skip_header=skip_header)
        print(f"summarize {path.name}: delimiter={options.delimiter!r}, skip_header={options.skip_header}")


    @app.command()
    def preview(
        path: Annotated[Path, typer.Argument(help="Input file path.")],
        delimiter: Annotated[str, typer.Option("-d", "--delimiter", help="Column separator.")] = ",",
        skip_header: Annotated[bool, typer.Option("--skip-header", help="Ignore the first row.")] = False,
        rows: Annotated[int, typer.Option(help="Number of rows to show.")] = 5,
    ) -> None:
        """Preview the first few rows of a table file."""
        options = TableOptions(delimiter=delimiter, skip_header=skip_header)
        print(f"preview {path.name}: rows={rows}, delimiter={options.delimiter!r}")


    if __name__ == "__main__":
        app()
    ```

## V. Spinners, Running Plain Scripts, and `--json` Output

Real command-line tools often show progress while running for a person, yet need clean [JSON](https://www.json.org/) output when called from a script or AI assistant. clio includes a terminal [Spinner][clio.spinner.Spinner] that automatically stays silent when `--json` is passed, and turning on `enable_agent_flags=True` adds `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill` with zero extra code.

=== ":lucide-terminal: clio"

    ```python exec="on" source="above"
    from clio.cli import Cli
    from clio.command import Command


    class CheckCommand(Command):
        """Validate a list of items."""

        name = "check"

        def __call__(self, items: list[str]) -> dict[str, object]:
            """Check each item and report a summary.

            Args:
                items: Item names to validate.
            """
            with self.cli.spinner("Checking items", show_elapsed=False) as spinner:
                for item in items:
                    spinner.update(f"Checking {item}")
            return {"checked": len(items), "ok": True}


    if __name__ == "__main__":
        Cli(prog="checker", commands=[CheckCommand], enable_agent_flags=True).run()

    import io as _io, json as _json, sys as _sys  # markdown-exec: hide
    _raw = _io.BytesIO()  # markdown-exec: hide
    _old_out, _old_err = _sys.stdout, _sys.stderr  # markdown-exec: hide
    try:  # markdown-exec: hide
        _sys.stdout = _io.TextIOWrapper(_raw, encoding="utf-8")  # markdown-exec: hide
        _sys.stderr = _io.StringIO()  # markdown-exec: hide
        Cli(prog="checker", commands=[CheckCommand], enable_agent_flags=True).run(["check", "a", "b", "--json"])  # markdown-exec: hide
        _sys.stdout.flush()  # markdown-exec: hide
        _payload = _json.loads(_raw.getvalue())  # markdown-exec: hide
    finally:  # markdown-exec: hide
        _sys.stdout, _sys.stderr = _old_out, _old_err  # markdown-exec: hide
    assert _payload["ok"] is True and _payload["result"] == {"checked": 2, "ok": True}  # markdown-exec: hide
    ```

=== ":lucide-library: argparse"

    ```python exec="on" source="above"
    import argparse
    import json
    import sys


    def main(argv: list[str] | None = None) -> None:
        parser = argparse.ArgumentParser(prog="checker")
        subparsers = parser.add_subparsers(dest="command", required=True)

        check_parser = subparsers.add_parser("check", help="Validate a list of items.")
        check_parser.add_argument("items", nargs="+", help="Item names to validate.")
        check_parser.add_argument("--json", action="store_true", dest="as_json", help="Print JSON output.")
        args = parser.parse_args(argv)

        # argparse has no built-in spinner, so status lines must be printed manually.
        if not args.as_json:
            print("Checking items...", file=sys.stderr)

        result = {"checked": len(args.items), "ok": True}
        if args.as_json:
            print(json.dumps({"ok": True, "result": result}))
        else:
            print(f"Checked {result['checked']} items")


    if __name__ == "__main__":
        main()

    import json as _json  # markdown-exec: hide
    _printed: list[str] = []  # markdown-exec: hide
    print = lambda *a, **_: _printed.append(" ".join(map(str, a)))  # markdown-exec: hide
    main(["check", "a", "b", "--json"])  # markdown-exec: hide
    assert _json.loads(_printed[0]) == {"ok": True, "result": {"checked": 2, "ok": True}}  # markdown-exec: hide
    ```

=== ":lucide-mouse-pointer-click: Click"

    ```python
    import json

    import click
    from rich.console import Console

    console = Console(stderr=True)


    @click.group()
    def checker() -> None:
        """Validation helper."""


    @checker.command()
    @click.argument("items", nargs=-1, required=True)
    @click.option("--json", "as_json", is_flag=True, help="Print JSON output.")
    def check(items: tuple[str, ...], as_json: bool) -> None:
        """Validate a list of items."""
        if not as_json:
            with console.status("Checking items") as status:
                for item in items:
                    status.update(f"Checking {item}")
        result = {"checked": len(items), "ok": True}
        if as_json:
            click.echo(json.dumps({"ok": True, "result": result}))
        else:
            click.echo(f"Checked {result['checked']} items")


    if __name__ == "__main__":
        checker()
    ```

=== ":lucide-keyboard: Typer"

    ```python
    import json
    from typing import Annotated

    import typer
    from rich.console import Console

    app = typer.Typer()
    console = Console(stderr=True)


    @app.command()
    def check(
        items: Annotated[list[str], typer.Argument(help="Item names to validate.")],
        as_json: Annotated[bool, typer.Option("--json", help="Print JSON output.")] = False,
    ) -> None:
        """Validate a list of items."""
        if not as_json:
            with console.status("Checking items") as status:
                for item in items:
                    status.update(f"Checking {item}")
        result = {"checked": len(items), "ok": True}
        if as_json:
            print(json.dumps({"ok": True, "result": result}))
        else:
            print(f"Checked {result['checked']} items")


    if __name__ == "__main__":
        app()
    ```

You can also run any existing Python function straight from the terminal using clio's built-in [Runner][clio.runner.Runner], without importing clio or adding `if __name__ == "__main__":` boilerplate:

<!-- termynal -->

```console
# Call any existing function directly without editing the file
$ clio greet.py:greet Alice --times 2 --shout
HELLO, ALICE!
HELLO, ALICE!
# Inspect parsed arguments or emit structured JSON
$ python checker.py check a b --dry-run
{"ok":true,"command":"check","dry_run":true,"arguments":{"items":["a","b"]},"messages":[],"error":null}
$ python checker.py check a b --json
{"ok":true,"command":"check","result":{"checked":2,"ok":true},"messages":[],"error":null}
```

## When to Choose Each

Every library on this page is good at something different:

- **Choose [argparse](https://docs.python.org/3/library/argparse.html)** when you need zero third-party packages on older Python versions (Python 3.8 through 3.13), or when you are adding a couple of quick flags inside an environment where upgrading to Python 3.14 is not yet possible.
- **Choose [Click](https://click.palletsprojects.com/)** when you are building on top of an existing Click ecosystem (such as Flask extensions), prefer explicit decorators over type hints, or need to support older Python versions.
- **Choose [Typer](https://typer.tiangolo.com/)** when you want type-hint syntax on Python 3.8 through 3.13 and are comfortable installing Click and [Rich](https://rich.readthedocs.io/) as runtime dependencies.
- **Choose clio** when you are running Python 3.14 or newer and want clean command-line tools straight from your normal functions, [docstrings](https://peps.python.org/pep-0257/), and [dataclasses](https://docs.python.org/3/library/dataclasses.html), with zero extra packages, fast startup, built-in [spinners][clio.spinner.Spinner], direct `clio file.py:fn` execution, and optional `--json`, `--dry-run`, and `--schema` output.
