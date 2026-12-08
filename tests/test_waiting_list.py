"""Tests for U-015: members can join the waiting list of an unavailable tool (REQ-017).

Tools are inserted directly into the database (ASM-001, Q-003).
"""

import pytest

from app.db import get_db
from test_catalog import add_tool
from test_reservations import MEMBER, OTHER, _sign_up_and_log_in


@pytest.fixture
def logged_in(client):
    _sign_up_and_log_in(client, MEMBER)
    return client


def _waiting_emails(app, tool_id):
    """The emails of the members on the tool's waiting list, first in line first."""
    from app.waiting_list import waiting_members

    with app.app_context():
        ids = waiting_members(tool_id)
        conn = get_db()
        return [
            conn.execute("SELECT email FROM members WHERE id = ?", (i,)).fetchone()[0]
            for i in ids
        ]


def _catalog_html(client):
    return client.get("/catalog").get_data(as_text=True)


# REQ-017: A logged-in member can join the waiting list of a tool that is not available.
@pytest.mark.parametrize("status", ["reserved", "borrowed", "in_repair"])
def test_req017_member_joins_waiting_list_of_unavailable_tool(app, logged_in, status):
    tool_id = add_tool(app, "Step ladder", "ladder.jpg", "5 steps.", "Ladders", status)
    assert f'action="/tools/{tool_id}/wait"' in _catalog_html(logged_in)

    response = logged_in.post(f"/tools/{tool_id}/wait")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/catalog")
    assert _waiting_emails(app, tool_id) == [MEMBER["email"]]
    body = _catalog_html(logged_in)
    assert "You joined the waiting list for Step ladder." in body
    assert "You are on the waiting list" in body
    assert f'action="/tools/{tool_id}/wait"' not in body
    # Joining does not change the tool's status.
    with app.app_context():
        assert get_db().execute(
            "SELECT status FROM tools WHERE id = ?", (tool_id,)
        ).fetchone()[0] == status


def test_req017_waiting_list_is_ordered_by_joining(app, client):
    tool_id = add_tool(app, "Chainsaw", "saw.jpg", "Petrol saw.", "Power tools", "borrowed")
    _sign_up_and_log_in(client, OTHER)
    client.post(f"/tools/{tool_id}/wait")
    client.post("/logout")
    _sign_up_and_log_in(client, MEMBER)
    client.post(f"/tools/{tool_id}/wait")

    assert _waiting_emails(app, tool_id) == [OTHER["email"], MEMBER["email"]]


def test_req017_visitor_who_is_not_logged_in_cannot_join(app, client):
    tool_id = add_tool(app, "Chainsaw", "saw.jpg", "Petrol saw.", "Power tools", "borrowed")
    assert f'action="/tools/{tool_id}/wait"' not in _catalog_html(client)

    response = client.post(f"/tools/{tool_id}/wait")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert _waiting_emails(app, tool_id) == []


# REQ-017: A member cannot join the waiting list of a tool that is available.
def test_req017_member_cannot_join_waiting_list_of_available_tool(app, logged_in):
    tool_id = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden")
    assert f'action="/tools/{tool_id}/wait"' not in _catalog_html(logged_in)

    response = logged_in.post(f"/tools/{tool_id}/wait", follow_redirects=True)

    assert "Rake is available, so you can reserve it" in response.get_data(as_text=True)
    assert _waiting_emails(app, tool_id) == []


# REQ-017: A member cannot join the same list twice.
def test_req017_member_cannot_join_the_same_list_twice(app, logged_in):
    tool_id = add_tool(app, "Drill", "drill.jpg", "18 V drill.", "Power tools", "reserved")
    logged_in.post(f"/tools/{tool_id}/wait")

    response = logged_in.post(f"/tools/{tool_id}/wait", follow_redirects=True)

    assert "You are already on the waiting list for Drill." in response.get_data(as_text=True)
    assert _waiting_emails(app, tool_id) == [MEMBER["email"]]


def test_req017_join_waiting_list_function_results(app, logged_in):
    from app.waiting_list import (
        ALREADY_ON_LIST,
        JOINED,
        TOOL_AVAILABLE,
        join_waiting_list,
    )

    unavailable = add_tool(app, "Drill", "drill.jpg", "18 V drill.", "Power tools", "borrowed")
    available = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden")
    with app.app_context():
        member_id = get_db().execute("SELECT id FROM members").fetchone()[0]
        assert join_waiting_list(unavailable, member_id) == JOINED
        assert join_waiting_list(unavailable, member_id) == ALREADY_ON_LIST
        assert join_waiting_list(available, member_id) == TOOL_AVAILABLE


def test_req017_joining_unknown_tool_is_not_found(app, logged_in):
    assert logged_in.post("/tools/999/wait").status_code == 404


def test_req017_join_is_post_only(app, logged_in):
    tool_id = add_tool(app, "Drill", "drill.jpg", "18 V drill.", "Power tools", "reserved")
    assert logged_in.get(f"/tools/{tool_id}/wait").status_code == 405
    assert _waiting_emails(app, tool_id) == []
