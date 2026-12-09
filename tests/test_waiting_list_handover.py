"""Tests for U-016: a tool that becomes available is reserved for the first
member on its waiting list (REQ-026).

ASM-007 (Q-014, assumption): the waiting-list reservation is held 3 days
like any reservation and then passes to the next member; a member already at
the 3-tool limit is skipped and stays on the list. A notification email is
"produced" when it is recorded in the outbox (real delivery is U-018).
Tools and members are inserted directly into the database (ASM-001).
"""

from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app.db import get_db
from app.handover import hand_over_tool
from app.loans import pick_up_tool, return_tool
from app.outbox import member_emails
from app.reservations import expire_reservations, reserve_tool
from app.waiting_list import JOINED, join_waiting_list, waiting_members
from test_catalog import add_tool, parse_catalog

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
VOLUNTEER = {"email": "vera@example.org", "password": "front desk shift"}


def _add_member(app, name, email):
    with app.app_context():
        conn = get_db()
        cur = conn.execute(
            "INSERT INTO members (name, email, phone, home_address, password_hash)"
            " VALUES (?, ?, '555-0101', '12 Willow Lane', 'x')",
            (name, email),
        )
        conn.commit()
        return cur.lastrowid


@pytest.fixture
def members(app):
    """Three members: the current borrower, then two who wait in line."""
    return {
        "borrower": _add_member(app, "Ada Birch", "ada@example.org"),
        "first": _add_member(app, "Ben Cedar", "ben@example.org"),
        "second": _add_member(app, "Cleo Dogwood", "cleo@example.org"),
    }


def _borrowed_tool(app, member_id, name="Hedge trimmer"):
    """A tool borrowed by the member, picked up at T0."""
    tool_id = add_tool(app, name, "hedge.jpg", "Electric trimmer.", "Garden")
    with app.app_context():
        assert reserve_tool(tool_id, member_id, now=T0) is not None
        assert pick_up_tool(tool_id, now=T0) is not None
    return tool_id


def _join(app, tool_id, member_id, at=T0):
    with app.app_context():
        assert join_waiting_list(tool_id, member_id, now=at) == JOINED


def _return(app, tool_id, at):
    with app.app_context():
        assert return_tool(tool_id, now=at)


def _expire(app, at):
    with app.app_context():
        return expire_reservations(now=at)


def _status(app, tool_id):
    with app.app_context():
        return get_db().execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]


def _reserved_by(app, tool_id):
    """The member of the tool's latest reservation."""
    with app.app_context():
        return get_db().execute(
            "SELECT member_id FROM reservations WHERE tool_id = ? ORDER BY id DESC LIMIT 1",
            (tool_id,),
        ).fetchone()[0]


def _waiting(app, tool_id):
    with app.app_context():
        return waiting_members(tool_id)


def _emails(app, member_id):
    with app.app_context():
        return [dict(row) for row in member_emails(member_id)]


# REQ-026: When the tool becomes available again, it is reserved for the
# first member on the list, that member is removed from the list, and a
# notification email is produced for them.
def test_req026_returned_tool_is_reserved_for_first_member_on_list_with_email(app, members):
    tool_id = _borrowed_tool(app, members["borrower"])
    _join(app, tool_id, members["first"], T0 + timedelta(hours=1))
    _join(app, tool_id, members["second"], T0 + timedelta(hours=2))

    _return(app, tool_id, T0 + timedelta(days=5))

    assert _status(app, tool_id) == "reserved"
    assert _reserved_by(app, tool_id) == members["first"]
    assert _waiting(app, tool_id) == [members["second"]]
    emails = _emails(app, members["first"])
    assert len(emails) == 1
    assert emails[0]["to_address"] == "ben@example.org"
    assert "Hedge trimmer" in emails[0]["subject"]
    assert "reserved for you" in emails[0]["body"]
    assert "3 days" in emails[0]["body"]
    assert _emails(app, members["second"]) == []


