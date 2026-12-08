"""Tests for U-005: residents can sign up as members (REQ-001)."""

import re
import sqlite3

import pytest
from werkzeug.security import check_password_hash

VALID = {
    "name": "Ada Birch",
    "email": "ada@example.org",
    "phone": "555-0101",
    "home_address": "12 Willow Lane, Maple Hollow",
    "password": "correct horse battery",
}
FIELDS = list(VALID)


def _members(db_path):
    with sqlite3.connect(db_path) as conn:
        conn.row_factory = sqlite3.Row
        return [dict(r) for r in conn.execute("SELECT * FROM members ORDER BY id")]


# REQ-001: The sign-up form asks for name, email address, phone number,
# home address and password.
def test_req001_signup_form_asks_for_all_fields(client):
    response = client.get("/signup")
    assert response.status_code == 200
    body = response.get_data(as_text=True)
    assert re.search(r'<form[^>]*method="post"', body)
    for field in FIELDS:
        assert re.search(rf'<(input|textarea)[^>]*name="{field}"', body), field
    for label in ["Name", "Email address", "Phone number", "Home address", "Password"]:
        assert f">{label}</label>" in body, label
    assert re.search(r'<input[^>]*name="password"[^>]*type="password"', body)


def test_req001_signup_form_is_linked_from_every_page(client):
    assert 'href="/signup"' in client.get("/").get_data(as_text=True)


# REQ-001: Submitting the form with all fields filled creates a member account.
def test_req001_complete_signup_creates_member_account(client, db_path):
    response = client.post("/signup", data=VALID)
    assert response.status_code == 200
    assert "Welcome, Ada Birch" in response.get_data(as_text=True)
    members = _members(db_path)
    assert len(members) == 1
    member = members[0]
    for field in ["name", "email", "phone", "home_address"]:
        assert member[field] == VALID[field]


def test_req001_password_is_stored_hashed(client, db_path):
    client.post("/signup", data=VALID)
    member = _members(db_path)[0]
    assert VALID["password"] not in member.values()
    assert check_password_hash(member["password_hash"], VALID["password"])


def test_req001_two_different_residents_can_sign_up(client, db_path):
    client.post("/signup", data=VALID)
    other = dict(VALID, name="Ben Oak", email="ben@example.org")
    assert client.post("/signup", data=other).status_code == 200
    assert [m["email"] for m in _members(db_path)] == ["ada@example.org", "ben@example.org"]


# REQ-001: Submitting the form with any of these fields missing shows an
# error and creates no account.
@pytest.mark.parametrize("missing", FIELDS)
def test_req001_missing_field_shows_error_and_creates_no_account(client, db_path, missing):
    data = {k: v for k, v in VALID.items() if k != missing}
    response = client.post("/signup", data=data)
    assert response.status_code == 400
    assert "is required" in response.get_data(as_text=True)
    assert _members(db_path) == []


@pytest.mark.parametrize("blank", FIELDS)
def test_req001_blank_field_shows_error_and_creates_no_account(client, db_path, blank):
    response = client.post("/signup", data=dict(VALID, **{blank: "   "}))
    assert response.status_code == 400
    assert "is required" in response.get_data(as_text=True)
    assert _members(db_path) == []


def test_req001_error_keeps_entered_values_but_not_password(client):
    data = dict(VALID, phone="")
    body = client.post("/signup", data=data).get_data(as_text=True)
    assert "Phone number is required." in body
    assert 'value="ada@example.org"' in body
    assert VALID["password"] not in body


# REQ-001: Signing up with an email address that already belongs to a member
# shows an error and creates no account.
def test_req001_duplicate_email_shows_error_and_creates_no_account(client, db_path):
    client.post("/signup", data=VALID)
    again = dict(VALID, name="Someone Else", phone="555-0199")
    response = client.post("/signup", data=again)
    assert response.status_code == 400
    assert "already exists" in response.get_data(as_text=True)
    members = _members(db_path)
    assert len(members) == 1
    assert members[0]["name"] == "Ada Birch"


def test_req001_duplicate_email_is_detected_ignoring_case_and_spaces(client, db_path):
    """Q-019 (assumption): emails differing only in case are the same address."""
    client.post("/signup", data=VALID)
    again = dict(VALID, email="  ADA@Example.ORG ")
    response = client.post("/signup", data=again)
    assert response.status_code == 400
    assert "already exists" in response.get_data(as_text=True)
    assert len(_members(db_path)) == 1
