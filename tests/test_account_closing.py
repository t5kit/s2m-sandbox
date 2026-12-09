"""Tests for U-022: member personal data is kept and removed according to the
retention policy (REQ-003, DEC-001).

ASM-009 (Q-022, assumption): a logged-in member closes their account with a
"Close my account" action that asks them to confirm; their open
reservations and waiting-list places are cancelled with the account.
"""

from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app.db import get_db
from app.loans import pick_up_tool
from app.reminders import send_reminders
from app.reservations import expire_reservations, reserve_tool
from app.waiting_list import join_waiting_list
from test_catalog import add_tool

MEMBER = {
    "name": "Ada Birch",
    "email": "ada@example.org",
    "phone": "555-0101",
    "home_address": "12 Willow Lane, Maple Hollow",
    "password": "correct horse battery",
}
OTHER = {
    "name": "Ben Cedar",
    "email": "ben@example.org",
    "phone": "555-0102",
    "home_address": "3 Elm Street, Maple Hollow",
    "password": "another long password",
}
VOLUNTEER = {"name": "Vera Oak", "email": "vera@example.org", "password": "front desk shift"}


def _signup(client, data):
    assert client.post("/signup", data=data).status_code == 200
    with client.application.app_context():
        return get_db().execute(
            "SELECT id FROM members WHERE email = ?", (data["email"],)
        ).fetchone()[0]


def _login(client, account):
    return client.post("/login", data={"email": account["email"], "password": account["password"]})


def _personal_data_stored(app, data):
    """True if any of the member's name, email, phone or address is stored
    anywhere in the database."""
    values = [data["name"], data["email"], data["phone"], data["home_address"]]
    with app.app_context():
        conn = get_db()
        tables = [
            row[0]
            for row in conn.execute(
                "SELECT name FROM sqlite_master WHERE type = 'table'"
                " AND name NOT LIKE 'sqlite_%'"
            ).fetchall()
        ]
        for table in tables:
            for row in conn.execute(f"SELECT * FROM {table}").fetchall():
                for cell in row:
                    if isinstance(cell, str) and any(v.lower() in cell.lower() for v in values):
                        return True
    return False


def _member_exists(app, member_id):
    with app.app_context():
        return (
            get_db().execute("SELECT 1 FROM members WHERE id = ?", (member_id,)).fetchone()
            is not None
        )


def _tool_status(app, tool_id):
    with app.app_context():
        return get_db().execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]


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


def _borrow(app, member_id, name="Hedge trimmer"):
    tool_id = add_tool(app, name, "hedge.jpg", "Electric trimmer.", "Garden")
    with app.app_context():
        assert reserve_tool(tool_id, member_id) is not None
        assert pick_up_tool(tool_id) is not None
    return tool_id


def _return_at_front_desk(app, tool_id, damaged_note=None):
    desk = app.test_client()
    _login(desk, VOLUNTEER)
    data = {} if damaged_note is None else {"damaged": "on", "damage_note": damaged_note}
    return desk.post(f"/front-desk/tools/{tool_id}/return", data=data)


# REQ-003 criterion 1: personal data is not deleted automatically, however
# long the member goes without a loan.
def test_req003_personal_data_not_deleted_automatically_without_loans(app, client):
    member_id = _signup(client, MEMBER)
    tool_id = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden")
    with app.app_context():
        get_db().execute(
            "UPDATE members SET created_at = '2000-01-01 00:00:00' WHERE id = ?", (member_id,)
        )
        get_db().commit()
        assert reserve_tool(tool_id, member_id, now=datetime(2001, 1, 1, tzinfo=timezone.utc))
        # Every scheduled job, run decades later.
        much_later = datetime.now(timezone.utc) + timedelta(days=365 * 30)
        expire_reservations(now=much_later)
        send_reminders(now=much_later)
    with app.app_context():
        row = get_db().execute("SELECT * FROM members WHERE id = ?", (member_id,)).fetchone()
    assert row is not None
    assert (row["name"], row["email"], row["phone"], row["home_address"]) == (
        MEMBER["name"], MEMBER["email"], MEMBER["phone"], MEMBER["home_address"]
    )
    assert _login(client, MEMBER).status_code == 302


# REQ-003 / ASM-009: the action asks the member to confirm first.
def test_req003_close_account_page_asks_for_confirmation(app, client):
    member_id = _signup(client, MEMBER)
    _login(client, MEMBER)
    response = client.get("/account/close")
    assert response.status_code == 200
    page = response.get_data(as_text=True)
    assert "Yes, close my account" in page
    assert _member_exists(app, member_id), "opening the page deletes nothing"


def test_req003_visitor_cannot_close_an_account(app, client):
    member_id = _signup(client, MEMBER)
    response = client.post("/account/close")
    assert response.status_code == 200
    assert 'name="password"' in response.get_data(as_text=True)
    assert _member_exists(app, member_id)


