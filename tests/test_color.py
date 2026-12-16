r"""Unit tests for `clio.color` (`Colors`, `Style`, `BoxStyle`, ANSI wrapping, and `Colors.box`)."""

import pytest

from clio.color import BoxStyle, Colors, Style


def test_colors_cannot_be_instantiated() -> None:
    with pytest.raises(TypeError, match="cannot be instantiated"):
        Colors()


def test_colors_wrap_and_env_detection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    assert Colors._detect_color_support() is False
    monkeypatch.delenv("NO_COLOR")
    monkeypatch.setenv("FORCE_COLOR", "1")
    assert Colors._detect_color_support() is True
    monkeypatch.delenv("FORCE_COLOR")
    monkeypatch.setenv("TERM", "dumb")
    assert Colors._detect_color_support() is False
    monkeypatch.delenv("TERM")
    assert isinstance(Colors._detect_color_support(), bool)

    monkeypatch.setattr(Colors, "ENABLED", True)
    styled = Colors.wrap("warning", Colors.BOLD, Colors.BOLD_RED)
    assert styled == f"{Colors.BOLD}{Colors.BOLD_RED}warning{Colors.RESET}"
    assert Colors.wrap("plain") == "plain"
    assert Colors.wrap("", Colors.BOLD) == ""
    assert Colors.wrap("x", "") == "x"

    monkeypatch.setattr(Colors, "ENABLED", False)
    assert Colors.wrap("warning", Colors.BOLD_RED) == "warning"


def test_colors_ergonomic_helpers_and_palettes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Colors, "ENABLED", True)

    assert Colors.bold("hi") == f"{Colors.BOLD}hi{Colors.RESET}"
    assert Colors.dim("hi") == f"{Colors.DIM}hi{Colors.RESET}"
    assert Colors.italic("hi") == f"{Colors.ITALIC}hi{Colors.RESET}"
    assert Colors.underline("hi") == f"{Colors.UNDERLINE}hi{Colors.RESET}"
    assert Colors.strikethrough("hi") == f"{Colors.STRIKETHROUGH}hi{Colors.RESET}"
    assert Colors.black("b") != "b" and Colors.black("b", bold=True) != "b"
    assert Colors.red("err") == f"{Colors.RED}err{Colors.RESET}"
    assert Colors.red("err", bold=True) == f"{Colors.BOLD_RED}err{Colors.RESET}"
    assert Colors.green("g") != "g" and Colors.green("ok", bold=True) == f"{Colors.BOLD_GREEN}ok{Colors.RESET}"
    assert Colors.yellow("warn") == f"{Colors.YELLOW}warn{Colors.RESET}" and Colors.yellow("y", bold=True) != "y"
    assert Colors.blue("info") == f"{Colors.BLUE}info{Colors.RESET}" and Colors.blue("bl", bold=True) != "bl"
    assert Colors.magenta("tag") == f"{Colors.MAGENTA}tag{Colors.RESET}" and Colors.magenta("m", bold=True) != "m"
    assert Colors.cyan("c") != "c" and Colors.cyan("hl", bold=True) == f"{Colors.BOLD_CYAN}hl{Colors.RESET}"
    assert Colors.white("txt") == f"{Colors.WHITE}txt{Colors.RESET}" and Colors.white("w", bold=True) != "w"
    assert Colors.gray("dimmed") == f"{Colors.GRAY}dimmed{Colors.RESET}" and Colors.gray("gr", bold=True) != "gr"

    assert Colors.success("done") == f"{Colors.BOLD_GREEN}done{Colors.RESET}"
    assert Colors.warning("careful") == f"{Colors.BOLD_YELLOW}careful{Colors.RESET}"
    assert Colors.error("failed") == f"{Colors.BOLD_RED}failed{Colors.RESET}"
    assert Colors.info("note") == f"{Colors.BOLD_CYAN}note{Colors.RESET}"
    assert Colors.muted("subtle") == f"{Colors.DIM}subtle{Colors.RESET}"

    composed = Colors.style("alert", fg=Colors.RED, bg=Colors.BG_WHITE, bold=True, underline=True)
    assert composed == f"{Colors.BOLD}{Colors.UNDERLINE}{Colors.RED}{Colors.BG_WHITE}alert{Colors.RESET}"
    assert Colors.style("x") == "x"
    assert Colors.style(
        "x",
        fg=Colors.RED,
        bg=Colors.BG_BLACK,
        bold=True,
        dim=True,
        italic=True,
        underline=True,
        blink=True,
        reverse=True,
        hidden=True,
        strikethrough=True,
    ).startswith("\033[")

    assert Colors.fg256(208) == "\033[38;5;208m"
    assert Colors.bg256(235) == "\033[48;5;235m"
    assert Colors.rgb(255, 85, 0) == "\033[38;2;255;85;0m"
    assert Colors.rgb(0, 128, 255, background=True) == "\033[48;2;0;128;255m"
    assert Colors.hex("#ff5500") == "\033[38;2;255;85;0m"
    assert Colors.hex("f50") == "\033[38;2;255;85;0m"

    for bad_call in (
        lambda: Colors.fg256(300),
        lambda: Colors.bg256(-1),
        lambda: Colors.rgb(256, 0, 0),
        lambda: Colors.hex("#zzzzzz"),
        lambda: Colors.hex("#12345"),
    ):
        with pytest.raises(ValueError):
            bad_call()

    assert Colors.strip_ansi(composed) == "alert"
    assert Colors.visible_len(composed) == 5
    assert Colors.strip_ansi("no ansi") == "no ansi"

    full_style = Style(
        fg=Colors.RED,
        bg=Colors.BG_BLUE,
        bold=True,
        dim=True,
        italic=True,
        underline=True,
        blink=True,
        reverse=True,
        hidden=True,
        strikethrough=True,
    )
    assert full_style("x").startswith("\033[") and full_style("") == ""
    base_style = Style(fg=Colors.CYAN, bold=True)
    accent_style = base_style | Style(underline=True)
    assert accent_style("header") == f"{Colors.BOLD}{Colors.UNDERLINE}{Colors.CYAN}header{Colors.RESET}"
    with pytest.raises(AttributeError):
        base_style.bold = False  # ty: ignore[invalid-assignment]


