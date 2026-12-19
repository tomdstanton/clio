r"""Command-line entry point for running `python -m clio <target> [args...]`.

Delegates directly to [`Runner.main`][clio.runner.Runner.main] so any Python file,
module, function, `@dataclass`, or class method can be executed from the terminal
without modifying its source code.

Examples:
    ```bash
    python -m clio path/to/script.py:my_fn --help
    python -m clio my_pkg.tools:build --dry-run --json
    ```
"""

from clio.runner import Runner

if __name__ == "__main__":
    Runner.main()
