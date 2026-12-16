# Contributing to `pyclio` (`clio`)

Contributions to **`clio`** are welcome!

## Local Development Setup

`clio` requires Python `3.14+`, [`uv`](https://docs.astral.sh/uv/), [`just`](https://github.com/casey/just), and [`ast-grep`](https://ast-grep.github.io/).

```bash
git clone https://github.com/tomdstanton/clio.git
cd clio
uv sync
```

## Quality Checks & Testing

Before opening a pull request, run the full verification suite via `just`:

```bash
just lint
just arch
just docs-check
just test
```

Or run everything in one command:

```bash
just ci
```

## Architectural Guidelines

- Keep every module in `src/clio/` `100%` class-encapsulated (zero floating functions, zero module-level globals, zero function-local imports, zero `if TYPE_CHECKING:` blocks) and zero third-party runtime dependencies.
- Keep `src/clio/__init__.py` empty (`0` bytes) and enforce file-size caps via `just arch` (`src/clio/**/*.py <= 1,100` LOC, `tests/**/*.py <= 350` LOC, and `ast-grep scan` via `sgconfig.yml`).
