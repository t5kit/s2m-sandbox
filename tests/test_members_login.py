"""Tests for U-006: members can log in and log out (REQ-002)."""

import pytest

from app.auth import login_required

MEMBER = {
    "name": "Ada Birch",
    "email": "ada@example.org",
    "phone": "555-0101",
    "home_address": "12 Willow Lane, Maple Hollow",
    "password": "correct horse battery",
}


@pytest.fixture
def app(app):
    """The app with one members-only page, marked with `login_required`."""

    @app.get("/test-members-only")
    @login_required
    def members_only():
        return "secret members page"

    return app


@pytest.fixture
def member(client):
    response = client.post("/signup", data=MEMBER)
    assert response.status_code == 200
    return MEMBER


def _login(client, email, password, **extra):
    return client.post("/login", data={"email": email, "password": password, **extra})


def _logged_in_member_id(client):
    with client.session_transaction() as sess:
        return sess.get("member_id")


def test_req002_login_form_asks_for_email_and_password(client):
    body = client.get("/login").get_data(as_text=True)
    assert 'name="email"' in body
    assert 'type="password"' in body
    assert 'href="/login"' in client.get("/").get_data(as_text=True)


# REQ-002: A member who enters their correct email address and password is logged in.
def test_req002_correct_email_and_password_logs_member_in(client, member):
    response = _login(client, member["email"], member["password"])
    assert response.status_code == 302
    assert _logged_in_member_id(client) is not None
    body = client.get("/").get_data(as_text=True)
    assert "Logged in as Ada Birch" in body
    assert client.get("/test-members-only").get_data(as_text=True) == "secret members page"


def test_req002_login_email_ignores_case_like_signup(client, member):
    """Q-020: the email lookup uses the same case-insensitive rule as sign-up."""
    _login(client, "  ADA@Example.org ", member["password"])
    assert _logged_in_member_id(client) is not None


def test_req002_login_returns_to_the_requested_members_only_page(client, member):
    response = client.get("/test-members-only")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    response = _login(client, member["email"], member["password"], next="/test-members-only?")
    assert response.headers["Location"].startswith("/test-members-only")


def test_req002_login_never_redirects_to_another_site(client, member):
    response = _login(client, member["email"], member["password"], next="//evil.example/")
    assert response.headers["Location"] == "/"


# REQ-002: A wrong password or unknown email address shows an error and does
# not log anyone in.
@pytest.mark.parametrize(
    "email, password",
    [
        ("ada@example.org", "wrong password"),
        ("nobody@example.org", "correct horse battery"),
        ("", ""),
    ],
    ids=["wrong-password", "unknown-email", "empty"],
)
def test_req002_wrong_credentials_show_error_and_do_not_log_in(client, member, email, password):
    response = _login(client, email, password)
    assert response.status_code == 400
    assert "Incorrect email address or password." in response.get_data(as_text=True)
    assert _logged_in_member_id(client) is None
    assert client.get("/test-members-only").status_code == 302


# REQ-002: A logged-in member can log out; after logging out, member-only
# pages require logging in again.
def test_req002_logout_requires_login_again_for_members_only_pages(client, member):
    _login(client, member["email"], member["password"])
    assert client.get("/test-members-only").status_code == 200
    assert "Log out" in client.get("/").get_data(as_text=True)

    response = client.post("/logout")
    assert response.status_code == 302
    assert _logged_in_member_id(client) is None
    response = client.get("/test-members-only")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert "Logged in as" not in client.get("/").get_data(as_text=True)

    _login(client, member["email"], member["password"])
    assert client.get("/test-members-only").status_code == 200


def test_req002_members_only_page_refuses_visitors(client):
    response = client.get("/test-members-only")
    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