def test_req026_waiting_list_reservation_can_be_picked_up_by_that_member(app, members):
    tool_id = _borrowed_tool(app, members["borrower"])
    _join(app, tool_id, members["first"])
    _return(app, tool_id, T0 + timedelta(days=5))

    with app.app_context():
        loan_id = pick_up_tool(tool_id, now=T0 + timedelta(days=6))
        assert loan_id is not None
        loan = get_db().execute("SELECT member_id FROM loans WHERE id = ?", (loan_id,)).fetchone()
    assert loan["member_id"] == members["first"]


def test_req026_volunteer_return_hands_tool_to_waiting_list(app, client, members):
    with app.app_context():
        conn = get_db()
        conn.execute(
            "INSERT INTO volunteers (name, email, password_hash) VALUES ('Vera Oak', ?, ?)",
            (VOLUNTEER["email"], generate_password_hash(VOLUNTEER["password"])),
        )
        conn.commit()
    tool_id = _borrowed_tool(app, members["borrower"])
    _join(app, tool_id, members["first"])
    client.post("/login", data=VOLUNTEER)

    response = client.post(f"/front-desk/tools/{tool_id}/return", follow_redirects=True)

    body = response.get_data(as_text=True)
    assert "Hedge trimmer is returned and now reserved for Ben Cedar" in body
    assert _status(app, tool_id) == "reserved"
    assert _waiting(app, tool_id) == []
    assert len(_emails(app, members["first"])) == 1
    entry = parse_catalog(client.get("/catalog"))[tool_id]
    assert "available" not in entry["classes"]["availability"]


def test_req026_returned_tool_without_waiting_list_becomes_available(app, members):
    tool_id = _borrowed_tool(app, members["borrower"])

    _return(app, tool_id, T0 + timedelta(days=5))

    assert _status(app, tool_id) == "available"
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM outbox").fetchone()[0] == 0


def test_req026_hand_over_tool_can_be_called_for_any_tool_that_became_available(app, members):
    # U-014 calls hand_over_tool when a repaired tool becomes available.
    tool_id = add_tool(app, "Drill", "drill.jpg", "Cordless drill.", "Power tools")
    with app.app_context():
        conn = get_db()
        conn.execute("UPDATE tools SET status = 'in_repair' WHERE id = ?", (tool_id,))
        conn.commit()
    _join(app, tool_id, members["first"])
    with app.app_context():
        conn = get_db()
        conn.execute("UPDATE tools SET status = 'available' WHERE id = ?", (tool_id,))
        assert hand_over_tool(tool_id, now=T0) == members["first"]

    assert _status(app, tool_id) == "reserved"
    assert _reserved_by(app, tool_id) == members["first"]
    assert len(_emails(app, members["first"])) == 1


# REQ-026, ASM-007 (U-029): If that reservation is not picked up within 3
# days, the tool is reserved for the next member on the list, who gets the
# email; if the list is empty, the tool becomes available.
def test_req026_lapsed_waiting_list_reservation_passes_to_next_member(app, members):
    tool_id = _borrowed_tool(app, members["borrower"])
    _join(app, tool_id, members["first"])
    _join(app, tool_id, members["second"])
    returned_at = T0 + timedelta(days=5)
    _return(app, tool_id, returned_at)

    # Still held for the first member after 2 days and just before 3 days.
    assert _expire(app, returned_at + timedelta(days=2)) == 0
    assert _expire(app, returned_at + timedelta(days=3) - timedelta(seconds=1)) == 0
    assert _reserved_by(app, tool_id) == members["first"]

    assert _expire(app, returned_at + timedelta(days=3)) == 1

    assert _status(app, tool_id) == "reserved"
    assert _reserved_by(app, tool_id) == members["second"]
    assert _waiting(app, tool_id) == []
    assert len(_emails(app, members["first"])) == 1
    emails = _emails(app, members["second"])
    assert len(emails) == 1
    assert emails[0]["to_address"] == "cleo@example.org"
    assert "Hedge trimmer" in emails[0]["subject"]