# REQ-003 criterion 2: no tool out -> deleted at once; login no longer works
# and the personal data is no longer stored.
def test_req003_member_with_no_tool_out_is_deleted_at_once(app, client):
    member_id = _signup(client, MEMBER)
    _login(client, MEMBER)
    response = client.post("/account/close")
    assert response.status_code == 302
    assert not _member_exists(app, member_id)
    assert not _personal_data_stored(app, MEMBER)
    # Logged out, and the email address and password no longer log anyone in.
    assert client.get("/my-loans").get_data(as_text=True).count('name="password"') == 1
    response = _login(client, MEMBER)
    assert response.status_code == 400
    with client.session_transaction() as session:
        assert "member_id" not in session


def test_req003_deletion_removes_past_loans_emails_and_other_rows(app, client, volunteer):
    member_id = _signup(client, MEMBER)
    tool_id = _borrow(app, member_id)
    with app.app_context():
        due = get_db().execute("SELECT due_date FROM loans").fetchone()[0]
        reminder_day = datetime.fromisoformat(due) - timedelta(days=2)  # D-2 (Q-012)
        assert send_reminders(now=reminder_day.astimezone()) == 1
    _return_at_front_desk(app, tool_id)
    _login(client, MEMBER)
    client.post("/account/close")
    assert not _member_exists(app, member_id)
    assert not _personal_data_stored(app, MEMBER)
    assert _tool_status(app, tool_id) == "available"


# ASM-009: open reservations and waiting-list places are cancelled with the
# account; a reserved tool goes to the next member on its list.
def test_req003_deletion_cancels_reservations_and_waiting_list_places(app, client):
    member_id = _signup(client, MEMBER)
    other_id = _signup(client, OTHER)
    free_tool = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden")
    wanted_tool = add_tool(app, "Ladder", "ladder.jpg", "Tall ladder.", "Ladders")
    waited_tool = add_tool(app, "Drill", "drill.jpg", "Cordless drill.", "Power tools")
    with app.app_context():
        reserve_tool(free_tool, member_id)
        reserve_tool(wanted_tool, member_id)
        assert join_waiting_list(wanted_tool, other_id) == "joined"
        reserve_tool(waited_tool, other_id)
        assert join_waiting_list(waited_tool, member_id) == "joined"
    _login(client, MEMBER)
    client.post("/account/close")
    assert not _member_exists(app, member_id)
    assert _tool_status(app, free_tool) == "available"
    assert _tool_status(app, wanted_tool) == "reserved"
    with app.app_context():
        conn = get_db()
        holder = conn.execute(
            "SELECT member_id FROM reservations WHERE tool_id = ? ORDER BY id DESC LIMIT 1",
            (wanted_tool,),
        ).fetchone()[0]
        assert holder == other_id
        assert conn.execute(
            "SELECT COUNT(*) FROM waiting_list WHERE member_id = ?", (member_id,)
        ).fetchone()[0] == 0
    assert _member_exists(app, other_id)
    assert not _personal_data_stored(app, MEMBER)


# REQ-003 criterion 3: a member with a tool out keeps their account until
# the tool is returned.
def test_req003_member_with_tool_out_keeps_account_until_returned(app, client):
    member_id = _signup(client, MEMBER)
    _borrow(app, member_id)
    _login(client, MEMBER)
    response = client.post("/account/close", follow_redirects=True)
    assert response.status_code == 200
    assert "as soon as" in response.get_data(as_text=True)
    assert _member_exists(app, member_id)
    assert _personal_data_stored(app, MEMBER)
    # Asking again does not delete the account either.
    client.post("/account/close")
    assert _member_exists(app, member_id)


# REQ-003 criterion 4: when the front desk marks the last tool as returned,
# the member is deleted right away.
def test_req003_member_deleted_when_last_tool_is_returned(app, client, volunteer):
    member_id = _signup(client, MEMBER)
    first = _borrow(app, member_id, "Hedge trimmer")
    second = _borrow(app, member_id, "Leaf blower")
    _login(client, MEMBER)
    client.post("/account/close")

    _return_at_front_desk(app, first)
    assert _member_exists(app, member_id), "one tool is still out"

    _return_at_front_desk(app, second, damaged_note="Cracked handle.")
    assert not _member_exists(app, member_id)
    assert not _personal_data_stored(app, MEMBER)
    assert _login(app.test_client(), MEMBER).status_code == 400
    # The damage note stays for the volunteers.
    assert _tool_status(app, second) == "in_repair"
    with app.app_context():
        assert get_db().execute("SELECT note FROM damage_notes").fetchone()[0] == "Cracked handle."


def test_req003_return_does_not_delete_member_who_did_not_ask(app, client, volunteer):
    member_id = _signup(client, MEMBER)
    tool_id = _borrow(app, member_id)
    _return_at_front_desk(app, tool_id)
    assert _member_exists(app, member_id)
