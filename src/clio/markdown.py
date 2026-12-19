r"""Fluent GitHub-Flavored Markdown and Agent `SKILL.md` document builder (`MarkdownWriter`)."""

from collections.abc import Iterable, Mapping, Sequence
from typing import Any, ClassVar, Literal, Self

from clio.arg import ParameterSpec
from clio.color import Colors

type TableAlign = Literal["left", "center", "right"]


class MarkdownWriter:
    r"""Fluent builder for clean GitHub-Flavored Markdown docs, CLI tables, and `SKILL.md` files.

    Accumulates document blocks and joins them with blank lines when [`render`][clio.markdown.MarkdownWriter.render]
    is called. Every mutating method returns `self` so calls can be chained cleanly.

    Examples:
        ```python
        from clio.markdown import MarkdownWriter

        doc = (
            MarkdownWriter()
            .heading("Release Checklist", level=1)
            .paragraph("Run these steps before publishing.")
            .bullets(["Run unit tests", "Build documentation"])
            .table(("Check", "Status"), [("Lint", "Pass"), ("Tests", "Pass")])
            .render()
        )
        ```
    """

    _ALIGN_SPEC: ClassVar[Mapping[TableAlign, str]] = {
        "left": ":---",
        "center": ":---:",
        "right": "---:",
    }
    _AGENT_GLOBAL_SPECS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("--json", "Emit structured JSON execution envelope"),
        ("--dry-run", "Validate arguments and inspect resolved CallPlan without executing"),
        ("--schema", "Print JSON Schema specification and exit"),
        ("--help-md", "Print Markdown reference documentation and exit"),
        ("--skill", "Print Agent SKILL.md specification and exit"),
    )
    _ADMONITION_SECTIONS: ClassVar[tuple[tuple[str, str, str], ...]] = (
        ("notes", "note", "Notes"),
        ("tips", "tip", "Tips"),
        ("important", "important", "Important"),
        ("warnings", "warning", "Warnings"),
    )
    _TRAILING_SECTIONS: ClassVar[tuple[tuple[str, str], ...]] = (
        ("examples", "Examples"),
        ("see_also", "See Also"),
        ("references", "References"),
    )

    __slots__ = ("_blocks",)

    def __init__(self) -> None:
        r"""Create an empty `MarkdownWriter`."""
        self._blocks: list[str] = []

    @staticmethod
    def escape_cell(text: str | None) -> str:
        r"""Clean text for safe placement inside a Markdown pipe-table cell.

        Removes ANSI color codes, collapses line breaks into spaces, and escapes `|` characters.

        Args:
            text (str | None): Raw cell content.

        Returns:
            str: Escaped single-line Markdown table cell text.
        """
        if not text:
            return ""
        cleaned = Colors.strip_ansi(text).strip()
        return " ".join(cleaned.splitlines()).replace("|", r"\|")

    @staticmethod
    def spec_type(spec: ParameterSpec) -> str:
        r"""Format a parameter's type name or allowed choices as Markdown inline code.

        Args:
            spec (ParameterSpec): Parameter definition to format.

        Returns:
            str: Backtick-wrapped type label or comma-separated choices.
        """
        choices = spec.choices_tuple
        if choices is not None:
            return ", ".join(f"`{c}`" for c in choices)
        return f"`{spec.type_label}`"

    @staticmethod
    def spec_default(spec: ParameterSpec) -> str:
        r"""Format a parameter's default value (or `*required*`) for a Markdown table cell.

        Delegates to [`ParameterSpec.format_markdown_default`][clio.arg.ParameterSpec.format_markdown_default]
        for platform-independent formatting of `Path`, `Enum`, stdlib value types, and collections.

        Args:
            spec (ParameterSpec): Parameter definition to format.

        Returns:
            str: Formatted default string or `*required*`.
        """
        return spec.format_markdown_default()

    @classmethod
    def spec_positional_row(cls, pos: ParameterSpec) -> tuple[str, str, str, str]:
        r"""Build a 4-column `(Argument, Type, Default, Description)` row for a positional argument.

        Args:
            pos (ParameterSpec): Positional parameter specification.

        Returns:
            tuple[str, str, str, str]: Formatted 4-cell table row.
        """
        return (f"`{pos.name}`", cls.spec_type(pos), cls.spec_default(pos), cls.spec_description(pos))

    @classmethod
    def spec_description(cls, spec: ParameterSpec) -> str:
        r"""Format a parameter's help text (including any `[env: VAR]` hint) for a Markdown cell.

        Args:
            spec (ParameterSpec): Parameter definition to format.

        Returns:
            str: Escaped single-line description string.
        """
        desc = spec.docstring
        if spec.arg_meta is not None and spec.arg_meta.env:
            env_tag = f"[env: {spec.arg_meta.env}]"
            if env_tag not in desc:
                desc = f"{desc} {env_tag}".strip()
        return cls.escape_cell(desc)

    @classmethod
    def spec_option_row(cls, opt: ParameterSpec) -> tuple[str, str, str, str]:
        r"""Build a 4-column `(Flag, Type, Default, Description)` Markdown table row for an option.

        Args:
            opt (ParameterSpec): Option parameter specification.

        Returns:
            tuple[str, str, str, str]: Formatted 4-cell table row.
        """
        flag_list = list(opt.option_flags)
        if opt.show_negated_in_help and opt.negated_flag is not None and opt.negated_flag not in flag_list:
            flag_list.append(opt.negated_flag)
        flags = ", ".join(f"`{f}`" for f in flag_list)
        return (flags, cls.spec_type(opt), cls.spec_default(opt), cls.spec_description(opt))

    @classmethod
    def global_option_rows(
        cls,
        *,
        shadowed: Mapping[str, Any] | None = None,
        version: str | None = None,
        enable_agent_flags: bool = False,
    ) -> list[tuple[str, str, str, str]]:
        r"""Build Markdown table rows for built-in global options (`-h`, `-V`, `-v`, and agent flags).

        Any flag already used by the command (present in `shadowed`) is skipped automatically.

        Args:
            shadowed (Mapping[str, Any] | None): Existing command flags that take precedence over built-ins.
            version (str | None): Program version string (includes `-v` / `--version` when set).
            enable_agent_flags (bool): Include `--json`, `--dry-run`, `--schema`, `--help-md`, and `--skill`.

        Returns:
            list[tuple[str, str, str, str]]: List of 4-column option table rows.
        """
        skip = shadowed or {}
        rows: list[tuple[str, str, str, str]] = []
        if "-h" not in skip and "--help" not in skip:
            rows.append(("`-h`, `--help`", "`bool`", "`False`", "Show this help message and exit"))
        if "-V" not in skip and "--verbose" not in skip:
            rows.append(("`-V`, `--verbose`", "`bool`", "`False`", "Enable verbose output/progress"))
        if version is not None and "-v" not in skip and "--version" not in skip:
            rows.append(("`-v`, `--version`", "`str`", "`None`", "Show program's version number and exit"))
        if enable_agent_flags:
            for flag, desc in cls._AGENT_GLOBAL_SPECS:
                if flag not in skip:
                    rows.append((f"`{flag}`", "`bool`", "`False`", desc))
        return rows

    def frontmatter(self, fields: Mapping[str, str]) -> Self:
        r"""Append a YAML frontmatter block (`--- ... ---`) at the top of a Markdown document.

        Args:
            fields (Mapping[str, str]): Key-value metadata entries written as single lines.

        Returns:
            Self: This writer for method chaining.
        """
        if not fields:
            return self
        lines = ["---"]
        for key, val in fields.items():
            clean_val = " ".join(Colors.strip_ansi(val).strip().splitlines())
            lines.append(f"{key}: {clean_val}")
        lines.append("---")
        self._blocks.append("\n".join(lines))
        return self

    def heading(self, text: str, *, level: int = 1) -> Self:
        r"""Append a Markdown heading (`#`, `##`, etc.).

        Args:
            text (str): Heading title text.
            level (int): Heading depth starting at `1`.

        Returns:
            Self: This writer for method chaining.
        """
        hashes = "#" * max(1, level)
        self._blocks.append(f"{hashes} {Colors.strip_ansi(text).strip()}")
        return self

    def paragraph(self, text: str | None) -> Self:
        r"""Append a plain prose paragraph when `text` is non-empty.

        Args:
            text (str | None): Paragraph text (ANSI codes are stripped automatically).

        Returns:
            Self: This writer for method chaining.
        """
        if text:
            cleaned = Colors.strip_ansi(text).strip()
            if cleaned:
                self._blocks.append(cleaned)
        return self

    def code_block(self, code: str, *, lang: str = "text") -> Self:
        r"""Append a fenced Markdown code block.

        Args:
            code (str): Source code or command output to place inside the fence.
            lang (str): Syntax highlighting language tag (defaults to `"text"`).

        Returns:
            Self: This writer for method chaining.
        """
        cleaned = Colors.strip_ansi(code).strip()
        self._blocks.append(f"```{lang}\n{cleaned}\n```")
        return self

    def bullets(self, items: Iterable[str]) -> Self:
        r"""Append a bulleted list block for all non-empty strings in `items`.

        Args:
            items (Iterable[str]): Bullet items.

        Returns:
            Self: This writer for method chaining.
        """
        lines = [f"- {item}" for item in items if item]
        if lines:
            self._blocks.append("\n".join(lines))
        return self

    def admonition(self, kind: str, title: str, lines: Iterable[str]) -> Self:
        r"""Append an indented documentation callout block (`!!! kind "title"`).

        Args:
            kind (str): Admonition style such as `"info"`, `"tip"`, or `"warning"`.
            title (str): Callout title text.
            lines (Iterable[str]): Body lines indented inside the callout.

        Returns:
            Self: This writer for method chaining.
        """
        raw_lines = list(lines)
        if any(line.strip() for line in raw_lines):
            body = [f"    {line}" if line else "" for line in raw_lines]
            self._blocks.append("\n".join((f'!!! {kind} "{title}"', *body)))
        return self

    def admonition_sections(self, sections: Mapping[str, str] | None) -> Self:
        r"""Append Zensical/MkDocs admonition callouts for any present `notes`, `tips`, `important`, or `warnings`.

        Args:
            sections (Mapping[str, str] | None): Canonical prose sections mapping.

        Returns:
            Self: This writer for method chaining.
        """
        if not sections:
            return self
        for key, kind, title in self._ADMONITION_SECTIONS:
            if body := sections.get(key, "").strip():
                self.admonition(kind, title, body.splitlines())
        return self

    def trailing_sections(self, sections: Mapping[str, str] | None) -> Self:
        r"""Append captioned Markdown sections for any present `examples`, `see_also`, or `references`.

        Args:
            sections (Mapping[str, str] | None): Canonical prose sections mapping.

        Returns:
            Self: This writer for method chaining.
        """
        if not sections:
            return self
        for key, title in self._TRAILING_SECTIONS:
            if body := sections.get(key, "").strip():
                self._blocks.append(f"**{title}**\n\n{body}")
        return self

    def rule(self) -> Self:
        r"""Append a horizontal divider line (`---`).

        Returns:
            Self: This writer for method chaining.
        """
        self._blocks.append("---")
        return self

    def raw(self, block: str | None) -> Self:
        r"""Append an already-formatted Markdown block verbatim if non-empty.

        Args:
            block (str | None): Pre-rendered Markdown fragment.

        Returns:
            Self: This writer for method chaining.
        """
        if block:
            stripped = block.strip()
            if stripped:
                self._blocks.append(stripped)
        return self

    def table(
        self,
        headers: Sequence[str],
        rows: Sequence[Sequence[str]],
        *,
        title: str = "",
        alignments: Sequence[TableAlign] | None = None,
        escape_cells: bool = False,
    ) -> Self:
        r"""Append a GitHub-Flavored Markdown table when `rows` is non-empty.

        Args:
            headers (Sequence[str]): Column header labels.
            rows (Sequence[Sequence[str]]): Table body rows matching the column count.
            title (str): Optional bold caption inserted above the table.
            alignments (Sequence[TableAlign] | None): Per-column alignment (`"left"`, `"center"`, `"right"`).
            escape_cells (bool): Pass every cell through [`escape_cell`][clio.markdown.MarkdownWriter.escape_cell].

        Returns:
            Self: This writer for method chaining.
        """
        if not rows:
            return self
        aligns = alignments or ("left",) * len(headers)
        header_line = f"| {' | '.join(headers)} |"
        sep_line = f"| {' | '.join(self._ALIGN_SPEC[a] for a in aligns)} |"
        lines = [header_line, sep_line]
        for row in rows:
            cells = (self.escape_cell(c) for c in row) if escape_cells else row
            lines.append(f"| {' | '.join(cells)} |")
        table_str = "\n".join(lines)
        self._blocks.append(f"**{title}**\n\n{table_str}" if title else table_str)
        return self

    def positional_table(self, positionals: Sequence[ParameterSpec], *, title: str = "Positional Arguments") -> Self:
        r"""Append a 4-column table of positional CLI arguments including defaults.

        Args:
            positionals (Sequence[ParameterSpec]): Positional parameter definitions.
            title (str): Bold caption above the table.

        Returns:
            Self: This writer for method chaining.
        """
        if not positionals:
            return self
        rows = [self.spec_positional_row(p) for p in positionals]
        return self.table(("Argument", "Type / Choices", "Default", "Description"), rows, title=title)

    def option_table(
        self,
        options: Sequence[ParameterSpec],
        *,
        extra_rows: Sequence[Sequence[str]] = (),
        title: str = "Options",
    ) -> Self:
        r"""Append a 4-column table of `--flag` CLI options plus any extra rows.

        Args:
            options (Sequence[ParameterSpec]): Option parameter definitions.
            extra_rows (Sequence[Sequence[str]]): Additional pre-formatted 4-column rows (such as global flags).
            title (str): Bold caption above the table.

        Returns:
            Self: This writer for method chaining.
        """
        rows: list[Sequence[str]] = [self.spec_option_row(opt) for opt in options]
        if extra_rows:
            rows.extend(extra_rows)
        return self.table(("Flag", "Type / Choices", "Default", "Description"), rows, title=title)

    def parameter_sections(
        self,
        positionals: Sequence[ParameterSpec],
        options: Sequence[ParameterSpec],
        *,
        extra_option_rows: Sequence[Sequence[str]] = (),
    ) -> Self:
        r"""Append ungrouped positional/option tables followed by any custom `Arg(group=...)` tables.

        Args:
            positionals (Sequence[ParameterSpec]): Positional parameter definitions.
            options (Sequence[ParameterSpec]): Option parameter definitions.
            extra_option_rows (Sequence[Sequence[str]]): Extra rows appended to the main options table.

        Returns:
            Self: This writer for method chaining.
        """
        ungrouped_pos = [p for p in positionals if p.group is None]
        ungrouped_opts = [o for o in options if o.group is None]
        self.positional_table(ungrouped_pos).option_table(ungrouped_opts, extra_rows=extra_option_rows)

        grouped: dict[str, list[ParameterSpec]] = {}
        for spec in (*positionals, *options):
            if spec.group is not None:
                grouped.setdefault(spec.group, []).append(spec)

        for group_name, group_specs in grouped.items():
            if all(s.is_positional for s in group_specs):
                self.positional_table(group_specs, title=group_name)
            elif all(not s.is_positional for s in group_specs):
                self.option_table(group_specs, title=group_name)
            else:
                rows = [self.spec_option_row(s) for s in group_specs]
                self.table(("Parameter", "Type / Choices", "Default", "Description"), rows, title=group_name)
        return self

    def command_table(
        self,
        commands: Sequence[tuple[str, Sequence[str], str]],
        *,
        col_label: str = "Command",
        title: str = "Commands",
        anchor_prefix: str | None = None,
    ) -> Self:
        r"""Append a 3-column summary table of commands or subcommands.

        Args:
            commands (Sequence[tuple[str, Sequence[str], str]]): Rows as `(name, aliases, summary)`.
            col_label (str): Header text for the first column (defaults to `"Command"`).
            title (str): Bold caption above the table.
            anchor_prefix (str | None): Optional heading slug prefix to turn command names into anchor links.

        Returns:
            Self: This writer for method chaining.
        """
        if not commands:
            return self
        prefix_slug = anchor_prefix.lower().replace(" ", "-") if anchor_prefix else ""
        rows = [
            (
                f"[`{name}`](#{prefix_slug}-{name.lower().replace(' ', '-')})" if prefix_slug else f"`{name}`",
                ", ".join(f"`{a}`" for a in aliases) if aliases else "—",
                self.escape_cell(summary),
            )
            for name, aliases, summary in commands
        ]
        return self.table((col_label, "Aliases", "Summary"), rows, title=title)

    def skill_header(
        self,
        prog: str,
        description: str,
        *,
        section_title: str,
        tips: Sequence[str],
    ) -> Self:
        r"""Append YAML frontmatter, skill title, and bulleted agent usage tips for `SKILL.md`.

        Args:
            prog (str): CLI or command name.
            description (str): Short description placed in the YAML frontmatter.
            section_title (str): Heading title above the usage tips list.
            tips (Sequence[str]): Bullet points explaining how an agent should invoke the tool.

        Returns:
            Self: This writer for method chaining.
        """
        skill_name = prog.replace(" ", "-").replace("_", "-").lower()
        return (
            self.frontmatter({"name": skill_name, "description": description})
            .heading(f"`{prog}` Agent Skill", level=1)
            .heading(section_title, level=2)
            .bullets(tips)
        )

    @classmethod
    def render_command_docs(
        cls,
        *,
        heading: str,
        level: int,
        description: str,
        usage: str,
        positionals: Sequence[ParameterSpec],
        options: Sequence[ParameterSpec],
        subcommands: Sequence[tuple[str, Sequence[str], str]],
        child_blocks: Sequence[str],
        extra_option_rows: Sequence[Sequence[str]] = (),
        sections: Mapping[str, str] | None = None,
        epilog: str | None = None,
        subcommands_title: str = "Subcommands",
        subcommands_col: str = "Subcommand",
    ) -> str:
        r"""Render a complete Markdown reference section for a command and its child subcommands.

        Args:
            heading (str): Section title text.
            level (int): Markdown heading depth.
            description (str): Command description text.
            usage (str): Plain usage line placed inside a code block.
            positionals (Sequence[ParameterSpec]): Positional parameter definitions.
            options (Sequence[ParameterSpec]): Option parameter definitions.
            subcommands (Sequence[tuple[str, Sequence[str], str]]): Child command summary rows.
            child_blocks (Sequence[str]): Pre-rendered Markdown sections for nested child commands.
            extra_option_rows (Sequence[Sequence[str]]): Extra rows added to the options table.
            sections (Mapping[str, str] | None): Canonical prose sections (`notes`, `tips`, `important`,
                `warnings`, `examples`, `see_also`, `references`).
            epilog (str | None): Optional closing paragraph.
            subcommands_title (str): Caption for the subcommands table.
            subcommands_col (str): Header label for the first column of the subcommands table.

        Returns:
            str: Complete rendered Markdown section.
        """
        writer = (
            cls()
            .heading(heading, level=level)
            .paragraph(description)
            .admonition_sections(sections)
            .code_block(usage, lang="text")
            .parameter_sections(positionals, options, extra_option_rows=extra_option_rows)
            .command_table(subcommands, col_label=subcommands_col, title=subcommands_title)
            .trailing_sections(sections)
        )
        for child_md in child_blocks:
            writer.raw(child_md)
        if epilog:
            writer.paragraph(epilog)
        return writer.render()

    @classmethod
    def render_skill_docs(
        cls,
        *,
        prog: str,
        description: str,
        section_title: str,
        tips: Sequence[str],
        reference_md: str,
    ) -> str:
        r"""Assemble a complete Agent `SKILL.md` document from header tips and CLI Markdown reference.

        Args:
            prog (str): Program or command name.
            description (str): One-line summary placed in YAML frontmatter.
            section_title (str): Heading above the bulleted execution tips.
            tips (Sequence[str]): Agent usage tips.
            reference_md (str): Pre-rendered Markdown CLI reference appended below the tips.

        Returns:
            str: Complete `SKILL.md` document string.
        """
        return cls().skill_header(prog, description, section_title=section_title, tips=tips).raw(reference_md).render()

    def render(self) -> str:
        r"""Combine all added Markdown blocks with blank lines between them.

        Returns:
            str: Final Markdown document string.
        """
        return "\n\n".join(self._blocks)

    def __str__(self) -> str:
        r"""Return the rendered Markdown string."""
        return self.render()
