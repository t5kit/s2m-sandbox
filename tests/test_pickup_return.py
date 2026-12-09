"""Tests for U-011: volunteers mark reserved tools as picked up and borrowed
tools as returned (REQ-018, REQ-008, REQ-010).

ASM-004 (Q-006, assumption): loans last 14 days from pickup. Tools are
inserted directly into the database (ASM-001) and volunteer accounts too
(U-024 creates them through the website later).
"""

from datetime import date, datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app.db import get_db
from app.loans import pick_up_tool, return_tool
from app.members import verify_address
from app.reservations import reserve_tool
from test_catalog import add_tool, parse_catalog

VOLUNTEER = {"name": "Vera Oak", "email": "vera@example.org", "password": "front desk shift"}
MEMBER = {
    "name": "Ada Birch",
    "email": "ada@example.org",
    "phone": "555-0101",
    "home_address": "12 Willow Lane, Maple Hollow",
    "password": "correct horse battery",
}

RESERVED_AT = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def volunteer(app):
    with app.app_context():
        conn = get_db()
        conn.execute(
            "INSERT INTO volunteers (name, email, password_hash) VALUES (?, ?, ?)",
            (VOLUNTEER["name"], VOLUNTEER["email"], generate_password_hash(VOLUNTEER["password"])),
        )
        conn.commit()
    return VOLUNTEER


@pytest.fixture
def member_id(client):
    assert client.post("/signup", data=MEMBER).status_code == 200
    with client.application.app_context():
        return get_db().execute(
            "SELECT id FROM members WHERE email = ?", (MEMBER["email"],)
        ).fetchone()[0]


def _login(client, account):
    return client.post("/login", data={"email": account["email"], "password": account["password"]})


def _reserve(app, tool_id, member_id, at=None):
    with app.app_context():
        assert reserve_tool(tool_id, member_id, now=at) is not None


def _tool_status(app, tool_id):
    with app.app_context():
        return get_db().execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]


def _loans(app, tool_id):
    with app.app_context():
        return [
            dict(row)
            for row in get_db().execute(
                "SELECT * FROM loans WHERE tool_id = ? ORDER BY id", (tool_id,)
            ).fetchall()
        ]


def _reserved_tool(app, member_id, at=None):
    tool_id = add_tool(app, "Hedge trimmer", "hedge.jpg", "Electric trimmer.", "Garden")
    _reserve(app, tool_id, member_id, at)
    return tool_id


def _address_verified(app, member_id):
    """The front desk pickup screen refuses a member's pickup until their
    address is verified (REQ-004)."""
    with app.app_context():
        assert verify_address(member_id)


def _borrowed_tool(app, member_id):
    tool_id = _reserved_tool(app, member_id)
    with app.app_context():
        assert pick_up_tool(tool_id) is not None
    return tool_id


# REQ-018: A logged-in volunteer can mark a reserved tool as picked up by the
# member who reserved it; this starts a loan.
def test_req018_volunteer_marks_reserved_tool_as_picked_up_and_loan_starts(
    app, client, volunteer, member_id
):
    tool_id = _reserved_tool(app, member_id)
    _address_verified(app, member_id)
    _login(client, volunteer)

    page = client.get("/front-desk").get_data(as_text=True)
    assert "Hedge trimmer, reserved by Ada Birch" in page
    assert f'action="/front-desk/tools/{tool_id}/pick-up"' in page

    response = client.post(f"/front-desk/tools/{tool_id}/pick-up", follow_redirects=True)
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert "Hedge trimmer is now on loan to Ada Birch" in body
    assert "Hedge trimmer, borrowed by Ada Birch" in body

    assert _tool_status(app, tool_id) == "borrowed"
    loans = _loans(app, tool_id)
    assert len(loans) == 1
    assert loans[0]["member_id"] == member_id
    assert loans[0]["returned_at"] is None
    entry = parse_catalog(client.get("/catalog"))[tool_id]
    assert "unavailable" in entry["classes"]["availability"]


@pytest.mark.parametrize("status", ["available", "borrowed", "in_repair"])
def test_req018_tool_that_is_not_reserved_cannot_be_picked_up(
    app, client, volunteer, member_id, status
):
    tool_id = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden", status=status)
    _login(client, volunteer)

    response = client.post(f"/front-desk/tools/{tool_id}/pick-up", follow_redirects=True)

    assert "cannot be marked as picked up" in response.get_data(as_text=True)
    assert _tool_status(app, tool_id) == status
    assert _loans(app, tool_id) == []


def test_req018_picking_up_twice_starts_only_one_loan(app, volunteer, member_id):
    tool_id = _reserved_tool(app, member_id)
    with app.app_context():
        assert pick_up_tool(tool_id) is not None
        assert pick_up_tool(tool_id) is None
    assert len(_loans(app, tool_id)) == 1


def test_req018_unknown_tool_gives_404(client, volunteer):
    _login(client, volunteer)
    assert client.post("/front-desk/tools/999/pick-up").status_code == 404
    assert client.post("/front-desk/tools/999/return").status_code == 404


# REQ-008 (U-029): A reservation picked up within 3 days becomes a loan.
@pytest.mark.parametrize(
    "age",
    [
        timedelta(0),
        timedelta(days=1),
        timedelta(days=2),
        timedelta(days=2, hours=12),
        timedelta(days=3) - timedelta(seconds=1),
    ],
)
def test_req008_reservation_picked_up_within_3_days_becomes_a_loan(app, member_id, age):
    tool_id = _reserved_tool(app, member_id, at=RESERVED_AT)
    with app.app_context():
        loan_id = pick_up_tool(tool_id, now=RESERVED_AT + age)
    assert loan_id is not None
    assert _tool_status(app, tool_id) == "borrowed"
    assert [loan["id"] for loan in _loans(app, tool_id)] == [loan_id]


