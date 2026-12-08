"""Tests for U-014: tools returned damaged get a note and stay in repair until
a volunteer marks them repaired (REQ-019).

ASM-008 (Q-015, assumption): any volunteer ends the repair on the front desk
screens; the tool then becomes available or goes to its waiting list
(REQ-026). Tools, members and volunteer accounts are inserted directly into
the database (ASM-001).
"""

from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app.db import get_db
from app.loans import pick_up_tool, return_tool
from app.repairs import repair_tool
from app.reservations import reserve_tool
from app.waiting_list import JOINED, join_waiting_list, waiting_members
from test_catalog import add_tool, parse_catalog

T0 = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)
VOLUNTEER = {"name": "Vera Oak", "email": "vera@example.org", "password": "front desk shift"}
MEMBER = {"email": "ada@example.org", "password": "correct horse battery"}
NOTE = "Blade guard cracked, needs a new one."


def _add_member(app, name, email, password="x"):
    with app.app_context():
        conn = get_db()
        cur = conn.execute(
            "INSERT INTO members (name, email, phone, home_address, password_hash)"
            " VALUES (?, ?, '555-0101', '12 Willow Lane', ?)",
            (name, email, generate_password_hash(password)),
        )
        conn.commit()
        return cur.lastrowid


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
def member_id(app):
    return _add_member(app, "Ada Birch", MEMBER["email"], MEMBER["password"])


def _login(client, account):
    client.post("/logout")
    return client.post("/login", data={"email": account["email"], "password": account["password"]})


def _borrowed_tool(app, member_id):
    tool_id = add_tool(app, "Hedge trimmer", "hedge.jpg", "Electric trimmer.", "Garden")
    with app.app_context():
        assert reserve_tool(tool_id, member_id, now=T0) is not None
        assert pick_up_tool(tool_id, now=T0) is not None
    return tool_id


def _in_repair_tool(app, member_id, note=NOTE):
    tool_id = _borrowed_tool(app, member_id)
    with app.app_context():
        assert return_tool(tool_id, now=T0 + timedelta(days=3), damage_note=note) is True
    return tool_id


def _status(app, tool_id):
    with app.app_context():
        return get_db().execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]


def _damage_notes(app, tool_id):
    with app.app_context():
        return [
            dict(row)
            for row in get_db().execute(
                "SELECT * FROM damage_notes WHERE tool_id = ? ORDER BY id", (tool_id,)
            ).fetchall()
        ]


def _current_loans(app, tool_id):
    with app.app_context():
        return get_db().execute(
            "SELECT COUNT(*) FROM loans WHERE tool_id = ? AND returned_at IS NULL", (tool_id,)
        ).fetchone()[0]


# REQ-019: When marking a tool as returned, a volunteer can mark it as
# damaged and must enter a note.
def test_req019_return_form_offers_damaged_option_with_note(app, client, volunteer, member_id):
    tool_id = _borrowed_tool(app, member_id)
    _login(client, volunteer)
    page = client.get("/front-desk").get_data(as_text=True)
    form = page[page.index(f'action="/front-desk/tools/{tool_id}/return"'):]
    form = form[: form.index("</form>")]
    assert 'name="damaged"' in form
    assert 'name="damage_note"' in form


def test_req019_volunteer_returns_tool_damaged_with_note(app, client, volunteer, member_id):
    tool_id = _borrowed_tool(app, member_id)
    _login(client, volunteer)

    response = client.post(
        f"/front-desk/tools/{tool_id}/return",
        data={"damaged": "1", "damage_note": f"  {NOTE}  "},
        follow_redirects=True,
    )

    assert "Hedge trimmer is returned damaged and is now in repair." in response.get_data(
        as_text=True
    )
    assert _status(app, tool_id) == "in_repair"
    assert _current_loans(app, tool_id) == 0
    notes = _damage_notes(app, tool_id)
    assert len(notes) == 1
    assert notes[0]["note"] == NOTE
    assert notes[0]["repaired_at"] is None
    assert notes[0]["loan_id"] is not None


@pytest.mark.parametrize("note", [None, "", "   \n "])
def test_req019_damaged_return_without_note_is_refused(app, client, volunteer, member_id, note):
    tool_id = _borrowed_tool(app, member_id)
    _login(client, volunteer)
    data = {"damaged": "1"}
    if note is not None:
        data["damage_note"] = note

    response = client.post(f"/front-desk/tools/{tool_id}/return", data=data, follow_redirects=True)

    assert "please write a note" in response.get_data(as_text=True)
    assert _status(app, tool_id) == "borrowed"
    assert _current_loans(app, tool_id) == 1
    assert _damage_notes(app, tool_id) == []


def test_req019_return_tool_requires_a_note_for_damaged_return(app, member_id):
    tool_id = _borrowed_tool(app, member_id)
    with app.app_context():
        with pytest.raises(ValueError):
            return_tool(tool_id, damage_note="  ")
    assert _status(app, tool_id) == "borrowed"
    assert _damage_notes(app, tool_id) == []


def test_req019_undamaged_return_still_makes_tool_available(app, client, volunteer, member_id):
    tool_id = _borrowed_tool(app, member_id)
    _login(client, volunteer)
    client.post(f"/front-desk/tools/{tool_id}/return", data={"damage_note": ""})
    assert _status(app, tool_id) == "available"
    assert _damage_notes(app, tool_id) == []


