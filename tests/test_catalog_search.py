"""Tests for U-003: searching the catalog by name and filtering by category (REQ-006).

Search and filter are public (ASM-002, Q-004) and use a plain HTML form with
GET parameters `q` (name) and `category`.
"""

from html.parser import HTMLParser

import pytest

from test_catalog import add_tool, parse_catalog

TOOLS = [
    ("Hedge trimmer", "Garden"),
    ("Cordless drill", "Power tools"),
    ("Hammer drill", "Power tools"),
    ("Claw hammer", "Hand tools"),
    ("DRILL bit set", "Hand tools"),
    ("Step ladder", "Ladders"),
    ("Pressure washer", "Cleaning"),
    ("Wheelbarrow", "Other"),
]


@pytest.fixture
def tools(app):
    """Map of tool name to id."""
    return {
        name: add_tool(app, name, "photo.jpg", f"A {name.lower()}.", category)
        for name, category in TOOLS
    }


def shown_names(response):
    return {t["text"]["tool-name"].strip() for t in parse_catalog(response).values()}


class _FormParser(HTMLParser):
    """Collects the search form's method, action, inputs and select options."""

    def __init__(self):
        super().__init__()
        self.form = None
        self.inputs = {}
        self.options = []
        self._in_form = False

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        if tag == "form" and "catalog-search" in (attrs.get("class") or "").split():
            self.form = attrs
            self._in_form = True
        elif self._in_form and tag in ("input", "select"):
            self.inputs[attrs.get("name")] = attrs
        elif self._in_form and tag == "option":
            self.options.append(attrs)

    def handle_endtag(self, tag):
        if tag == "form":
            self._in_form = False


def parse_form(response):
    parser = _FormParser()
    parser.feed(response.get_data(as_text=True))
    return parser


# REQ-006: Searching for a word shows only tools whose name contains that
# word, ignoring case.
@pytest.mark.parametrize("query", ["drill", "DRILL", "Drill", "dRiLl"])
def test_req006_search_shows_only_tools_whose_name_contains_the_word_ignoring_case(
    client, tools, query
):
    response = client.get("/catalog", query_string={"q": query})
    assert shown_names(response) == {"Cordless drill", "Hammer drill", "DRILL bit set"}


def test_req006_search_matches_part_of_a_name(client, tools):
    response = client.get("/catalog", query_string={"q": "barr"})
    assert shown_names(response) == {"Wheelbarrow"}


def test_req006_search_ignores_case_for_non_ascii_letters(app, client):
    add_tool(app, "Élagueuse", "photo.jpg", "A pruner.", "Garden")
    add_tool(app, "Rake", "photo.jpg", "A rake.", "Garden")
    response = client.get("/catalog", query_string={"q": "élag"})
    assert shown_names(response) == {"Élagueuse"}


@pytest.mark.parametrize("query", ["%", "_", "dr_ll"])
def test_req006_search_treats_wildcard_characters_literally(client, tools, query):
    response = client.get("/catalog", query_string={"q": query})
    assert shown_names(response) == set()


def test_req006_empty_search_shows_every_tool(client, tools):
    response = client.get("/catalog", query_string={"q": "   "})
    assert shown_names(response) == set(tools)


def test_req006_search_box_keeps_the_searched_word(client, tools):
    form = parse_form(client.get("/catalog", query_string={"q": "drill"}))
    assert form.inputs["q"]["value"] == "drill"


# REQ-006: A search that matches nothing shows an empty result with a
# message, not an error.
def test_req006_search_matching_nothing_shows_empty_result_with_message(client, tools):
    response = client.get("/catalog", query_string={"q": "chainsaw"})
    assert response.status_code == 200
    assert shown_names(response) == set()
    assert "No tools match your search." in response.get_data(as_text=True)


# REQ-006: Choosing a category shows only tools in that category.
@pytest.mark.parametrize(
    "category, expected",
    [
        ("Garden", {"Hedge trimmer"}),
        ("Power tools", {"Cordless drill", "Hammer drill"}),
        ("Hand tools", {"Claw hammer", "DRILL bit set"}),
        ("Ladders", {"Step ladder"}),
        ("Cleaning", {"Pressure washer"}),  # U-027
        ("Other", {"Wheelbarrow"}),
    ],
)
def test_req006_category_filter_shows_only_tools_in_that_category(
    client, tools, category, expected
):
    response = client.get("/catalog", query_string={"category": category})
    assert shown_names(response) == expected


def test_req006_category_filter_offers_all_and_every_category(client):
    form = parse_form(client.get("/catalog"))
    assert form.form is not None
    assert form.form.get("method", "get").lower() == "get"
    assert [o.get("value") for o in form.options] == [
        "", "Garden", "Power tools", "Hand tools", "Ladders", "Cleaning", "Other"
    ]


def test_req006_chosen_category_stays_selected(client, tools):
    form = parse_form(client.get("/catalog", query_string={"category": "Ladders"}))
    selected = [o.get("value") for o in form.options if "selected" in o]
    assert selected == ["Ladders"]


def test_req006_empty_category_shows_every_tool(client, tools):
    response = client.get("/catalog", query_string={"category": ""})
    assert shown_names(response) == set(tools)


def test_req006_unknown_category_is_ignored(client, tools):
    response = client.get("/catalog", query_string={"category": "Kitchen"})
    assert response.status_code == 200
    assert shown_names(response) == set(tools)


def test_req006_category_with_no_tools_shows_message(app, client):
    add_tool(app, "Rake", "photo.jpg", "A rake.", "Garden")
    response = client.get("/catalog", query_string={"category": "Ladders"})
    assert shown_names(response) == set()
    assert "No tools match your search." in response.get_data(as_text=True)


# REQ-006: Search and category filter can be combined.
def test_req006_search_and_category_filter_combined(client, tools):
    response = client.get("/catalog", query_string={"q": "drill", "category": "Power tools"})
    assert shown_names(response) == {"Cordless drill", "Hammer drill"}
    response = client.get("/catalog", query_string={"q": "drill", "category": "Hand tools"})
    assert shown_names(response) == {"DRILL bit set"}


def test_req006_combined_search_matching_nothing_shows_message(client, tools):
    response = client.get("/catalog", query_string={"q": "ladder", "category": "Garden"})
    assert response.status_code == 200
    assert shown_names(response) == set()
    assert "No tools match your search." in response.get_data(as_text=True)


# REQ-006, ASM-002: Search and filter work for visitors who are not logged in.
def test_req006_visitor_not_logged_in_can_search_and_filter(app, tools):
    visitor = app.test_client(use_cookies=False)
    page = visitor.get("/catalog")
    form = parse_form(page)
    assert "q" in form.inputs and "category" in form.inputs
    response = visitor.get("/catalog", query_string={"q": "hammer", "category": "Hand tools"})
    assert response.status_code == 200
    assert shown_names(response) == {"Claw hammer"}
