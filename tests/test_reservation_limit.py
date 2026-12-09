"""Tests for U-009: members cannot have more than 3 tools reserved or
borrowed at once (REQ-009).

Tools are inserted directly into the database (ASM-001, Q-003). Existing
reservations and loans are set up through the functions other modules call.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.db import get_db
from app.loans import pick_up_tool, return_tool
from app.reservations import expire_reservations, reserve_tool, tools_held_count
from test_catalog import add_tool

MEMBER = {
    "name": "Ada Birch",
    "email": "ada@example.org",
    "phone": "555-0101",
    "home_address": "12 Willow Lane, Maple Hollow",
    "password": "correct horse battery",
}
OTHER = dict(MEMBER, name="Ben Oak", email="ben@example.org")

LIMIT_TEXT = "members can have at most 3 tools reserved or borrowed at the same time"


def _sign_up(client, member):
    assert client.post("/signup", data=member).status_code == 200
    with client.application.app_context():
        return get_db().execute(
            "SELECT id FROM members WHERE email = ?", (member["email"],)
        ).fetchone()[0]


@pytest.fixture
def member_id(client):
    member_id = _sign_up(client, MEMBER)
    response = client.post(
        "/login", data={"email": MEMBER["email"], "password": MEMBER["password"]}
    )
    assert response.status_code == 302
    return member_id


def _new_tool(app, name="Hedge trimmer"):
    return add_tool(app, name, "tool.jpg", "A tool.", "Garden")


def _reserved(app, member_id, at=None):
    tool_id = _new_tool(app, "Reserved tool")
    with app.app_context():
        assert reserve_tool(tool_id, member_id, now=at) is not None
    return tool_id


def _borrowed(app, member_id):
    tool_id = _reserved(app, member_id)
    with app.app_context():
        assert pick_up_tool(tool_id) is not None
    return tool_id


def _status(app, tool_id):
    with app.app_context():
        return get_db().execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]


def _reserve_over_http(client, tool_id):
    response = client.post(f"/tools/{tool_id}/reserve", follow_redirects=True)
    assert response.status_code == 200
    return response.get_data(as_text=True)


# REQ-009: A member with fewer than 3 tools reserved or borrowed can reserve
# an available tool.
@pytest.mark.parametrize("reserved, borrowed", [(0, 0), (1, 0), (0, 2), (1, 1), (2, 0)])
def test_req009_member_below_the_limit_can_reserve(app, client, member_id, reserved, borrowed):
    for _ in range(reserved):
        _reserved(app, member_id)
    for _ in range(borrowed):
        _borrowed(app, member_id)
    tool_id = _new_tool(app)

    body = _reserve_over_http(client, tool_id)

    assert "You reserved Hedge trimmer." in body
    assert LIMIT_TEXT not in body
    assert _status(app, tool_id) == "reserved"


# REQ-009: A member with 3 tools reserved or borrowed in total (for example
# 2 borrowed and 1 reserved) cannot make another reservation and sees a
# message explaining the limit.
@pytest.mark.parametrize("reserved, borrowed", [(1, 2), (3, 0), (0, 3), (2, 1)])
def test_req009_member_at_the_limit_cannot_reserve_and_sees_why(app, client, member_id, reserved, borrowed):
    for _ in range(reserved):
        _reserved(app, member_id)
    for _ in range(borrowed):
        _borrowed(app, member_id)
    tool_id = _new_tool(app)

    body = _reserve_over_http(client, tool_id)

    assert "You cannot reserve Hedge trimmer" in body
    assert LIMIT_TEXT in body
    assert "you already have 3" in body
    assert "You reserved" not in body
    assert _status(app, tool_id) == "available"
    with app.app_context():
        assert get_db().execute(
            "SELECT COUNT(*) FROM reservations WHERE tool_id = ?", (tool_id,)
        ).fetchone()[0] == 0
        assert tools_held_count(member_id) == 3


def test_req009_other_members_tools_do_not_count(app, client, member_id):
    other_id = _sign_up(client, OTHER)
    for _ in range(3):
        _borrowed(app, other_id)
    tool_id = _new_tool(app)

    body = _reserve_over_http(client, tool_id)

    assert "You reserved Hedge trimmer." in body
    with app.app_context():
        assert tools_held_count(member_id) == 1
        assert tools_held_count(other_id) == 3


# REQ-009: When one of the member's reservations ends or a loan is returned,
# the member can reserve again.
def test_req009_member_can_reserve_again_after_a_loan_is_returned(app, client, member_id):
    first, _, _ = (_borrowed(app, member_id) for _ in range(3))
    tool_id = _new_tool(app)
    assert LIMIT_TEXT in _reserve_over_http(client, tool_id)

    with app.app_context():
        assert return_tool(first)

    body = _reserve_over_http(client, tool_id)
    assert "You reserved Hedge trimmer." in body
    assert _status(app, tool_id) == "reserved"


def test_req009_member_can_reserve_again_after_a_reservation_ends(app, client, member_id):
    # Made just over the 3-day hold ago (REQ-008, U-029).
    three_days_ago = datetime.now(timezone.utc) - timedelta(days=3, minutes=1)
    old = _reserved(app, member_id, at=three_days_ago)
    _borrowed(app, member_id)
    _borrowed(app, member_id)
    tool_id = _new_tool(app)
    # Before the expiry job runs, the lapsed reservation no longer counts
    # either, because it can no longer be picked up (REQ-008).
    with app.app_context():
        assert tools_held_count(member_id, now=three_days_ago) == 3
        assert tools_held_count(member_id) == 2
        assert expire_reservations() == 1
    assert _status(app, old) == "available"

    body = _reserve_over_http(client, tool_id)
    assert "You reserved Hedge trimmer." in body
    assert _status(app, tool_id) == "reserved"


def test_req009_a_picked_up_reservation_counts_once(app, client, member_id):
    # A reservation that turns into a loan is counted once, not twice.
    reserved_id = _reserved(app, member_id)
    _reserved(app, member_id)
    with app.app_context():
        assert pick_up_tool(reserved_id) is not None
        assert tools_held_count(member_id) == 2
