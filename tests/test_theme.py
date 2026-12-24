"""The two themes, light and dark.

site.css names every colour once, in the light theme's token block, and gives each another value in the dark theme's
block; nothing else in the stylesheet may hold a colour, so a rule cannot look right in one theme and wrong in the
other. These tests read the two blocks and check that every colour has its dark value, that text keeps a contrast
of 4.5 to 1 on what it stands on in both themes (3 to 1 for edges), and that every page loads the script that
picks the theme before anything is drawn, and carries the switch.
"""

import re
from pathlib import Path

import pytest

STATIC = Path(__file__).resolve().parents[1] / "localapp" / "static"
SAME_IN_BOTH = {"--blue", "--paper"}       # the brand blue is the brand blue; a scanned page is white paper
COLOUR = re.compile(r"#[0-9a-fA-F]{3,8}\b|\brgba?\(|\bhsla?\(|(?<![-\w])(?:white|black)(?![-\w(])")


def _sheet() -> str:
    return re.sub(r"/\*.*?\*/", "", (STATIC / "site.css").read_text(encoding="utf-8"), flags=re.S)


def _blocks() -> tuple[dict, dict, str]:
    """The light theme's declarations, the dark theme's, and the stylesheet without the two blocks."""
    text = _sheet()
    light = re.search(r":root\s*\{(.*?)\}", text, re.S)
    dark = re.search(r':root\[data-theme="dark"\]\s*\{(.*?)\}', text, re.S)
    assert light and dark, "site.css has a light and a dark token block"

    def declared(block: str) -> dict:
        return {name: value.strip() for name, value in re.findall(r"(--[a-z0-9-]+)\s*:\s*([^;]+);", block)}
    rest = text[:light.start()] + text[light.end():dark.start()] + text[dark.end():]
    return declared(light.group(1)), declared(dark.group(1)), rest


LIGHT, DARK, REST = _blocks()


def colour(name: str, theme: str) -> str:
    """A token's colour in a theme, as #rrggbb, following var() to the token it names."""
    value = (DARK.get(name) if theme == "dark" else None) or LIGHT[name]
    named = re.fullmatch(r"var\((--[a-z0-9-]+)\)", value)
    if named:
        return colour(named.group(1), theme)
    assert re.fullmatch(r"#[0-9a-fA-F]{6}", value), f"{name} is {value}: write a colour here as #rrggbb"
    return value.lower()


