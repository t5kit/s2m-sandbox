"""Tests for U-023: the front desk's proof-of-address check at a member's
first pickup (REQ-004, decided in Q-002 / DEC-002).

Each member has an "address verified" flag and its date. On the pickup
screen a volunteer ticks the flag; until then the member's pickups are
refused. Only the flag and the date are stored.
"""

import sqlite3
from datetime import datetime, timedelta

import pytest

from app import create_app
from app.db import get_db
from app.members import verify_address
from test_catalog import add_tool
from test_pickup_return import (
    MEMBER,
    _loans,
    _login,
    _reserve,
    _reserved_tool,
    _tool_status,
    member_id,  # noqa: F401 (fixture)
    volunteer,  # noqa: F401 (fixture)
)


def _flag(app, member_id):
    with app.app_context():
        row = get_db().execute(
            "SELECT address_verified, address_verified_on FROM members WHERE id = ?",
            (member_id,),
        ).fetchone()
    return bool(row["address_verified"]), row["address_verified_on"]


def _verify_url(member_id):
    return f"/front-desk/members/{member_id}/address-verified"


# REQ-004: Each member has an "address verified" flag, unset when the member
# signs up, and a verification date that is empty until the flag is set.
def test_req004_new_member_has_unset_flag_and_empty_date(app, member_id):
    assert _flag(app, member_id) == (False, None)


# REQ-004: On the pickup screen, a logged-in volunteer can tick "address
# verified" for a member whose flag is unset; the flag is then set and the
# verification date is set to the current date.
def test_req004_volunteer_ticks_address_verified_on_pickup_screen(
    app, client, volunteer, member_id
):
    tool_id = _reserved_tool(app, member_id)
    _login(client, volunteer)

    page = client.get("/front-desk").get_data(as_text=True)
    assert "The address of Ada Birch is not verified yet" in page
    assert f'action="{_verify_url(member_id)}"' in page

    response = client.post(_verify_url(member_id), follow_redirects=True)
    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert "The address of Ada Birch is now verified." in body
    assert "not verified yet" not in body
    assert f'action="{_verify_url(member_id)}"' not in body
    assert "Address verified" in body

    today = datetime.now().astimezone().date().isoformat()
    assert _flag(app, member_id) == (True, today)
    assert _tool_status(app, tool_id) == "reserved"


def test_req004_ticking_again_keeps_the_first_date(app, member_id):
    with app.app_context():
        assert verify_address(member_id, today=datetime(2026, 12, 1).date())
        assert verify_address(member_id, today=datetime(2026, 12, 5).date())
    assert _flag(app, member_id) == (True, "2026-12-01")


def test_req004_ticking_unknown_member_gives_404(client, volunteer):
    _login(client, volunteer)
    assert client.post(_verify_url(999)).status_code == 404


# REQ-004: When a volunteer tries to mark a tool as picked up for a member
# whose flag is unset, the pickup is refused, the tool stays reserved, no
# loan starts, and the screen says the address must be verified first.
def test_req004_pickup_refused_while_address_not_verified(app, client, volunteer, member_id):
    tool_id = _reserved_tool(app, member_id)
    _login(client, volunteer)

    response = client.post(f"/front-desk/tools/{tool_id}/pick-up", follow_redirects=True)

    body = response.get_data(as_text=True)
    assert response.status_code == 200
    assert (
        "Hedge trimmer was not marked as picked up: the address of Ada Birch"
        " must be verified first." in body
    )
    assert _tool_status(app, tool_id) == "reserved"
    assert _loans(app, tool_id) == []
    assert _flag(app, member_id) == (False, None)


