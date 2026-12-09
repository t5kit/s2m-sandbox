"""Tests for U-002: the public tool catalog (REQ-005).

Tools are inserted directly into the database, because there are no screens
for adding tools (ASM-001, Q-003).
"""

import re
import sqlite3
from html.parser import HTMLParser

import pytest

from app import create_app
from app.db import get_db
from app.tools import CATEGORIES, STATUSES

TOOLS = [
    ("Hedge trimmer", "hedge-trimmer.jpg", "Electric trimmer for hedges.", "Garden", "available"),
    ("Cordless drill", "drill.jpg", "18 V drill with two batteries.", "Power tools", "reserved"),
    ("Claw hammer", "hammer.jpg", "Steel hammer, 450 g.", "Hand tools", "borrowed"),
    ("Step ladder", "ladder.jpg", "Aluminium ladder, 5 steps.", "Ladders", "in_repair"),
    ("Wheelbarrow", "wheelbarrow.jpg", "Large wheelbarrow, 90 litres.", "Other", "available"),
]


def add_tool(app, name, photo, description, category, status="available"):
    with app.app_context():
        conn = get_db()
        cur = conn.execute(
            "INSERT INTO tools (name, photo, description, category, status)"
            " VALUES (?, ?, ?, ?, ?)",
            (name, photo, description, category, status),
        )
        conn.commit()
        return cur.lastrowid


class _CatalogParser(HTMLParser):
    """Collects each tool entry of the catalog page as a dict."""

    def __init__(self):
        super().__init__()
        self.tools = []
        self._current = None
        self._field = None

    def handle_starttag(self, tag, attrs):
        attrs = dict(attrs)
        classes = (attrs.get("class") or "").split()
        if tag == "li" and "tool" in classes:
            self._current = {"id": int(attrs["data-tool-id"]), "text": {}, "classes": {}}
            self.tools.append(self._current)
        elif self._current is not None:
            if tag == "img" and "tool-photo" in classes:
                self._current["photo"] = attrs.get("src")
            for field in ("tool-name", "tool-description", "tool-category", "availability"):
                if field in classes:
                    self._field = field
                    self._current["classes"][field] = classes
                    self._current["text"][field] = ""

    def handle_endtag(self, tag):
        if tag == "li":
            self._current = None
        self._field = None

    def handle_data(self, data):
        if self._current is not None and self._field:
            self._current["text"][self._field] += data


def parse_catalog(response):
    assert response.status_code == 200
    parser = _CatalogParser()
    parser.feed(response.get_data(as_text=True))
    return {t["id"]: t for t in parser.tools}


@pytest.fixture
def tool_ids(app):
    return [add_tool(app, *tool) for tool in TOOLS]


# REQ-005: The catalog page lists every tool in the database.
def test_req005_catalog_lists_every_tool_in_the_database(client, tool_ids):
    shown = parse_catalog(client.get("/catalog"))
    assert set(shown) == set(tool_ids)
    names = {t["text"]["tool-name"].strip() for t in shown.values()}
    assert names == {t[0] for t in TOOLS}


def test_req005_catalog_with_no_tools_shows_an_empty_page(client):
    response = client.get("/catalog")
    assert parse_catalog(response) == {}
    assert "no tools" in response.get_data(as_text=True)


# REQ-005: Each tool shows a photo, a short description, its category and
# whether it is available right now.
def test_req005_each_tool_shows_photo_description_category_and_availability(client, tool_ids):
    shown = parse_catalog(client.get("/catalog"))
    for tool_id, (name, photo, description, category, _status) in zip(tool_ids, TOOLS):
        entry = shown[tool_id]
        assert entry["photo"] == f"/static/photos/{photo}"
        assert entry["text"]["tool-description"].strip() == description
        assert category in entry["text"]["tool-category"]
        assert "availability" in entry["text"]


# REQ-005: Every tool has exactly one category out of Garden, Power tools,
# Hand tools, Ladders, Cleaning, Other.
def test_req005_categories_are_the_six_named_ones():
    assert CATEGORIES == (
        "Garden", "Power tools", "Hand tools", "Ladders", "Cleaning", "Other"
    )


@pytest.mark.parametrize(
    "category", ["Garden", "Power tools", "Hand tools", "Ladders", "Cleaning", "Other"]
)
def test_req005_tool_can_have_each_allowed_category(app, client, category):
    tool_id = add_tool(app, "Thing", "thing.jpg", "A thing.", category)
    shown = parse_catalog(client.get("/catalog"))
    assert shown[tool_id]["text"]["tool-category"].strip() == f"Category: {category}"