def test_req026_lapsed_waiting_list_reservation_with_empty_list_makes_tool_available(
    app, members
):
    tool_id = _borrowed_tool(app, members["borrower"])
    _join(app, tool_id, members["first"])
    returned_at = T0 + timedelta(days=5)
    _return(app, tool_id, returned_at)

    assert _expire(app, returned_at + timedelta(days=3) - timedelta(seconds=1)) == 0
    assert _expire(app, returned_at + timedelta(days=3)) == 1

    assert _status(app, tool_id) == "available"
    assert len(_emails(app, members["first"])) == 1
    # Running the job again changes nothing (Q-018).
    assert _expire(app, returned_at + timedelta(days=4)) == 0
    assert _status(app, tool_id) == "available"


def test_req026_lapsed_ordinary_reservation_goes_to_waiting_list(app, members):
    tool_id = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden")
    with app.app_context():
        assert reserve_tool(tool_id, members["borrower"], now=T0) is not None
    _join(app, tool_id, members["first"])

    assert _expire(app, T0 + timedelta(days=3)) == 1

    assert _reserved_by(app, tool_id) == members["first"]
    assert _status(app, tool_id) == "reserved"
    assert len(_emails(app, members["first"])) == 1


# REQ-026, ASM-007: A member who already has 3 tools reserved or borrowed is
# skipped and stays on the list.
def test_req026_member_at_limit_is_skipped_and_stays_on_list(app, members):
    tool_id = _borrowed_tool(app, members["borrower"])
    _join(app, tool_id, members["first"])
    _join(app, tool_id, members["second"])
    # The first member has 2 tools borrowed and 1 reserved: at the limit.
    with app.app_context():
        for name in ("Saw", "Ladder"):
            other = add_tool(app, name, "x.jpg", "Other tool.", "Other")
            assert reserve_tool(other, members["first"], now=T0) is not None
            assert pick_up_tool(other, now=T0 + timedelta(hours=1)) is not None
        reserved = add_tool(app, "Shovel", "x.jpg", "Other tool.", "Garden")
        assert reserve_tool(reserved, members["first"], now=T0 + timedelta(days=4)) is not None

    _return(app, tool_id, T0 + timedelta(days=5))

    assert _reserved_by(app, tool_id) == members["second"]
    assert _waiting(app, tool_id) == [members["first"]]
    assert _emails(app, members["first"]) == []
    assert len(_emails(app, members["second"])) == 1


def test_req026_only_members_at_limit_on_list_means_tool_becomes_available(app, members):
    tool_id = _borrowed_tool(app, members["borrower"])
    _join(app, tool_id, members["first"])
    with app.app_context():
        for name in ("Saw", "Ladder", "Shovel"):
            other = add_tool(app, name, "x.jpg", "Other tool.", "Other")
            assert reserve_tool(other, members["first"], now=T0) is not None
            assert pick_up_tool(other, now=T0 + timedelta(hours=1)) is not None

    _return(app, tool_id, T0 + timedelta(days=5))

    assert _status(app, tool_id) == "available"
    assert _waiting(app, tool_id) == [members["first"]]
    assert _emails(app, members["first"]) == []


def test_req026_member_with_two_tools_is_not_skipped(app, members):
    tool_id = _borrowed_tool(app, members["borrower"])
    _join(app, tool_id, members["first"])
    with app.app_context():
        for name in ("Saw", "Ladder"):
            other = add_tool(app, name, "x.jpg", "Other tool.", "Other")
            assert reserve_tool(other, members["first"], now=T0) is not None
            assert pick_up_tool(other, now=T0 + timedelta(hours=1)) is not None

    _return(app, tool_id, T0 + timedelta(days=5))

    assert _reserved_by(app, tool_id) == members["first"]
    assert _waiting(app, tool_id) == []
