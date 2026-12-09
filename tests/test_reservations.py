"""Tests for U-007: logged-in members can reserve an available tool (REQ-008).

Tools are inserted directly into the database (ASM-001, Q-003).
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.db import get_db
from test_catalog import add_tool, parse_catalog

MEMBER = {
    "name": "Ada Birch",
    "email": "ada@example.org",
    "phone": "555-0101",
    "home_address": "12 Willow Lane, Maple Hollow",
    "password": "correct horse battery",
}
OTHER = dict(MEMBER, name="Ben Oak", email="ben@example.org")


def _sign_up_and_log_in(client, member):
    assert client.post("/signup", data=member).status_code == 200
    response = client.post(
        "/login", data={"email": member["email"], "password": member["password"]}
    )
    assert response.status_code == 302


@pytest.fixture
def logged_in(client):
    _sign_up_and_log_in(client, MEMBER)
    return client


def _tool_status(app, tool_id):
    with app.app_context():
        return get_db().execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]


def _reservations(app):
    with app.app_context():
        return get_db().execute(
            "SELECT r.tool_id, r.reserved_at, m.email FROM reservations r"
            " JOIN members m ON m.id = r.member_id"
        ).fetchall()


def _catalog_entry(client, tool_id):
    return parse_catalog(client.get("/catalog"))[tool_id]


def _catalog_html(client):
    return client.get("/catalog").get_data(as_text=True)


# REQ-008: A logged-in member can reserve a tool that is available; the tool
# is then no longer shown as available.
def test_req008_member_reserves_available_tool_and_it_is_no_longer_available(app, logged_in):
    tool_id = add_tool(app, "Hedge trimmer", "hedge.jpg", "Electric trimmer.", "Garden")
    assert "available" in _catalog_entry(logged_in, tool_id)["classes"]["availability"]
    assert f'action="/tools/{tool_id}/reserve"' in _catalog_html(logged_in)

    before = datetime.now(timezone.utc).replace(microsecond=0)
    response = logged_in.post(f"/tools/{tool_id}/reserve")
    after = datetime.now(timezone.utc)

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/catalog")
    assert _tool_status(app, tool_id) == "reserved"
    [reservation] = _reservations(app)
    assert reservation["tool_id"] == tool_id
    assert reservation["email"] == MEMBER["email"]
    # The time the reservation was made is recorded, for U-008.
    assert before <= datetime.fromisoformat(reservation["reserved_at"]) <= after

    page = logged_in.get("/catalog")
    body = page.get_data(as_text=True)
    assert "You reserved Hedge trimmer." in body
    entry = _catalog_entry(logged_in, tool_id)
    assert "available" not in entry["classes"]["availability"]
    assert "Available now" not in entry["text"]["availability"]
    assert f'action="/tools/{tool_id}/reserve"' not in _catalog_html(logged_in)


def test_req008_reserving_records_the_given_time(app, logged_in):
    from app.reservations import reserve_tool

    tool_id = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden")
    made_at = datetime(2026, 12, 1, 9, 30, tzinfo=timezone(timedelta(hours=1)))
    with app.app_context():
        member_id = get_db().execute("SELECT id FROM members").fetchone()[0]
        assert reserve_tool(tool_id, member_id, now=made_at) is not None
    [reservation] = _reservations(app)
    assert datetime.fromisoformat(reservation["reserved_at"]) == made_at


# REQ-008: A tool that is not available (reserved, borrowed or in repair)
# cannot be reserved.
@pytest.mark.parametrize("status", ["reserved", "borrowed", "in_repair"])
def test_req008_tool_that_is_not_available_cannot_be_reserved(app, logged_in, status):
    tool_id = add_tool(app, "Step ladder", "ladder.jpg", "5 steps.", "Ladders", status)
    assert f'action="/tools/{tool_id}/reserve"' not in _catalog_html(logged_in)

    response = logged_in.post(f"/tools/{tool_id}/reserve", follow_redirects=True)

    assert "Step ladder is not available, so it cannot be reserved." in response.get_data(as_text=True)
    assert _tool_status(app, tool_id) == status
    assert _reservations(app) == []


def test_req008_a_reserved_tool_cannot_be_reserved_again_by_another_member(app, client):
    # Not a power tool: those are reserved only after paying a deposit
    # (REQ-012), which tests/test_deposits.py covers.
    tool_id = add_tool(app, "Pipe wrench", "wrench.jpg", "14 inch wrench.", "Hand tools")
    _sign_up_and_log_in(client, MEMBER)
    client.post(f"/tools/{tool_id}/reserve")
    client.post("/logout")

    _sign_up_and_log_in(client, OTHER)
    response = client.post(f"/tools/{tool_id}/reserve", follow_redirects=True)

    assert "is not available, so it cannot be reserved." in response.get_data(as_text=True)
    reservations = _reservations(app)
    assert [r["email"] for r in reservations] == [MEMBER["email"]]


def test_req008_reserving_an_unknown_tool_is_not_found(app, logged_in):
    assert logged_in.post("/tools/999/reserve").status_code == 404
    assert _reservations(app) == []


# REQ-008: A visitor who is not logged in cannot reserve a tool.
def test_req008_visitor_who_is_not_logged_in_cannot_reserve(app, client):
    tool_id = add_tool(app, "Wheelbarrow", "wheelbarrow.jpg", "90 litres.", "Other")
    body = _catalog_html(client)
    assert f'action="/tools/{tool_id}/reserve"' not in body
    assert "Log in to reserve" in body

    response = client.post(f"/tools/{tool_id}/reserve")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert _tool_status(app, tool_id) == "available"
    assert _reservations(app) == []
    assert "available" in _catalog_entry(client, tool_id)["classes"]["availability"]


def test_req008_reserve_is_post_only(app, logged_in):
    tool_id = add_tool(app, "Shovel", "shovel.jpg", "Garden shovel.", "Garden")
    assert logged_in.get(f"/tools/{tool_id}/reserve").status_code == 405
    assert _tool_status(app, tool_id) == "available"
