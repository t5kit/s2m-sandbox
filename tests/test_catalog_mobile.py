"""Tests for U-004: catalog pages are usable on a phone screen (REQ-007).

ASM-003 (Q-005) sets the target: readable and usable at a screen width of
360 CSS pixels without horizontal scrolling. There is no browser in the test
suite, so these tests check the page markup and the stylesheet the catalog
pages actually serve for the properties that make the layout fit that width.
"""

import re
from html.parser import HTMLParser

import pytest

from test_catalog import add_tool

PHONE_WIDTH_PX = 360  # ASM-003
ROOT_FONT_PX = 16  # browser default; 1rem = 1em = 16px

# Catalog page variants: full list, search, category filter, empty result.
CATALOG_URLS = [
    "/catalog",
    "/catalog?q=drill",
    "/catalog?category=Garden",
    "/catalog?q=nothing-matches-this",
]

LONG_NAME = "Extra-long-telescopic-hedge-trimmer-with-replacement-blades-and-carry-case"


@pytest.fixture
def tools(app):
    add_tool(app, "Cordless drill", "drill.jpg", "18 V drill.", "Power tools")
    add_tool(app, LONG_NAME, "trimmer.jpg", "A " + "very " * 40 + "long description.", "Garden", "borrowed")


# --- helpers -------------------------------------------------------------


class _PageParser(HTMLParser):
    """Collects meta tags, stylesheet links, inline styles and form controls."""

    def __init__(self):
        super().__init__()
        self.metas = []
        self.stylesheets = []
        self.inline_styles = []
        self.style_blocks = []
        self.controls = []
        self.labels_for = set()
        self._in_style = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if attrs.get("style"):
            self.inline_styles.append((tag, attrs["style"]))
        for attr in ("width", "height"):
            if tag != "img" and attr in attrs:
                self.inline_styles.append((tag, f"{attr}: {attrs[attr]}px"))
        if tag == "meta":
            self.metas.append(attrs)
        elif tag == "link" and attrs.get("rel") == "stylesheet":
            self.stylesheets.append(attrs["href"])
        elif tag == "style":
            self._in_style = True
            self.style_blocks.append("")
        elif tag in ("input", "select", "button"):
            self.controls.append(attrs)
        elif tag == "label" and attrs.get("for"):
            self.labels_for.add(attrs["for"])

    def handle_endtag(self, tag):
        if tag == "style":
            self._in_style = False

    def handle_data(self, data):
        if self._in_style:
            self.style_blocks[-1] += data


def parse_page(response):
    assert response.status_code == 200
    parser = _PageParser()
    parser.feed(response.get_data(as_text=True))
    return parser


def parse_css(text):
    """Return a list of (media_query or None, selectors, {property: value}).

    Supports plain rules and one level of @media nesting, which is all the
    project's plain CSS uses.
    """
    text = re.sub(r"/\*.*?\*/", "", text, flags=re.S)
    rules = []
    pos = 0
    while True:
        brace = text.find("{", pos)
        if brace == -1:
            break
        prelude = text[pos:brace].strip()
        if prelude.startswith("@media"):
            depth, i = 1, brace + 1
            while depth:
                depth += {"{": 1, "}": -1}.get(text[i], 0)
                i += 1
            for _, selectors, decls in parse_css(text[brace + 1 : i - 1]):
                rules.append((prelude[len("@media") :].strip(), selectors, decls))
            pos = i
            continue
        end = text.index("}", brace)
        decls = {}
        for decl in text[brace + 1 : end].split(";"):
            if ":" in decl:
                prop, value = decl.split(":", 1)
                decls[prop.strip().lower()] = value.strip().lower()
        selectors = [s.strip() for s in prelude.split(",")]
        rules.append((None, selectors, decls))
        pos = end + 1
    return rules


def to_px(value):
    """Convert an absolute CSS length to px; None for relative or unknown values."""
    m = re.fullmatch(r"(-?[\d.]+)(px|rem|em|pt|cm|mm|in)?", value.strip())
    if not m:
        return None
    number, unit = float(m.group(1)), m.group(2) or "px"
    factor = {"px": 1, "rem": ROOT_FONT_PX, "em": ROOT_FONT_PX, "pt": 4 / 3,
              "cm": 96 / 2.54, "mm": 96 / 25.4, "in": 96}[unit]
    return number * factor


def media_applies_at(media, width_px):
    """True if a media query (None = no query) applies at the given viewport width."""
    if media is None:
        return True
    for kind, value in re.findall(r"\((min|max)-width:\s*([^)]+)\)", media):
        limit = to_px(value)
        if kind == "max" and width_px > limit:
            return False
        if kind == "min" and width_px < limit:
            return False
    return True


def rules_at(rules, width_px):
    return [(sel, decls) for media, sel, decls in rules if media_applies_at(media, width_px)]


def declarations_for(rules, selector, width_px):
    """Merged declarations of every rule naming `selector` that applies at that width."""
    merged = {}
    for selectors, decls in rules_at(rules, width_px):
        if selector in selectors:
            merged.update(decls)
    return merged


@pytest.fixture
def stylesheets(client, tools):
    """Parsed CSS of every stylesheet linked or embedded in the catalog pages."""
    texts = {}
    for url in CATALOG_URLS:
        page = parse_page(client.get(url))
        for href in page.stylesheets:
            if href not in texts:
                response = client.get(href)
                assert response.status_code == 200, href
                texts[href] = response.get_data(as_text=True)
        for i, block in enumerate(page.style_blocks):
            texts[f"{url}#style{i}"] = block
    assert texts, "catalog pages link no stylesheet"
    return [rule for text in texts.values() for rule in parse_css(text)]