# REQ-005 (U-027): a database created before Cleaning was a category is
# rebuilt at start-up so it accepts Cleaning tools, keeping every tool.
def test_req005_existing_database_accepts_cleaning_tools(db_path):
    config = {"TESTING": True, "DATABASE": db_path, "SECRET_KEY": "test-only-key"}
    create_app(config)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        "DROP TABLE tools;"
        "CREATE TABLE tools (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " name TEXT NOT NULL, photo TEXT NOT NULL, description TEXT NOT NULL,"
        " category TEXT NOT NULL CHECK ("
        "  category IN ('Garden', 'Power tools', 'Hand tools', 'Ladders', 'Other')),"
        " status TEXT NOT NULL DEFAULT 'available' CHECK ("
        "  status IN ('available', 'reserved', 'borrowed', 'in_repair')));"
        "INSERT INTO tools (id, name, photo, description, category, status)"
        " VALUES (5, 'Drill', 'd.jpg', 'Drill.', 'Power tools', 'borrowed');"
    )
    conn.close()

    app = create_app(config)

    with app.app_context():
        conn = get_db()
        row = conn.execute("SELECT * FROM tools WHERE id = 5").fetchone()
        assert tuple(row) == (5, "Drill", "d.jpg", "Drill.", "Power tools", "borrowed")
    cleaning_id = add_tool(app, "Pressure washer", "pw.jpg", "Washer.", "Cleaning")
    with pytest.raises(sqlite3.IntegrityError):
        add_tool(app, "Pan", "pan.jpg", "A pan.", "Kitchen")
    shown = parse_catalog(app.test_client().get("/catalog"))
    assert set(shown) == {5, cleaning_id}
    assert shown[cleaning_id]["text"]["tool-category"].strip() == "Category: Cleaning"


@pytest.mark.parametrize("category", ["Kitchen", "garden", "", None])
def test_req005_tool_with_another_category_is_rejected(app, category):
    with pytest.raises(sqlite3.IntegrityError):
        add_tool(app, "Thing", "thing.jpg", "A thing.", category)


def test_req005_tool_has_a_single_category_column(app):
    with app.app_context():
        columns = [row["name"] for row in get_db().execute("PRAGMA table_info(tools)")]
    assert [c for c in columns if re.search("categor", c)] == ["category"]


# REQ-005: A visitor who is not logged in can open the catalog and see all tools.
def test_req005_visitor_not_logged_in_sees_all_tools(app, tool_ids):
    # A fresh client without cookies is a visitor who never logged in.
    visitor = app.test_client(use_cookies=False)
    response = visitor.get("/catalog")
    assert response.status_code == 200
    assert set(parse_catalog(response)) == set(tool_ids)


def test_req005_catalog_is_linked_from_every_page(client):
    body = client.get("/").get_data(as_text=True)
    assert 'href="/catalog"' in body


# REQ-005: A tool that is reserved, borrowed or in repair is not shown as available.
@pytest.mark.parametrize("status", ["reserved", "borrowed", "in_repair"])
def test_req005_unavailable_tool_is_not_shown_as_available(app, client, status):
    tool_id = add_tool(app, "Drill", "drill.jpg", "A drill.", "Power tools", status)
    entry = parse_catalog(client.get("/catalog"))[tool_id]
    assert "unavailable" in entry["classes"]["availability"]
    assert "available" not in entry["classes"]["availability"]
    assert entry["text"]["availability"].strip().startswith("Not available")


def test_req005_available_tool_is_shown_as_available(app, client):
    tool_id = add_tool(app, "Rake", "rake.jpg", "A rake.", "Garden", "available")
    entry = parse_catalog(client.get("/catalog"))[tool_id]
    assert "available" in entry["classes"]["availability"]
    assert entry["text"]["availability"].strip() == "Available now"


def test_req005_new_tool_defaults_to_available_and_other_statuses_are_rejected(app):
    assert STATUSES == ("available", "reserved", "borrowed", "in_repair")
    tool_id = None
    with app.app_context():
        conn = get_db()
        tool_id = conn.execute(
            "INSERT INTO tools (name, photo, description, category)"
            " VALUES ('Saw', 'saw.jpg', 'A saw.', 'Hand tools')"
        ).lastrowid
        conn.commit()
        status = conn.execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]
    assert status == "available"
    with pytest.raises(sqlite3.IntegrityError):
        add_tool(app, "Saw", "saw.jpg", "A saw.", "Hand tools", "lost")
