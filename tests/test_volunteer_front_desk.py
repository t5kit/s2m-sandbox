"""Tests for U-010: volunteers log in and reach the front desk screens (REQ-020).

Q-017 (assumption): a volunteer account is a separate account with its own
email address and password, using the same login page as members. Creating
volunteer accounts through the website is U-024, so these tests store
volunteer accounts directly in the database.
"""

import pytest
from werkzeug.security import generate_password_hash

from app.db import get_db
from test_catalog import add_tool

FRONT_DESK_HEADING = "<h1>Front desk</h1>"

VOLUNTEER = {
    "name": "Vera Oak",
    "email": "vera@example.org",
    "password": "front desk shift",
}

MEMBER = {
    "name": "Ada Birch",
    "email": "ada@example.org",
    "phone": "555-0101",
    "home_address": "12 Willow Lane, Maple Hollow",
    "password": "correct horse battery",
}


@pytest.fixture
def volunteer(app):
    with app.app_context():
        conn = get_db()
        conn.execute(
            "INSERT INTO volunteers (name, email, password_hash) VALUES (?, ?, ?)",
            (
                VOLUNTEER["name"],
                VOLUNTEER["email"],
                generate_password_hash(VOLUNTEER["password"]),
            ),
        )
        conn.commit()
    return VOLUNTEER


@pytest.fixture
def member(client):
    assert client.post("/signup", data=MEMBER).status_code == 200
    return MEMBER


def _login(client, email, password, **extra):
    return client.post("/login", data={"email": email, "password": password, **extra})


# REQ-020: A volunteer can log in with their own account and reach the front
# desk screens.
def test_req020_volunteer_logs_in_on_login_page_and_reaches_front_desk(client, volunteer):
    response = _login(client, volunteer["email"], volunteer["password"])
    assert response.status_code == 302
    assert response.headers["Location"] == "/front-desk"

    response = client.get("/front-desk")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert FRONT_DESK_HEADING in body
    assert "Logged in as Vera Oak" in body


def test_req020_volunteer_login_ignores_email_case(client, volunteer):
    _login(client, "  VERA@Example.org ", volunteer["password"])
    assert FRONT_DESK_HEADING in client.get("/front-desk").get_data(as_text=True)


def test_req020_visitor_logging_in_from_front_desk_returns_there(client, volunteer):
    body = client.get("/front-desk").get_data(as_text=True)
    assert 'name="next" value="/front-desk"' in body
    response = _login(client, volunteer["email"], volunteer["password"], next="/front-desk")
    assert response.headers["Location"] == "/front-desk"


def test_req020_volunteer_wrong_password_is_not_logged_in(client, volunteer):
    response = _login(client, volunteer["email"], "wrong password")
    assert response.status_code == 400
    assert "Incorrect email address or password." in response.get_data(as_text=True)
    assert FRONT_DESK_HEADING not in client.get("/front-desk").get_data(as_text=True)


def test_req020_volunteer_logout_closes_front_desk(client, volunteer):
    _login(client, volunteer["email"], volunteer["password"])
    client.post("/logout")
    assert FRONT_DESK_HEADING not in client.get("/front-desk").get_data(as_text=True)


def test_req020_volunteer_is_not_treated_as_a_member(app, client, volunteer):
    """Q-017: a volunteer account is separate from member accounts."""
    _login(client, volunteer["email"], volunteer["password"])
    with client.session_transaction() as sess:
        assert sess.get("member_id") is None


# REQ-020: Visitors who are not logged in are refused access to front desk
# screens.
def test_req020_visitor_not_logged_in_is_refused_front_desk(client, volunteer):
    response = client.get("/front-desk")
    # 200, like every public page (U-001 test), but with the login form.
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert FRONT_DESK_HEADING not in body
    # The visitor is asked to log in instead.
    assert 'type="password"' in body


# REQ-020: Logged-in members without a volunteer account are refused access to
# front desk screens.
def test_req020_logged_in_member_is_refused_front_desk(client, member, volunteer):
    _login(client, member["email"], member["password"])
    with client.session_transaction() as sess:
        assert sess.get("member_id") is not None
    response = client.get("/front-desk")
    assert response.status_code == 403
    body = response.get_data(as_text=True)
    assert FRONT_DESK_HEADING not in body
    assert "volunteers only" in body


def test_req020_member_cannot_log_in_with_volunteer_password(client, member, volunteer):
    response = _login(client, member["email"], volunteer["password"])
    assert response.status_code == 400
    assert FRONT_DESK_HEADING not in client.get("/front-desk").get_data(as_text=True)


# REQ-020 / REQ-008: a volunteer account is not a member account, so a
# logged-in volunteer is not offered the reserve form in the catalog.
def test_req020_logged_in_volunteer_is_not_offered_reserve_in_catalog(app, client, volunteer):
    tool_id = add_tool(app, "Hedge trimmer", "hedge.jpg", "Electric trimmer.", "Garden")
    _login(client, volunteer["email"], volunteer["password"])
    body = client.get("/catalog").get_data(as_text=True)
    assert "Available now" in body
    assert 'class="reserve-form"' not in body
    assert f'action="/tools/{tool_id}/reserve"' not in body
    assert "Log in to reserve" not in body