# --- REQ-007 criterion 1: responsive viewport meta tag --------------------


@pytest.mark.parametrize("url", CATALOG_URLS)
def test_req007_catalog_page_has_responsive_viewport_meta_tag(client, tools, url):
    page = parse_page(client.get(url))
    viewports = [m for m in page.metas if m.get("name") == "viewport"]
    assert len(viewports) == 1
    content = {
        k.strip(): v.strip()
        for k, v in (part.split("=", 1) for part in viewports[0]["content"].split(","))
    }
    assert content.get("width") == "device-width"
    assert content.get("initial-scale") == "1"
    # Users must still be able to zoom in to read.
    assert content.get("user-scalable", "yes") not in ("no", "0")


# --- REQ-007 criterion 2: no horizontal scrolling at 360 CSS pixels ------


def test_req007_no_fixed_width_wider_than_phone_screen(stylesheets):
    """No rule that applies at 360px forces an element wider than the screen."""
    for selectors, decls in rules_at(stylesheets, PHONE_WIDTH_PX):
        for prop in ("width", "min-width", "flex-basis"):
            if prop in decls:
                px = to_px(decls[prop])
                assert px is None or px <= PHONE_WIDTH_PX, (selectors, prop, decls[prop])
        assert decls.get("white-space") not in ("nowrap", "pre"), selectors
        assert decls.get("overflow-x") != "scroll", selectors


@pytest.mark.parametrize("url", CATALOG_URLS)
def test_req007_catalog_markup_sets_no_fixed_widths(client, tools, url):
    page = parse_page(client.get(url))
    for tag, style in page.inline_styles:
        for prop, value in re.findall(r"(?:^|;)\s*((?:min-)?width)\s*:\s*([^;]+)", style):
            px = to_px(value)
            assert px is None or px <= PHONE_WIDTH_PX, (tag, style)


def test_req007_padding_and_borders_stay_inside_element_widths(stylesheets):
    decls = declarations_for(stylesheets, "*", PHONE_WIDTH_PX)
    assert decls.get("box-sizing") == "border-box"


def test_req007_tool_photos_shrink_to_fit_screen(stylesheets):
    img = declarations_for(stylesheets, "img", PHONE_WIDTH_PX)
    photo = {**img, **declarations_for(stylesheets, ".tool-photo", PHONE_WIDTH_PX)}
    max_width = photo.get("max-width")
    assert max_width == "100%" or (to_px(max_width) or 10**6) <= PHONE_WIDTH_PX
    assert photo.get("height") == "auto"
    assert img.get("max-width") == "100%"


def test_req007_long_tool_names_and_descriptions_wrap(stylesheets, client):
    body = declarations_for(stylesheets, "body", PHONE_WIDTH_PX)
    assert body.get("overflow-wrap") in ("break-word", "anywhere") or body.get(
        "word-break"
    ) == "break-word"
    # The long name is shown as text, not cut off or hidden.
    assert LONG_NAME in client.get("/catalog").get_data(as_text=True)


def test_req007_header_wraps_on_narrow_screens(stylesheets):
    header = declarations_for(stylesheets, "header", PHONE_WIDTH_PX)
    assert header.get("display") == "flex"
    assert header.get("flex-wrap") == "wrap"


# --- REQ-007 criterion 3: readable content and usable controls -----------


def test_req007_text_is_readable_at_phone_width(stylesheets):
    """Text keeps at least the browser's default size; nothing is shrunk below 14px."""
    body = declarations_for(stylesheets, "body", PHONE_WIDTH_PX)
    assert to_px(body.get("font-size", "1rem")) >= ROOT_FONT_PX
    for selectors, decls in rules_at(stylesheets, PHONE_WIDTH_PX):
        if "font-size" in decls:
            px = to_px(decls["font-size"])
            assert px is None or px >= 14, (selectors, decls["font-size"])
        assert decls.get("display") != "none", selectors
        assert decls.get("visibility") != "hidden", selectors


@pytest.mark.parametrize("url", CATALOG_URLS)
def test_req007_search_and_filter_controls_are_labelled(client, tools, url):
    page = parse_page(client.get(url))
    names = {c.get("name") for c in page.controls}
    assert {"q", "category"} <= names
    for control in page.controls:
        if control.get("name") in ("q", "category"):
            assert control.get("id") in page.labels_for, control
    assert any(
        c.get("type") == "submit" or (c.get("type") is None and "name" not in c)
        for c in page.controls
    )


def test_req007_search_form_wraps_and_controls_fit_screen(stylesheets):
    form = declarations_for(stylesheets, ".catalog-search", PHONE_WIDTH_PX)
    assert form.get("display") == "flex"
    assert form.get("flex-wrap") == "wrap" or form.get("flex-direction") == "column"
    for control in ("input", "select", "button"):
        decls = declarations_for(stylesheets, f".catalog-search {control}", PHONE_WIDTH_PX)
        assert decls.get("max-width") == "100%", control
        assert decls.get("width") == "100%", control


def test_req007_controls_are_large_enough_to_use_by_touch(stylesheets):
    for control in ("input", "select", "button"):
        decls = declarations_for(stylesheets, f".catalog-search {control}", PHONE_WIDTH_PX)
        # 16px text avoids automatic zoom on focus in mobile browsers.
        assert to_px(decls.get("font-size", "0")) >= ROOT_FONT_PX, control
        assert to_px(decls.get("min-height", "0")) >= 44, control


def test_req007_full_width_controls_only_on_narrow_screens(stylesheets):
    """The stacked layout is for phones; wide screens keep controls on one row."""
    decls = declarations_for(stylesheets, ".catalog-search input", 1024)
    assert decls.get("width") != "100%"