# REQ-019: A tool returned damaged has the status "in repair", is not
# available, and cannot be reserved.
def test_req019_tool_in_repair_is_not_available_and_cannot_be_reserved(
    app, client, member_id
):
    tool_id = _in_repair_tool(app, member_id)
    other = _add_member(app, "Ben Cedar", "ben@example.org", "another password")

    entry = parse_catalog(client.get("/catalog"))[tool_id]
    assert "unavailable" in entry["classes"]["availability"]
    assert "In repair" in entry["text"]["availability"]

    _login(client, {"email": "ben@example.org", "password": "another password"})
    response = client.post(f"/tools/{tool_id}/reserve", follow_redirects=True)
    assert "cannot be reserved" in response.get_data(as_text=True)
    with app.app_context():
        assert reserve_tool(tool_id, other) is None
    assert _status(app, tool_id) == "in_repair"


def test_req019_damaged_return_does_not_hand_tool_to_waiting_list(app, member_id):
    tool_id = _borrowed_tool(app, member_id)
    waiting = _add_member(app, "Ben Cedar", "ben@example.org")
    with app.app_context():
        assert join_waiting_list(tool_id, waiting, now=T0) == JOINED
        assert return_tool(tool_id, damage_note=NOTE) is True
        assert waiting_members(tool_id) == [waiting]
        assert get_db().execute(
            "SELECT COUNT(*) FROM reservations WHERE member_id = ?", (waiting,)
        ).fetchone()[0] == 0
    assert _status(app, tool_id) == "in_repair"


# REQ-019: The damage note is visible to volunteers.
def test_req019_damage_note_is_shown_to_volunteers(app, client, volunteer, member_id):
    tool_id = _in_repair_tool(app, member_id)
    _login(client, volunteer)
    page = client.get("/front-desk").get_data(as_text=True)
    assert "Hedge trimmer, in repair" in page
    assert NOTE in page
    assert f'action="/front-desk/tools/{tool_id}/repaired"' in page


def test_req019_damage_note_is_not_shown_to_members_or_visitors(app, client, member_id):
    _in_repair_tool(app, member_id)
    assert NOTE not in client.get("/front-desk").get_data(as_text=True)
    assert NOTE not in client.get("/catalog").get_data(as_text=True)
    _login(client, MEMBER)
    response = client.get("/front-desk")
    assert response.status_code == 403
    assert NOTE not in response.get_data(as_text=True)
    assert NOTE not in client.get("/catalog").get_data(as_text=True)


# REQ-019 / ASM-008: A volunteer can mark an "in repair" tool as repaired; it
# then becomes available, or is reserved for the first member on its
# waiting list.
def test_req019_volunteer_marks_tool_repaired_and_it_is_available(
    app, client, volunteer, member_id
):
    tool_id = _in_repair_tool(app, member_id)
    _login(client, volunteer)

    response = client.post(f"/front-desk/tools/{tool_id}/repaired", follow_redirects=True)

    body = response.get_data(as_text=True)
    assert "Hedge trimmer is repaired and available again." in body
    assert "No tools are in repair." in body
    assert _status(app, tool_id) == "available"
    assert _damage_notes(app, tool_id)[0]["repaired_at"] is not None
    entry = parse_catalog(client.get("/catalog"))[tool_id]
    assert "available" in entry["classes"]["availability"]
    assert "unavailable" not in entry["classes"]["availability"]
    with app.app_context():
        assert reserve_tool(tool_id, member_id) is not None


def test_req019_repaired_tool_is_reserved_for_first_on_waiting_list(
    app, client, volunteer, member_id
):
    tool_id = _borrowed_tool(app, member_id)
    first = _add_member(app, "Ben Cedar", "ben@example.org")
    second = _add_member(app, "Cleo Dogwood", "cleo@example.org")
    with app.app_context():
        assert join_waiting_list(tool_id, first, now=T0 + timedelta(hours=1)) == JOINED
        assert join_waiting_list(tool_id, second, now=T0 + timedelta(hours=2)) == JOINED
        assert return_tool(tool_id, damage_note=NOTE) is True
    _login(client, volunteer)

    response = client.post(f"/front-desk/tools/{tool_id}/repaired", follow_redirects=True)

    assert "Hedge trimmer is repaired and now reserved for Ben Cedar" in response.get_data(
        as_text=True
    )
    assert _status(app, tool_id) == "reserved"
    with app.app_context():
        latest = get_db().execute(
            "SELECT member_id FROM reservations WHERE tool_id = ? ORDER BY id DESC LIMIT 1",
            (tool_id,),
        ).fetchone()[0]
        assert latest == first
        assert waiting_members(tool_id) == [second]
        emails = get_db().execute(
            "SELECT subject FROM outbox WHERE member_id = ?", (first,)
        ).fetchall()
    assert [row[0] for row in emails] == ["Hedge trimmer is reserved for you"]


@pytest.mark.parametrize("status", ["available", "reserved", "borrowed"])
def test_req019_tool_not_in_repair_cannot_be_marked_repaired(
    app, client, volunteer, status
):
    tool_id = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden", status=status)
    _login(client, volunteer)
    response = client.post(f"/front-desk/tools/{tool_id}/repaired", follow_redirects=True)
    assert "cannot be marked as repaired" in response.get_data(as_text=True)
    assert _status(app, tool_id) == status
    with app.app_context():
        assert repair_tool(tool_id) is False


def test_req019_unknown_tool_repaired_gives_404(client, volunteer):
    _login(client, volunteer)
    assert client.post("/front-desk/tools/999/repaired").status_code == 404


def test_req019_members_and_visitors_cannot_mark_repaired(app, client, member_id):
    tool_id = _in_repair_tool(app, member_id)
    response = client.post(f"/front-desk/tools/{tool_id}/repaired")
    assert 'type="password"' in response.get_data(as_text=True)
    _login(client, MEMBER)
    assert client.post(f"/front-desk/tools/{tool_id}/repaired").status_code == 403
    assert _status(app, tool_id) == "in_repair"
