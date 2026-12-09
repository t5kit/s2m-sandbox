"""Tests for U-024: only the coordinator can create volunteer accounts (REQ-021).

DEC-008 (Q-016): the coordinator is a volunteer account with a coordinator
flag. The first coordinator is created with `flask create-coordinator`. The
coordinator creates and deactivates volunteer accounts and can hand the role
to another active volunteer.
"""

import sqlite3

import pytest
from werkzeug.security import generate_password_hash

from app.db import get_db

FRONT_DESK_HEADING = "<h1>Front desk</h1>"
ACCOUNTS_HEADING = "<h1>Volunteer accounts</h1>"

COORDINATOR = {"name": "Cora Elm", "email": "cora@example.org", "password": "coordinator pass"}
VOLUNTEER = {"name": "Vera Oak", "email": "vera@example.org", "password": "front desk shift"}
NEW_VOLUNTEER = {"name": "Nils Ash", "email": "nils@example.org", "password": "new volunteer pw"}
MEMBER = {
    "name": "Ada Birch",
    "email": "ada@example.org",
    "phone": "555-0101",
    "home_address": "12 Willow Lane, Maple Hollow",
    "password": "correct horse battery",
}


def _create_coordinator(app, account=COORDINATOR):
    return app.test_cli_runner().invoke(
        args=[
            "create-coordinator",
            "--name", account["name"],
            "--email", account["email"],
            "--password", account["password"],
        ]
    )


def _add_volunteer(app, account):
    with app.app_context():
        conn = get_db()
        cur = conn.execute(
            "INSERT INTO volunteers (name, email, password_hash) VALUES (?, ?, ?)",
            (account["name"], account["email"], generate_password_hash(account["password"])),
        )
        conn.commit()
        return cur.lastrowid


def _volunteer_row(app, email):
    with app.app_context():
        return get_db().execute(
            "SELECT * FROM volunteers WHERE email = ? COLLATE NOCASE", (email,)
        ).fetchone()


def _login(client, account):
    return client.post("/login", data={"email": account["email"], "password": account["password"]})


@pytest.fixture
def coordinator(app):
    assert _create_coordinator(app).exit_code == 0
    return COORDINATOR


@pytest.fixture
def volunteer_id(app):
    return _add_volunteer(app, VOLUNTEER)


@pytest.fixture
def member(client):
    assert client.post("/signup", data=MEMBER).status_code == 200
    return MEMBER


def _create_volunteer_via_web(client, account=NEW_VOLUNTEER):
    return client.post("/front-desk/volunteers", data=account)


# REQ-021: The coordinator can create a volunteer account.
def test_req021_coordinator_creates_volunteer_account_that_can_log_in(app, client, coordinator):
    _login(client, coordinator)
    page = client.get("/front-desk/volunteers")
    assert page.status_code == 200
    assert ACCOUNTS_HEADING in page.get_data(as_text=True)

    response = _create_volunteer_via_web(client)
    assert response.status_code == 302
    body = client.get("/front-desk/volunteers").get_data(as_text=True)
    assert "Volunteer account created for Nils Ash." in body
    assert "nils@example.org" in body

    row = _volunteer_row(app, NEW_VOLUNTEER["email"])
    assert row["active"] == 1
    assert row["is_coordinator"] == 0
    assert row["password_hash"] != NEW_VOLUNTEER["password"]

    client.post("/logout")
    assert _login(client, NEW_VOLUNTEER).headers["Location"] == "/front-desk"
    assert FRONT_DESK_HEADING in client.get("/front-desk").get_data(as_text=True)


def test_req021_coordinator_create_volunteer_requires_all_fields(app, client, coordinator):
    _login(client, coordinator)
    response = _create_volunteer_via_web(client, {"name": "Nils Ash", "email": "", "password": ""})
    assert response.status_code == 400
    body = response.get_data(as_text=True)
    assert "Email address is required." in body
    assert "Password is required." in body
    assert _volunteer_row(app, "") is None


