"""Acceptance checks for the design tokens in specs/004-web.md (WCAG 2.2 AA, both themes)."""

import re
from pathlib import Path

from backend.app.features.web import app as web_app

WEB_DIR = Path(web_app.__file__).parent
CSS = (WEB_DIR / "static" / "app.css").read_text()

TOKEN_PAIRS: list[tuple[str, str, float]] = [
    ("--text", "--bg", 4.5),
    ("--text", "--surface", 4.5),
    ("--text-muted", "--bg", 4.5),
    ("--accent-text", "--accent", 4.5),
    ("--danger", "--bg", 4.5),
    ("--ok", "--bg", 4.5),
    ("--warn", "--bg", 4.5),
    ("--accent", "--bg", 4.5),
    ("--accent", "--surface", 4.5),
    ("--text-muted", "--surface", 4.5),
    ("--ok", "--surface", 4.5),
    ("--warn", "--surface", 4.5),
    ("--border", "--bg", 3.0),
    ("--border", "--surface", 3.0),
    ("--focus", "--bg", 3.0),
    ("--focus", "--surface", 3.0),
]
TOKENS = [
    "--bg",
    "--surface",
    "--text",
    "--text-muted",
    "--accent",
    "--accent-text",
    "--danger",
    "--ok",
    "--warn",
    "--border",
    "--focus",
]


def _block(opening: str) -> str:
    """The body of the first `{ ... }` after `opening`, balanced over one nested level."""
    start = CSS.index(opening)
    depth = 0
    for position in range(CSS.index("{", start), len(CSS)):
        depth += CSS[position] == "{"
        depth -= CSS[position] == "}"
        if depth == 0:
            return CSS[CSS.index("{", start) + 1 : position]
    raise AssertionError(f"unbalanced block after {opening}")


def _tokens(block: str) -> dict[str, str]:
    return dict(re.findall(r"(--[a-z-]+)\s*:\s*([^;]+);", block))


def light() -> dict[str, str]:
    return _tokens(_block(":root"))


def dark() -> dict[str, str]:
    media = _block("@media (prefers-color-scheme: dark)")
    return _tokens(media)


def _channel(value: int) -> float:
    srgb = value / 255
    return srgb / 12.92 if srgb <= 0.03928 else ((srgb + 0.055) / 1.055) ** 2.4


def luminance(colour: str) -> float:
    red, green, blue = (int(colour[i : i + 2], 16) for i in (1, 3, 5))
    return 0.2126 * _channel(red) + 0.7152 * _channel(green) + 0.0722 * _channel(blue)


def ratio(first: str, second: str) -> float:
    high, low = sorted((luminance(first), luminance(second)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_every_token_is_six_digit_hex_in_both_themes() -> None:
    for name, theme in (("light", light()), ("dark", dark())):
        assert sorted(theme) == sorted(TOKENS), name
        for token, value in theme.items():
            assert re.fullmatch(r"#[0-9a-fA-F]{6}", value.strip()), (name, token, value)


def test_token_pairs_meet_wcag_aa_in_both_themes() -> None:
    for name, theme in (("light", light()), ("dark", dark())):
        for foreground, background, minimum in TOKEN_PAIRS:
            found = ratio(theme[foreground].strip(), theme[background].strip())
            assert found >= minimum, f"{name} {foreground} on {background}: {found:.2f}"


def _rules(selector: str) -> str:
    return "\n".join(re.findall(rf"(?m)^{re.escape(selector)}\s*\{{([^}}]*)\}}", CSS))


def test_focus_visible_outline_and_target_size_rules_present() -> None:
    focus = _rules(":focus-visible")
    width = re.search(r"outline:\s*(\d+)px\s+solid\s+var\(--focus\)", focus)
    assert width is not None and int(width.group(1)) >= 2
    targets = _rules("button,\ninput,\nselect,\ntextarea,\nnav a")
    assert re.search(r"min-height:\s*(2[4-9]|[3-9]\d)px", targets)
    assert re.search(r"min-width:\s*(2[4-9]|[3-9]\d)px", targets)


def test_layout_has_viewport_meta_and_no_fixed_width_over_360px() -> None:
    for template in (WEB_DIR / "templates").glob("*.html"):
        text = template.read_text()
        if "<html" in text:
            assert '<meta name="viewport" content="width=device-width, initial-scale=1">' in text
    assert "overflow-wrap: anywhere" in _rules("main")
    for template in (WEB_DIR.parent / "web").parent.glob("*/templates/*.html"):
        for style in re.findall(r'style="([^"]*)"', template.read_text()):
            for size in re.findall(r"width\s*:\s*(\d+(?:\.\d+)?)px", style):
                assert float(size) <= 360, template.name
    for match in re.finditer(r"(?<![-\w])(min-width|width)\s*:\s*([\d.]+)(px|rem|em)", CSS):
        size = float(match.group(2)) * (1 if match.group(3) == "px" else 16)
        assert size <= 360, match.group(0)