def _luminance(hex_colour: str) -> float:
    parts = [int(hex_colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    r, g, b = (c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in parts)
    return 0.2126 * r + 0.7152 * g + 0.0722 * b


def contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_contrast_is_the_usual_measure():
    assert round(contrast("#ffffff", "#000000")) == 21 and contrast("#777777", "#777777") == 1
    assert 4.5 < contrast("#767676", "#ffffff") < 4.6, "the grey everyone knows as the lightest that passes on white"


# --- every colour is in the two blocks, and in both -----------------------------------------------------

def test_every_colour_of_the_light_theme_has_a_dark_value():
    drawn = {name for name, value in LIGHT.items() if COLOUR.search(value) or "brightness(" in value}
    missing = sorted(drawn - set(DARK) - SAME_IN_BOTH)
    assert missing == [], f"give these a value in the dark theme's block too: {missing}"
    assert sorted(set(DARK) - set(LIGHT)) == [], "the dark theme only gives new values to names the light theme has"
    assert not SAME_IN_BOTH & set(DARK), "a colour that is the same in both themes is written once"


def test_each_theme_says_which_scheme_the_browser_draws_its_own_parts_in():
    """color-scheme is what turns the date picker, the scroll bars and the tick boxes dark with the page."""
    text = _sheet()
    assert re.search(r":root\s*\{\s*color-scheme:\s*light;", text)
    assert re.search(r':root\[data-theme="dark"\]\s*\{\s*color-scheme:\s*dark;', text)


def test_no_colour_outside_the_token_blocks():
    """A colour written into a rule would be the same in both themes: light text on a light card, or dark on dark."""
    found = [f"{line.strip()[:90]}" for line in REST.splitlines() if COLOUR.search(line)]
    assert found == [], "name the colour in the token block and give it a dark value"
    assert "prefers-color-scheme" not in REST, "theme.js decides the theme (the switch, else the computer): the sheet has one dark block"
    themed = [line.strip()[:90] for line in REST.splitlines() if "data-theme" in line and ".theme-switch" not in line]
    assert themed == [], "a rule never asks which theme it is in: it takes its colours from the tokens (the switch's two words excepted)"


# --- the pairs: what is written on what -----------------------------------------------------------------

READ = ("--text", "--ink", "--heading", "--muted", "--link", "--quiet-ink", "--bad-ink", "--warn-ink", "--ok-ink", "--new-ink",
        "--info-ink", "--confirm-ink", "--done-ink", "--canceled-ink")                      # everything a line of text is drawn in
STOOD_ON = ("--surface", "--grey-1", "--grey-2", "--band", "--field")                        # a card, the page, a hover, a band, a text box
TEXT_PAIRS = [(ink, ground) for ink in READ for ground in STOOD_ON] + [
    ("--new-ink", "--new-bg"), ("--info-ink", "--info-bg"), ("--confirm-ink", "--confirm-bg"), ("--ok-ink", "--ok-bg"),      # the pills
    ("--done-ink", "--done-bg"), ("--warn-ink", "--warn-bg"), ("--bad-ink", "--bad-bg"),
    ("--ink", "--ok-wash"), ("--ink", "--warn-wash"), ("--ink", "--bad-wash"), ("--bad-ink", "--bad-wash"),                      # the notices
    ("--new-ink", "--warn-wash"), ("--warn-ink", "--warn-wash"), ("--muted", "--warn-wash"),
    ("--link", "--ok-wash"), ("--link", "--warn-wash"), ("--link", "--bad-wash"),
    ("--ink", "--warn-bg"), ("--muted", "--done-bg"),
    ("--btn-ink", "--btn-bg"), ("--btn-ink", "--btn-bg-hover"), ("--disabled-ink", "--disabled-bg"),                          # buttons
    ("--surface", "--ink"), ("--surface", "--bad-edge"),                                     # turned round: the chosen chip, the "Now" mark
]
EDGE_PAIRS = [
    ("--control-line", "--surface"), ("--control-line", "--field"),                          # a text box, a ghost button
    ("--blue-deep", "--surface"), ("--blue-deep", "--grey-1"), ("--blue-deep", "--band"),      # the focus ring, what is picked
    ("--ok-edge", "--ok-wash"), ("--warn-edge", "--warn-wash"), ("--bad-edge", "--bad-wash"),
    ("--warn-edge", "--surface"), ("--bad-edge", "--surface"),
    ("--btn-bg", "--surface"), ("--btn-bg", "--band"),                                       # the primary button stands out from its card
]


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("ink, ground", TEXT_PAIRS, ids=[f"{i[2:]} on {g[2:]}" for i, g in TEXT_PAIRS])
def test_text_reaches_4_5_to_1(theme, ink, ground):
    ratio = contrast(colour(ink, theme), colour(ground, theme))
    assert ratio >= 4.5, f"{theme}: {ink} {colour(ink, theme)} on {ground} {colour(ground, theme)} is {ratio:.2f} to 1"


@pytest.mark.parametrize("theme", ["light", "dark"])
@pytest.mark.parametrize("edge, ground", EDGE_PAIRS, ids=[f"{e[2:]} on {g[2:]}" for e, g in EDGE_PAIRS])
def test_an_edge_reaches_3_to_1(theme, edge, ground):
    ratio = contrast(colour(edge, theme), colour(ground, theme))
    assert ratio >= 3, f"{theme}: {edge} {colour(edge, theme)} on {ground} {colour(ground, theme)} is {ratio:.2f} to 1"


def test_the_dark_theme_is_dark_and_the_light_one_light():
    for ground in STOOD_ON:
        assert _luminance(colour(ground, "dark")) < 0.05 < 0.8 < _luminance(colour(ground, "light")), ground
    assert _luminance(colour("--ink", "dark")) > 0.8 and _luminance(colour("--ink", "light")) < 0.05


# --- the pages ---------------------------------------------------------------------------------------------

@pytest.mark.parametrize("path", ["/", "/day", "/new", "/saved"])
def test_every_page_picks_its_theme_before_it_is_drawn_and_carries_the_switch(web, path):
    page = web.get(path).get_data(as_text=True)
    head = page.split("</head>")[0]
    script = '<script src="/static/js/theme.js"></script>'
    assert script in head, "a plain script in the head: a module would run after the page is drawn, and a dark page would flash white"
    assert head.index(script) < head.index('href="/static/site.css"'), "before the stylesheet"
    assert page.count("data-theme-switch") == 1
    switch = re.search(r"<button[^>]*data-theme-switch[^>]*>(.*?)</button>", page, re.S)
    assert switch and re.sub(r"<[^>]+>", "|", switch.group(1)).strip("|").split("||") == ["Dark", "Light"], \
        "one short word each: a longer one wraps the header at 1200 px when the HealthTrio pill says sign in"
    assert "<html lang=\"en\">" in page, "the server never says the theme: it is this browser's own choice"


def test_the_theme_script_is_served_and_keeps_the_choice_in_the_browser(web):
    answer = web.get("/static/js/theme.js")
    assert answer.status_code == 200
    script = answer.get_data(as_text=True)
    assert 'setAttribute("data-theme"' in script and "localStorage" in script and "prefers-color-scheme: dark" in script
    assert "fetch(" not in script and "XMLHttpRequest" not in script, "the choice never leaves the browser"