def test_display_width_wrap_ansi_and_box_presets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(Colors, "ENABLED", True)

    assert Colors.display_width("\x1b[1;36m💬 Commands\x1b[0m") == 11
    assert Colors.display_width("e\u0301\x07") == 1
    styled_long = Colors.cyan("A" * 28, bold=True) + " " + Colors.muted("[env: MY_LONG_VAR]")
    wrapped = Colors.wrap_ansi(styled_long, 20)
    assert len(wrapped) >= 3
    assert all(Colors.display_width(ln) <= 20 for ln in wrapped)
    assert any("[env: MY_LONG_VAR]" in Colors.strip_ansi(ln) for ln in wrapped)
    assert Colors.wrap_ansi("", 20) == [""]
    assert Colors.wrap_ansi("line1\n\nline2", 20) == ["line1", "", "line2"]

    for preset in (BoxStyle.ROUNDED, BoxStyle.SQUARE, BoxStyle.HEAVY, BoxStyle.DOUBLE, BoxStyle.ASCII):
        for align in ("left", "center", "right"):
            panel = Colors.box(
                [Colors.green("ready"), "🌎 status ok"],
                title="Very Long Panel Header Title",
                width=24,
                box_style=preset,
                border_style=Style(fg=Colors.CYAN, dim=True),
                title_style=Style(fg=Colors.CYAN, bold=True),
                align=align,
            )
            assert {Colors.display_width(ln) for ln in panel.splitlines()} == {24}

    auto_panel = Colors.box("Auto-sized content", title="Info", max_width=60)
    assert len({Colors.display_width(ln) for ln in auto_panel.splitlines()}) == 1
    assert Colors.box("No title box").startswith("╭─")