# REQ-004: Once the flag is set, the volunteer can mark the tool as picked up
# for that member, and later pickups by the same member are not refused for
# this reason.
def test_req004_pickup_allowed_after_tick_and_later_pickups_not_refused(
    app, client, volunteer, member_id
):
    first = _reserved_tool(app, member_id)
    _login(client, volunteer)
    client.post(_verify_url(member_id))

    response = client.post(f"/front-desk/tools/{first}/pick-up", follow_redirects=True)
    assert "Hedge trimmer is now on loan to Ada Birch" in response.get_data(as_text=True)
    assert _tool_status(app, first) == "borrowed"
    assert len(_loans(app, first)) == 1

    second = add_tool(app, "Drill", "drill.jpg", "18 V drill.", "Power tools")
    _reserve(app, second, member_id)
    page = client.get("/front-desk").get_data(as_text=True)
    assert "not verified yet" not in page

    response = client.post(f"/front-desk/tools/{second}/pick-up", follow_redirects=True)
    body = response.get_data(as_text=True)
    assert "must be verified first" not in body
    assert "Drill is now on loan to Ada Birch" in body
    assert _tool_status(app, second) == "borrowed"
    assert len(_loans(app, second)) == 1


# REQ-004: The website stores no copy or details of the proof-of-address
# document, only the flag and its date.
def test_req004_only_flag_and_date_are_stored(app, client, volunteer, member_id):
    with app.app_context():
        before = {
            row["name"] for row in get_db().execute("PRAGMA table_info(members)")
        }
    assert {"address_verified", "address_verified_on"} <= before
    other_columns = before - {"address_verified", "address_verified_on"}
    assert not any("proof" in name or "document" in name for name in other_columns)

    _reserved_tool(app, member_id)
    _login(client, volunteer)
    page = client.get("/front-desk").get_data(as_text=True)
    assert 'type="file"' not in page

    # Extra form data about the document is ignored, not stored anywhere.
    client.post(
        _verify_url(member_id),
        data={"document": "Utility bill 12345", "proof_details": "Utility bill 12345"},
    )
    assert _flag(app, member_id)[0] is True
    with app.app_context():
        conn = get_db()
        tables = [
            row[0]
            for row in conn.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        ]
        for table in tables:
            for row in conn.execute(f"SELECT * FROM {table}").fetchall():
                assert not any("Utility bill" in str(value) for value in row)


# REQ-004: Members and visitors who are not volunteers cannot set the flag.
def test_req004_member_cannot_set_address_verified(app, client, member_id):
    _login(client, MEMBER)
    assert client.post(_verify_url(member_id)).status_code == 403
    assert _flag(app, member_id) == (False, None)


def test_req004_visitor_cannot_set_address_verified(app, client, member_id):
    client.post("/logout")
    response = client.post(_verify_url(member_id))
    assert 'type="password"' in response.get_data(as_text=True)
    assert _flag(app, member_id) == (False, None)


# REQ-004: databases created before the flag existed get the new columns,
# with existing members unset.
def test_req004_existing_database_gets_unset_flag(db_path):
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE members (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,"
        " email TEXT NOT NULL UNIQUE COLLATE NOCASE, phone TEXT NOT NULL,"
        " home_address TEXT NOT NULL, password_hash TEXT NOT NULL,"
        " created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.execute(
        "INSERT INTO members (name, email, phone, home_address, password_hash)"
        " VALUES ('Old Member', 'old@example.org', '555', '1 Road', 'x')"
    )
    conn.commit()
    conn.close()

    app = create_app({"TESTING": True, "DATABASE": db_path, "SECRET_KEY": "test-only-key"})
    # Starting the app twice must also work.
    create_app({"TESTING": True, "DATABASE": db_path, "SECRET_KEY": "test-only-key"})
    with app.app_context():
        row = get_db().execute(
            "SELECT address_verified, address_verified_on FROM members"
        ).fetchone()
    assert (row[0], row[1]) == (0, None)


@pytest.mark.parametrize("days_later", [0, 3])
def test_req004_verify_address_uses_given_day(app, member_id, days_later):
    day = datetime(2026, 12, 1).date() + timedelta(days=days_later)
    with app.app_context():
        assert verify_address(member_id, today=day) is True
    assert _flag(app, member_id) == (True, day.isoformat())
