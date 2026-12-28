r"""Terminal help screen, usage line, and boxed error renderer (`HelpFormatter`)."""

import inspect
import os
import re
import shutil
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import ClassVar, Never

from clio.agent import AgentErrorSpec, AgentMessage, AgentResult, StreamIO
from clio.arg import ParameterSpec
from clio.color import BoxStyle, Colors, Style
from clio.parser import CliError, ParseError, ScanPlan


@dataclass(frozen=True, slots=True)
class HelpFormatter:
    r"""Customizable terminal formatter for `--help` screens, `usage:` lines, and error panels.

    Draws clean rounded boxes (`╭─ Options ───╮`) in interactive terminals and switches
    automatically to compact plain sections when `CLIO_AGENT=1`, `agent_mode=True`, or
    `TERM=dumb` is set.

    Attributes:
        max_width (int): Maximum line or box width in terminal columns (defaults to `100`).
        col_width (int): Minimum starting column for parameter descriptions (defaults to `28`).
        indent (int): Leading spaces used for items in unboxed mode (defaults to `2`).
        show_defaults (bool): Show `[default: ...]` and `[required]` badges next to options.
        show_env (bool): Show `[env: VAR]` badges for parameters backed by environment variables.
        show_types (bool): Show uppercase type or choice badges (`INT`, `PATH`, `{a|b}`) in help rows.
        boxed (bool): Draw framed panels around help sections and interactive parse errors.
        box_style (BoxStyle): Border character preset used when `boxed` is `True`.

    Examples:
        ```python
        from clio.cli import Cli
        from clio.color import BoxStyle
        from clio.help import HelpFormatter

        fmt = HelpFormatter(max_width=88, box_style=BoxStyle.SQUARE)
        cli = Cli(prog="mytool", formatter=fmt)
        ```
    """

    PANEL_BORDER_STYLE: ClassVar[Style] = Style(fg=Colors.CYAN, dim=True)
    PANEL_TITLE_STYLE: ClassVar[Style] = Style(fg=Colors.CYAN, bold=True)
    ERROR_BORDER_STYLE: ClassVar[Style] = Style(fg=Colors.RED, bold=True)
    ERROR_TITLE_STYLE: ClassVar[Style] = Style(fg=Colors.RED, bold=True)
    _FENCE_LINE_RE: ClassVar[re.Pattern[str]] = re.compile(r"^\s*(?:`{3,}|~{3,})[^`~]*$")
    DEFAULT: ClassVar[HelpFormatter]

    max_width: int = 100
    col_width: int = 28
    indent: int = 2
    show_defaults: bool = True
    show_env: bool = True
    show_types: bool = True
    boxed: bool = True
    box_style: BoxStyle = BoxStyle.ROUNDED

    def should_box(self, *, agent_mode: bool | None = None) -> bool:
        r"""Check whether boxed panels should be drawn in the current terminal environment.

        Args:
            agent_mode (bool | None): Explicitly disable boxes (`True`) or ignore `CLIO_AGENT` (`False`).
                When `None`, checks the `CLIO_AGENT` environment variable.

        Returns:
            bool: `True` when framed boxes should be rendered.
        """
        if not self.boxed:
            return False
        eff_agent = AgentResult.detect_agent_mode() if agent_mode is None else agent_mode
        return not eff_agent and os.environ.get("TERM") != "dumb"

    def effective_width(self) -> int:
        r"""Compute the active output width clamped between `40` columns and `self.max_width`.

        Returns:
            int: Target column width based on the terminal window size and `max_width`.
        """
        term_cols = shutil.get_terminal_size(fallback=(self.max_width, 24)).columns
        detected = term_cols if term_cols > 0 else self.max_width
        return max(40, min(detected, self.max_width))

    def format_error_box(
        self,
        message: str,
        *,
        suggestions: Sequence[str] = (),
        title: str = "Error",
    ) -> str:
        r"""Render a red-bordered terminal error box with an optional "Did you mean?" hint.

        Args:
            message (str): Error text to display inside the box.
            suggestions (Sequence[str]): Close matching flag or subcommand names.
            title (str): Heading shown in the top border (defaults to `"Error"`).

        Returns:
            str: Framed error box string (without a trailing newline).

        Examples:
            ```python
            from clio.help import HelpFormatter

            print(HelpFormatter.DEFAULT.format_error_box("Unknown flag '--verbos'", suggestions=("--verbose",)))
            ```
        """
        lines = [message]
        if suggestions:
            styled_first = Colors.info(suggestions[0])
            lines.append(f"💡 Did you mean '{styled_first}'?")
        return Colors.box(
            lines,
            title=title,
            width=self.effective_width(),
            box_style=self.box_style,
            border_style=self.ERROR_BORDER_STYLE,
            title_style=self.ERROR_TITLE_STYLE,
        )

    def emit_error(
        self,
        err: CliError,
        *,
        command_label: str,
        plain_usage: str,
        styled_usage: Callable[[], str],
        help_cmd: str,
        json_requested: bool,
        agent_mode: bool,
        messages: Sequence[AgentMessage] = (),
    ) -> Never:
        r"""Emit a structured `--json`, compact `CLIO_AGENT`, or terminal error and exit with `err.exit_code`.

        Args:
            err (CliError): CLI or parse error to report.
            command_label (str): Command path embedded in structured JSON envelopes.
            plain_usage (str): Plain ANSI-free usage line for JSON and agent output.
            styled_usage (Callable[[], str]): Zero-argument builder evaluated inside `Colors.for_stream("stderr")`.
            help_cmd (str): Command prefix referenced in the `--help` hint.
            json_requested (bool): Emit a JSON [`AgentResult`][clio.agent.AgentResult] error envelope to stdout.
            agent_mode (bool): Emit compact plain-text stderr output without framed panels.
            messages (Sequence[AgentMessage]): Captured messages to attach in `--json` mode.
        """
        suggestions = err.suggestions if isinstance(err, ParseError) else ()
        if json_requested:
            err_result = AgentResult(
                ok=False,
                command=command_label,
                messages=tuple(messages),
                error=AgentErrorSpec(
                    message=Colors.strip_ansi(str(err)).strip(),
                    exit_code=err.exit_code,
                    usage=plain_usage or None,
                    suggestions=suggestions,
                ),
            )
            StreamIO.write_json(err_result)
            sys.exit(err.exit_code)

        if agent_mode:
            display_msg = str(err)
            if suggestions:
                display_msg += f"\n    💡 Did you mean '{Colors.info(suggestions[0])}'?"
            hint_line = f"    Run '{help_cmd} --help' for full help."
            StreamIO.write_err(f"{plain_usage}\n{Colors.error('❌ Error:')} {display_msg}\n{hint_line}")
            sys.exit(err.exit_code)

        with Colors.for_stream("stderr"):
            rendered_usage = styled_usage().rstrip("\n")
            hint_text = Colors.muted(f"Try '{help_cmd} --help' for help.")
            if self.should_box(agent_mode=False):
                error_panel = self.format_error_box(str(err), suggestions=suggestions)
                StreamIO.write_err(f"{rendered_usage}\n{hint_text}\n\n{error_panel}")
                sys.exit(err.exit_code)

            display_msg = str(err)
            if suggestions:
                display_msg += f"\n    💡 Did you mean '{Colors.info(suggestions[0])}'?"
            StreamIO.write_err(f"{rendered_usage}\n{hint_text}\n\n{Colors.error('❌ Error:')} {display_msg}")
        sys.exit(err.exit_code)

    def format_usage(
        self,
        prog: str,
        *,
        positionals: Sequence[ParameterSpec] = (),
        has_options: bool = True,
        has_subcommands: bool = False,
    ) -> str:
        r"""Render a styled single-line `usage: ...` synopsis.

        Args:
            prog (str): Program or command path name.
            positionals (Sequence[ParameterSpec]): Positional parameter specs in order.
            has_options (bool): Whether any option flags exist at this level.
            has_subcommands (bool): Whether subcommands exist under this command/CLI.

        Returns:
            str: Formatted usage line ending in a newline.
        """
        parts: list[str] = [f"{Colors.info('usage: ')}{Colors.bold(prog)}"]
        if has_options:
            parts.append(Colors.info("[options]"))

        for pos in positionals:
            mv = pos.metavar_label
            if pos.is_variadic_collection:
                parts.append(f"{mv} [{mv} ...]" if pos.is_required else f"[{mv} ...]")
            else:
                parts.append(mv if pos.is_required else f"[{mv}]")

        if has_subcommands:
            parts.append(Colors.info("[subcommand]"))

        return " ".join(parts) + "\n"

    def _describe_spec(self, spec: ParameterSpec, *, is_option: bool) -> str:
        chunks: list[str] = []
        if spec.docstring:
            chunks.append(spec.docstring)

        meta = spec.arg_meta
        if self.show_env and meta is not None and meta.env:
            env_tag = f"[env: {meta.env}]"
            if env_tag not in spec.docstring:
                chunks.append(Colors.muted(env_tag))

        if self.show_defaults:
            if is_option and spec.is_required:
                chunks.append(Colors.warning("[required]"))
            elif (help_default := spec.format_help_default()) is not None:
                chunks.append(Colors.muted(f"[default: {help_default}]"))

        return " ".join(chunks)

    def _spec_to_row(self, spec: ParameterSpec) -> tuple[str, str, str, str, str]:
        r"""Convert a `ParameterSpec` into `(req, primary, short, type_badge, description)` columns."""
        req_cell = Colors.error("*") if spec.is_required else " "
        if spec.is_positional:
            primary_cell = Colors.cyan(spec.name, bold=True)
            short_cell = ""
        else:
            flag_list = list(spec.option_flags)
            if spec.show_negated_in_help and spec.negated_flag is not None and spec.negated_flag not in flag_list:
                flag_list.append(spec.negated_flag)
            long_flags = [f for f in flag_list if f.startswith("--")]
            short_flags = [f for f in flag_list if not f.startswith("--")]
            primary_cell = ", ".join(Colors.cyan(f, bold=True) for f in long_flags)
            short_cell = ", ".join(Colors.green(f, bold=True) for f in short_flags)

        badge = spec.badge_label if self.show_types else ""
        type_cell = Colors.yellow(badge) if badge else ""
        desc = self._describe_spec(spec, is_option=not spec.is_positional)
        return (req_cell, primary_cell, short_cell, type_cell, desc)

    @staticmethod
    def _flag_pair_to_row(flags: Sequence[str], desc: str) -> tuple[str, str, str, str, str]:
        r"""Convert built-in global/agent flag strings and description into a 5-column row."""
        long_flags = [f for f in flags if f.startswith("--")]
        short_flags = [f for f in flags if not f.startswith("--")]
        primary_cell = ", ".join(Colors.cyan(f, bold=True) for f in long_flags)
        short_cell = ", ".join(Colors.green(f, bold=True) for f in short_flags)
        return (" ", primary_cell, short_cell, "", desc)

    def _render_table_lines(
        self,
        rows: Sequence[tuple[str, str, str, str, str]],
        *,
        avail_width: int,
        lead_indent: int,
    ) -> list[str]:
        r"""Format 5-column rows into aligned, ANSI-wrapped terminal lines within `avail_width`."""
        has_req = any(bool(r[0]) for r in rows)
        max_prim_cap = max(16, avail_width // 2 - 6)
        prim_widths = [Colors.display_width(r[1]) for r in rows]
        fitting_prims = [w for w in prim_widths if w <= max_prim_cap]
        prim_w = max(fitting_prims) if fitting_prims else min(max_prim_cap, max(prim_widths, default=0))
        short_w = max((Colors.display_width(r[2]) for r in rows), default=0)
        type_w = max((Colors.display_width(r[3]) for r in rows), default=0)

        lead = " " * lead_indent
        base_prefix_w = (
            lead_indent
            + (3 if has_req else 0)
            + prim_w
            + ((2 + short_w) if short_w else 0)
            + ((2 + type_w) if type_w else 0)
        )
        min_col = min(self.col_width, max(16, avail_width // 2))
        desc_col = min(max(base_prefix_w + 2, min_col), max(16, avail_width - 20))
        desc_w = max(18, avail_width - desc_col)
        cont_pad = " " * desc_col

        out: list[str] = []
        for req_c, prim_c, short_c, type_c, desc_c in rows:
            p_vis = Colors.display_width(prim_c)
            s_vis = Colors.display_width(short_c)
            t_vis = Colors.display_width(type_c)
            req_part = f"{req_c}  " if has_req else ""

            if p_vis <= prim_w:
                parts = [f"{lead}{req_part}{prim_c}{' ' * (prim_w - p_vis)}"]
                if short_w:
                    parts.append(f"  {short_c}{' ' * (short_w - s_vis)}")
                if type_w:
                    parts.append(f"  {type_c}{' ' * (type_w - t_vis)}")
                prefix = "".join(parts)
                prefix_vis = base_prefix_w
            else:
                compact = "  ".join(c for c in (prim_c, short_c, type_c) if c)
                prefix = f"{lead}{req_part}{compact}"
                prefix_vis = Colors.display_width(prefix)

            if not desc_c:
                out.append(prefix.rstrip())
                continue

            wrapped = Colors.wrap_ansi(desc_c, desc_w)
            if prefix_vis <= desc_col - 2:
                gap = " " * (desc_col - prefix_vis)
                out.append(f"{prefix}{gap}{wrapped[0]}")
                for cont in wrapped[1:]:
                    out.append(f"{cont_pad}{cont}")
            else:
                out.append(prefix.rstrip())
                for cont in wrapped:
                    out.append(f"{cont_pad}{cont}")

        return out

    def _render_section(
        self,
        title: str,
        rows: Sequence[tuple[str, str, str, str, str]],
        *,
        boxed: bool,
        outer_width: int,
    ) -> str:
        r"""Render a single help section either inside a `Colors.box` panel or as an indented section."""
        if boxed:
            lines = self._render_table_lines(rows, avail_width=max(24, outer_width - 4), lead_indent=0)
            return Colors.box(
                lines,
                title=title,
                width=outer_width,
                padding=1,
                box_style=self.box_style,
                border_style=self.PANEL_BORDER_STYLE,
                title_style=self.PANEL_TITLE_STYLE,
            )

        lines = self._render_table_lines(rows, avail_width=outer_width, lead_indent=self.indent)
        heading = Colors.info(Colors.bold(f"{title}:"))
        return "\n".join((heading, *lines))

    @classmethod
    def _strip_markdown_fences(cls, raw: str | Sequence[str]) -> list[str]:
        r"""Convert a Markdown string or command sequence into clean terminal example lines."""
        raw_lines = inspect.cleandoc(raw).splitlines() if isinstance(raw, str) else [str(ln).rstrip() for ln in raw]
        cleaned: list[str] = []
        for line in raw_lines:
            if cls._FENCE_LINE_RE.match(line):
                continue
            rstripped = line.rstrip()
            if not rstripped and (not cleaned or not cleaned[-1]):
                continue
            cleaned.append(rstripped)
        while cleaned and not cleaned[-1]:
            cleaned.pop()
        return cleaned

    def _render_examples_section(
        self,
        raw_examples: str | Sequence[str],
        *,
        boxed: bool,
        outer_width: int,
    ) -> str | None:
        r"""Render terminal usage examples as a boxed panel or indented section."""
        lines = self._strip_markdown_fences(raw_examples)
        if not lines:
            return None
        styled_lines = [Colors.muted(ln) if ln.lstrip().startswith("#") else ln for ln in lines]
        if boxed:
            return Colors.box(
                styled_lines,
                title="📖 Examples",
                width=outer_width,
                padding=1,
                box_style=self.box_style,
                border_style=self.PANEL_BORDER_STYLE,
                title_style=self.PANEL_TITLE_STYLE,
            )
        pad = " " * self.indent
        heading = Colors.info(Colors.bold("📖 Examples:"))
        indented = [f"{pad}{ln}" if ln else "" for ln in styled_lines]
        return "\n".join((heading, *indented))

    def format_help(
        self,
        prog: str,
        *,
        description: str | None = None,
        examples: str | Sequence[str] | None = None,
        epilog: str | None = None,
        scan_plan: ScanPlan | None = None,
        subcommands: Sequence[tuple[str, Sequence[str], str]] = (),
        subcommands_title: str = "💬 Commands",
        has_version: bool = False,
        enable_agent_flags: bool = False,
        agent_mode: bool | None = None,
    ) -> str:
        r"""Render a complete multi-section `--help` screen for a CLI, command group, or command.

        Args:
            prog (str): Program or command path shown in the usage line.
            description (str | None): Introductory summary displayed under the usage line.
            examples (str | Sequence[str] | None): Optional usage examples (Markdown code fences
                are stripped cleanly for terminal display).
            epilog (str | None): Closing notes or links shown at the bottom.
            scan_plan (ScanPlan | None): Compiled [`ScanPlan`][clio.parser.ScanPlan] providing
                positional arguments and options for this command.
            subcommands (Sequence[tuple[str, Sequence[str], str]]): Child command rows as
                `(name, aliases, summary)` tuples.
            subcommands_title (str): Section heading for the subcommands table.
            has_version (bool): Include `-v` / `--version` in the global options section.
            enable_agent_flags (bool): Include the `🤖 Agent options` section.
            agent_mode (bool | None): Override `CLIO_AGENT` compact-layout detection.

        Returns:
            str: Complete formatted help text ending with a newline.
        """
        positionals = scan_plan.positionals if scan_plan is not None else ()
        options = scan_plan.options if scan_plan is not None else ()
        shadowed = scan_plan.flag_map if scan_plan is not None else {}

        use_boxes = self.should_box(agent_mode=agent_mode)
        outer_width = self.effective_width()

        usage = self.format_usage(
            prog,
            positionals=positionals,
            has_options=True,
            has_subcommands=bool(subcommands),
        )
        header_blocks: list[str] = [usage.rstrip("\n")]
        if description and description.strip():
            header_blocks.append(Colors.bold(description.strip()))

        panels: list[str] = []

        ungrouped_pos = [p for p in positionals if p.group is None]
        if ungrouped_pos:
            panels.append(
                self._render_section(
                    "Positional arguments",
                    [self._spec_to_row(p) for p in ungrouped_pos],
                    boxed=use_boxes,
                    outer_width=outer_width,
                )
            )

        ungrouped_opts = [o for o in options if o.group is None]
        if ungrouped_opts:
            panels.append(
                self._render_section(
                    "Options",
                    [self._spec_to_row(o) for o in ungrouped_opts],
                    boxed=use_boxes,
                    outer_width=outer_width,
                )
            )

        grouped: dict[str, list[ParameterSpec]] = {}
        for spec in (*positionals, *options):
            if spec.group is not None:
                grouped.setdefault(spec.group, []).append(spec)

        for group_name, group_specs in grouped.items():
            panels.append(
                self._render_section(
                    group_name,
                    [self._spec_to_row(s) for s in group_specs],
                    boxed=use_boxes,
                    outer_width=outer_width,
                )
            )

        if subcommands:
            sub_rows = [
                (
                    "",
                    Colors.cyan(
                        f"{sub_name} ({', '.join(sub_aliases)})" if sub_aliases else sub_name,
                        bold=True,
                    ),
                    "",
                    "",
                    sub_summary,
                )
                for sub_name, sub_aliases, sub_summary in subcommands
            ]
            panels.append(
                self._render_section(
                    subcommands_title,
                    sub_rows,
                    boxed=use_boxes,
                    outer_width=outer_width,
                )
            )

        global_rows: list[tuple[str, str, str, str, str]] = []
        for flags, desc in ScanPlan.GLOBAL_FLAG_SPECS:
            visible = [flag for flag in flags if flag not in shadowed]
            if visible:
                global_rows.append(self._flag_pair_to_row(visible, desc))
        if has_version:
            ver_flags, ver_desc = ScanPlan.VERSION_FLAG_SPEC
            visible_ver = [flag for flag in ver_flags if flag not in shadowed]
            if visible_ver:
                global_rows.append(self._flag_pair_to_row(visible_ver, ver_desc))

        if global_rows:
            panels.append(
                self._render_section(
                    "🌎 Global options",
                    global_rows,
                    boxed=use_boxes,
                    outer_width=outer_width,
                )
            )

        if enable_agent_flags:
            agent_rows = [
                self._flag_pair_to_row((flag,), desc)
                for flag, desc in ScanPlan.AGENT_FLAG_SPECS
                if flag not in shadowed
            ]
            if agent_rows:
                panels.append(
                    self._render_section(
                        "🤖 Agent options",
                        agent_rows,
                        boxed=use_boxes,
                        outer_width=outer_width,
                    )
                )

        if examples:
            ex_panel = self._render_examples_section(examples, boxed=use_boxes, outer_width=outer_width)
            if ex_panel is not None:
                panels.append(ex_panel)

        body_blocks: list[str] = ["\n\n".join(header_blocks)]
        if panels:
            panel_sep = "\n" if use_boxes else "\n\n"
            body_blocks.append(panel_sep.join(panels))
        if epilog and epilog.strip():
            body_blocks.append(Colors.bold(epilog.strip()))

        return "\n\n".join(body_blocks) + "\n"


HelpFormatter.DEFAULT = HelpFormatter()