@pytest.mark.parametrize("email", ["VERA@example.org", "ada@example.org", "cora@example.org"])
def test_req021_coordinator_cannot_reuse_an_email_address(app, client, coordinator, volunteer_id, member, email):
    _login(client, coordinator)
    response = _create_volunteer_via_web(client, {**NEW_VOLUNTEER, "email": email})
    assert response.status_code == 400
    assert "An account with this email address already exists." in response.get_data(as_text=True)
    with app.app_context():
        count = get_db().execute("SELECT COUNT(*) FROM volunteers").fetchone()[0]
    assert count == 2


# REQ-021: A volunteer who is not the coordinator cannot create volunteer accounts.
def test_req021_volunteer_who_is_not_coordinator_cannot_create_volunteers(app, client, coordinator, volunteer_id):
    _login(client, VOLUNTEER)
    assert client.get("/front-desk/volunteers").status_code == 403
    response = _create_volunteer_via_web(client)
    assert response.status_code == 403
    assert "coordinator only" in response.get_data(as_text=True)
    assert _volunteer_row(app, NEW_VOLUNTEER["email"]) is None


# REQ-021: Members and visitors cannot create volunteer accounts.
def test_req021_member_cannot_create_volunteers(app, client, member):
    _login(client, member)
    assert client.get("/front-desk/volunteers").status_code == 403
    assert _create_volunteer_via_web(client).status_code == 403
    assert _volunteer_row(app, NEW_VOLUNTEER["email"]) is None


def test_req021_visitor_cannot_create_volunteers(app, client):
    page = client.get("/front-desk/volunteers").get_data(as_text=True)
    assert ACCOUNTS_HEADING not in page
    assert 'type="password"' in page  # asked to log in instead
    response = _create_volunteer_via_web(client)
    assert ACCOUNTS_HEADING not in response.get_data(as_text=True)
    assert _volunteer_row(app, NEW_VOLUNTEER["email"]) is None


# REQ-021: Running the create-coordinator command creates a volunteer account
# with the coordinator flag, which can log in and reach the front desk screens.
def test_req021_create_coordinator_command_creates_flagged_volunteer(app, client):
    result = _create_coordinator(app)
    assert result.exit_code == 0, result.output
    assert "Created the coordinator account for Cora Elm." in result.output
    row = _volunteer_row(app, COORDINATOR["email"])
    assert row["is_coordinator"] == 1
    assert row["active"] == 1

    assert _login(client, COORDINATOR).headers["Location"] == "/front-desk"
    body = client.get("/front-desk").get_data(as_text=True)
    assert FRONT_DESK_HEADING in body
    assert 'href="/front-desk/volunteers"' in body


def test_req021_create_coordinator_command_asks_for_password_without_argument(app):
    result = app.test_cli_runner().invoke(
        args=["create-coordinator", "--name", "Cora Elm", "--email", "cora@example.org"],
        input="secret one\nsecret one\n",
    )
    assert result.exit_code == 0, result.output
    assert "secret one" not in result.output
    assert _volunteer_row(app, "cora@example.org")["is_coordinator"] == 1


def test_req021_create_coordinator_command_refuses_a_second_coordinator(app, coordinator):
    result = _create_coordinator(app, {**NEW_VOLUNTEER})
    assert result.exit_code != 0
    assert "A coordinator already exists." in result.output
    assert _volunteer_row(app, NEW_VOLUNTEER["email"]) is None


def test_req021_create_coordinator_command_refuses_a_used_email(app, volunteer_id):
    result = _create_coordinator(app, {**COORDINATOR, "email": VOLUNTEER["email"]})
    assert result.exit_code != 0
    assert _volunteer_row(app, VOLUNTEER["email"])["is_coordinator"] == 0


def test_req021_volunteers_table_gets_new_columns_on_an_older_database(db_path):
    """A database made before U-024 gets the coordinator and active columns."""
    conn = sqlite3.connect(db_path)
    conn.execute(
        "CREATE TABLE volunteers (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL,"
        " email TEXT NOT NULL UNIQUE COLLATE NOCASE, password_hash TEXT NOT NULL,"
        " created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP)"
    )
    conn.execute("INSERT INTO volunteers (name, email, password_hash) VALUES ('Old', 'old@example.org', 'x')")
    conn.commit()
    conn.close()

    from app import create_app

    app = create_app({"TESTING": True, "DATABASE": db_path, "SECRET_KEY": "test-only-key"})
    row = _volunteer_row(app, "old@example.org")
    assert row["is_coordinator"] == 0
    assert row["active"] == 1