def test_req008_reservation_older_than_3_days_cannot_be_picked_up(app, member_id):
    # The reservation has ended even if the expiry job has not run yet.
    tool_id = _reserved_tool(app, member_id, at=RESERVED_AT)
    with app.app_context():
        assert pick_up_tool(tool_id, now=RESERVED_AT + timedelta(days=3)) is None
    assert _tool_status(app, tool_id) == "reserved"
    assert _loans(app, tool_id) == []


# REQ-010 / ASM-004: A tool picked up on a given day has a due date 14 days
# later.
@pytest.mark.parametrize(
    "picked_up_at, due",
    [
        (datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc), date(2026, 12, 15)),
        (datetime(2026, 12, 1, 23, 59, tzinfo=timezone.utc), date(2026, 12, 15)),
        (datetime(2026, 12, 25, 0, 0, tzinfo=timezone.utc), date(2027, 1, 8)),
    ],
)
def test_req010_tool_picked_up_on_a_day_is_due_14_days_later(app, member_id, picked_up_at, due):
    tool_id = _reserved_tool(app, member_id, at=picked_up_at - timedelta(hours=1))
    with app.app_context():
        assert pick_up_tool(tool_id, now=picked_up_at) is not None
    assert _loans(app, tool_id)[0]["due_date"] == due.isoformat()


def test_req010_front_desk_pickup_shows_due_date_14_days_after_today(
    app, client, volunteer, member_id
):
    tool_id = _reserved_tool(app, member_id)
    _address_verified(app, member_id)
    _login(client, volunteer)
    client.post(f"/front-desk/tools/{tool_id}/pick-up")
    due = (datetime.now().astimezone().date() + timedelta(days=14)).isoformat()
    assert _loans(app, tool_id)[0]["due_date"] == due
    assert f"due {due}" in client.get("/front-desk").get_data(as_text=True)


# REQ-018: A logged-in volunteer can mark a borrowed tool as returned; the
# loan ends and the tool becomes available.
def test_req018_volunteer_marks_borrowed_tool_as_returned_and_tool_is_available(
    app, client, volunteer, member_id
):
    tool_id = _borrowed_tool(app, member_id)
    _login(client, volunteer)
    page = client.get("/front-desk").get_data(as_text=True)
    assert f'action="/front-desk/tools/{tool_id}/return"' in page

    response = client.post(f"/front-desk/tools/{tool_id}/return", follow_redirects=True)
    body = response.get_data(as_text=True)
    assert "Hedge trimmer is returned and available again." in body
    assert "No tools are borrowed." in body

    assert _tool_status(app, tool_id) == "available"
    loans = _loans(app, tool_id)
    assert len(loans) == 1
    assert loans[0]["returned_at"] is not None
    entry = parse_catalog(client.get("/catalog"))[tool_id]
    assert "available" in entry["classes"]["availability"]
    # The tool can be reserved again.
    _reserve(app, tool_id, member_id)
    assert _tool_status(app, tool_id) == "reserved"


@pytest.mark.parametrize("status", ["available", "reserved", "in_repair"])
def test_req018_tool_that_is_not_borrowed_cannot_be_returned(
    app, client, volunteer, member_id, status
):
    tool_id = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden", status=status)
    _login(client, volunteer)

    response = client.post(f"/front-desk/tools/{tool_id}/return", follow_redirects=True)

    assert "cannot be marked as returned" in response.get_data(as_text=True)
    assert _tool_status(app, tool_id) == status


def test_req018_returned_tool_can_be_reserved_and_borrowed_again(app, member_id):
    tool_id = _borrowed_tool(app, member_id)
    with app.app_context():
        assert return_tool(tool_id) is True
        assert return_tool(tool_id) is False
    _reserve(app, tool_id, member_id)
    with app.app_context():
        assert pick_up_tool(tool_id) is not None
    loans = _loans(app, tool_id)
    assert len(loans) == 2
    assert loans[0]["returned_at"] is not None
    assert loans[1]["returned_at"] is None


# REQ-018: Members and visitors who are not volunteers cannot mark tools as
# picked up or returned.
def test_req018_visitor_cannot_mark_picked_up_or_returned(app, client, member_id):
    reserved = _reserved_tool(app, member_id)
    borrowed = add_tool(app, "Drill", "drill.jpg", "18 V drill.", "Power tools")
    _reserve(app, borrowed, member_id)
    with app.app_context():
        pick_up_tool(borrowed)

    client.post("/logout")
    pick_up = client.post(f"/front-desk/tools/{reserved}/pick-up")
    give_back = client.post(f"/front-desk/tools/{borrowed}/return")

    for response in (pick_up, give_back):
        assert 'type="password"' in response.get_data(as_text=True)
    assert _tool_status(app, reserved) == "reserved"
    assert _loans(app, reserved) == []
    assert _tool_status(app, borrowed) == "borrowed"
    assert _loans(app, borrowed)[0]["returned_at"] is None


def test_req018_member_cannot_mark_picked_up_or_returned(app, client, member_id):
    reserved = _reserved_tool(app, member_id)
    borrowed = add_tool(app, "Drill", "drill.jpg", "18 V drill.", "Power tools")
    _reserve(app, borrowed, member_id)
    with app.app_context():
        pick_up_tool(borrowed)

    _login(client, MEMBER)
    assert client.post(f"/front-desk/tools/{reserved}/pick-up").status_code == 403
    assert client.post(f"/front-desk/tools/{borrowed}/return").status_code == 403

    assert _tool_status(app, reserved) == "reserved"
    assert _loans(app, reserved) == []
    assert _tool_status(app, borrowed) == "borrowed"
    assert _loans(app, borrowed)[0]["returned_at"] is None