# REQ-021: No web page creates a coordinator account or sets the coordinator
# flag, except the hand-over.
def test_req021_creating_a_volunteer_on_the_web_never_sets_the_flag(app, client, coordinator):
    _login(client, coordinator)
    _create_volunteer_via_web(client, {**NEW_VOLUNTEER, "is_coordinator": "1", "coordinator": "on"})
    assert _volunteer_row(app, NEW_VOLUNTEER["email"])["is_coordinator"] == 0


def test_req021_only_hand_over_route_can_set_the_flag(app):
    rules = {
        rule.rule for rule in app.url_map.iter_rules()
        if rule.endpoint.startswith("volunteer_accounts.")
    }
    assert rules == {
        "/front-desk/volunteers",
        "/front-desk/volunteers/<int:volunteer_id>/deactivate",
        "/front-desk/volunteers/<int:volunteer_id>/hand-over",
    }


# REQ-021: The coordinator can deactivate a volunteer account; a deactivated
# volunteer can no longer log in or reach the front desk screens.
def test_req021_coordinator_deactivates_volunteer_who_then_cannot_log_in(app, client, coordinator, volunteer_id):
    _login(client, coordinator)
    response = client.post(f"/front-desk/volunteers/{volunteer_id}/deactivate")
    assert response.status_code == 302
    assert "The volunteer account of Vera Oak is deactivated." in client.get(
        "/front-desk/volunteers"
    ).get_data(as_text=True)
    assert _volunteer_row(app, VOLUNTEER["email"])["active"] == 0

    client.post("/logout")
    response = _login(client, VOLUNTEER)
    assert response.status_code == 400
    assert FRONT_DESK_HEADING not in client.get("/front-desk").get_data(as_text=True)


def test_req021_deactivated_volunteer_already_logged_in_loses_front_desk(app, coordinator, volunteer_id):
    coordinator_client = app.test_client()
    volunteer_client = app.test_client()
    _login(volunteer_client, VOLUNTEER)
    assert FRONT_DESK_HEADING in volunteer_client.get("/front-desk").get_data(as_text=True)

    _login(coordinator_client, coordinator)
    coordinator_client.post(f"/front-desk/volunteers/{volunteer_id}/deactivate")

    assert FRONT_DESK_HEADING not in volunteer_client.get("/front-desk").get_data(as_text=True)


def test_req021_coordinator_cannot_deactivate_own_account(app, client, coordinator):
    _login(client, coordinator)
    own_id = _volunteer_row(app, COORDINATOR["email"])["id"]
    client.post(f"/front-desk/volunteers/{own_id}/deactivate")
    assert _volunteer_row(app, COORDINATOR["email"])["active"] == 1


def test_req021_deactivating_unknown_volunteer_is_404(client, coordinator):
    _login(client, coordinator)
    assert client.post("/front-desk/volunteers/999/deactivate").status_code == 404


# REQ-021: A volunteer who is not the coordinator, a member or a visitor
# cannot deactivate volunteer accounts.
def test_req021_volunteer_who_is_not_coordinator_cannot_deactivate(app, client, coordinator, volunteer_id):
    other_id = _add_volunteer(app, NEW_VOLUNTEER)
    _login(client, VOLUNTEER)
    assert client.post(f"/front-desk/volunteers/{other_id}/deactivate").status_code == 403
    assert _volunteer_row(app, NEW_VOLUNTEER["email"])["active"] == 1


def test_req021_coordinator_page_offers_deactivate_and_shows_deactivated(app, client, coordinator, volunteer_id):
    """U-025: the coordinator deactivates from the volunteer accounts screen."""
    _login(client, coordinator)
    action = f'action="/front-desk/volunteers/{volunteer_id}/deactivate"'
    body = client.get("/front-desk/volunteers").get_data(as_text=True)
    assert action in body

    client.post(f"/front-desk/volunteers/{volunteer_id}/deactivate")
    body = client.get("/front-desk/volunteers").get_data(as_text=True)
    assert action not in body
    assert "Vera Oak (vera@example.org)" in body
    assert ", deactivated" in body


def test_req021_deactivated_volunteer_cannot_post_front_desk_actions(app, coordinator, volunteer_id):
    """U-025: a deactivated volunteer's session no longer counts as a volunteer."""
    volunteer_client = app.test_client()
    _login(volunteer_client, VOLUNTEER)
    coordinator_client = app.test_client()
    _login(coordinator_client, coordinator)
    coordinator_client.post(f"/front-desk/volunteers/{volunteer_id}/deactivate")

    response = volunteer_client.post("/front-desk/tools/1/pick-up")
    assert response.status_code == 200
    assert 'type="password"' in response.get_data(as_text=True)  # asked to log in


def test_req021_visitor_cannot_deactivate(app, client, coordinator, volunteer_id):
    """U-025: a visitor who is not logged in gets the login form, nothing changes."""
    response = client.post(f"/front-desk/volunteers/{volunteer_id}/deactivate")
    body = response.get_data(as_text=True)
    assert 'type="password"' in body
    assert "is deactivated" not in body
    assert _volunteer_row(app, VOLUNTEER["email"])["active"] == 1


def test_req021_member_and_visitor_cannot_deactivate(app, client, member, volunteer_id):
    client.post(f"/front-desk/volunteers/{volunteer_id}/deactivate")
    _login(client, member)
    assert client.post(f"/front-desk/volunteers/{volunteer_id}/deactivate").status_code == 403
    assert _volunteer_row(app, VOLUNTEER["email"])["active"] == 1


# REQ-021: The coordinator can hand the role to another active volunteer;
# afterwards that volunteer has the flag, and the previous coordinator no
# longer has it but remains a volunteer.
def test_req021_coordinator_hands_role_to_another_volunteer(app, client, coordinator, volunteer_id):
    _login(client, coordinator)
    response = client.post(f"/front-desk/volunteers/{volunteer_id}/hand-over")
    assert response.status_code == 302
    assert _volunteer_row(app, VOLUNTEER["email"])["is_coordinator"] == 1
    previous = _volunteer_row(app, COORDINATOR["email"])
    assert previous["is_coordinator"] == 0
    assert previous["active"] == 1

    # The previous coordinator is still a volunteer, but no longer coordinator.
    assert FRONT_DESK_HEADING in client.get("/front-desk").get_data(as_text=True)
    assert client.get("/front-desk/volunteers").status_code == 403

    # The new coordinator can now create volunteer accounts.
    client.post("/logout")
    _login(client, VOLUNTEER)
    assert _create_volunteer_via_web(client).status_code == 302
    assert _volunteer_row(app, NEW_VOLUNTEER["email"]) is not None


def test_req021_role_cannot_go_to_a_deactivated_volunteer(app, client, coordinator, volunteer_id):
    _login(client, coordinator)
    client.post(f"/front-desk/volunteers/{volunteer_id}/deactivate")
    client.post(f"/front-desk/volunteers/{volunteer_id}/hand-over")
    assert _volunteer_row(app, VOLUNTEER["email"])["is_coordinator"] == 0
    assert _volunteer_row(app, COORDINATOR["email"])["is_coordinator"] == 1


# REQ-021: A volunteer who is not the coordinator cannot hand over or take
# the coordinator role.
def test_req021_volunteer_who_is_not_coordinator_cannot_take_or_hand_over_role(app, client, coordinator, volunteer_id):
    other_id = _add_volunteer(app, NEW_VOLUNTEER)
    _login(client, VOLUNTEER)
    assert client.post(f"/front-desk/volunteers/{volunteer_id}/hand-over").status_code == 403
    assert client.post(f"/front-desk/volunteers/{other_id}/hand-over").status_code == 403
    assert _volunteer_row(app, VOLUNTEER["email"])["is_coordinator"] == 0
    assert _volunteer_row(app, NEW_VOLUNTEER["email"])["is_coordinator"] == 0
    assert _volunteer_row(app, COORDINATOR["email"])["is_coordinator"] == 1


def test_req021_member_cannot_take_coordinator_role(app, client, coordinator, volunteer_id, member):
    _login(client, member)
    assert client.post(f"/front-desk/volunteers/{volunteer_id}/hand-over").status_code == 403
    assert _volunteer_row(app, VOLUNTEER["email"])["is_coordinator"] == 0
