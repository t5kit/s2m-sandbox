"""Tests for U-026: the coordinator hands the coordinator role to another
volunteer (REQ-021, DEC-008).

The basic hand-over and the refusal for non-coordinators are also checked in
test_volunteer_accounts.py; these tests cover the limits around it.
"""

import pytest
from werkzeug.security import generate_password_hash

from app.db import get_db

COORDINATOR = {"name": "Cora Elm", "email": "cora@example.org", "password": "coordinator pass"}
VOLUNTEER = {"name": "Vera Oak", "email": "vera@example.org", "password": "front desk shift"}
OTHER = {"name": "Nils Ash", "email": "nils@example.org", "password": "another volunteer"}


def _add_volunteer(app, account, is_coordinator=False):
    with app.app_context():
        conn = get_db()
        cur = conn.execute(
            "INSERT INTO volunteers (name, email, password_hash, is_coordinator)"
            " VALUES (?, ?, ?, ?)",
            (
                account["name"],
                account["email"],
                generate_password_hash(account["password"]),
                1 if is_coordinator else 0,
            ),
        )
        conn.commit()
        return cur.lastrowid


def _coordinator_ids(app):
    with app.app_context():
        rows = get_db().execute(
            "SELECT id FROM volunteers WHERE is_coordinator = 1"
        ).fetchall()
    return [row["id"] for row in rows]


def _login(client, account):
    return client.post("/login", data={"email": account["email"], "password": account["password"]})


@pytest.fixture
def ids(app):
    return {
        "coordinator": _add_volunteer(app, COORDINATOR, is_coordinator=True),
        "volunteer": _add_volunteer(app, VOLUNTEER),
        "other": _add_volunteer(app, OTHER),
    }


# REQ-021: The coordinator can hand the role to another active volunteer;
# afterwards that volunteer has the flag and the previous coordinator does not.
def test_req021_hand_over_leaves_exactly_one_coordinator(app, client, ids):
    _login(client, COORDINATOR)
    response = client.post(f"/front-desk/volunteers/{ids['volunteer']}/hand-over")
    assert response.status_code == 302
    assert response.headers["Location"] == "/front-desk"
    assert "Vera Oak is now the coordinator." in client.get("/front-desk").get_data(as_text=True)
    assert _coordinator_ids(app) == [ids["volunteer"]]


def test_req021_volunteer_list_offers_hand_over_for_other_active_volunteers(app, client, ids):
    _login(client, COORDINATOR)
    body = client.get("/front-desk/volunteers").get_data(as_text=True)
    assert f"/front-desk/volunteers/{ids['volunteer']}/hand-over" in body
    assert f"/front-desk/volunteers/{ids['other']}/hand-over" in body
    assert f"/front-desk/volunteers/{ids['coordinator']}/hand-over" not in body


def test_req021_new_coordinator_can_hand_the_role_on_again(app, client, ids):
    _login(client, COORDINATOR)
    client.post(f"/front-desk/volunteers/{ids['volunteer']}/hand-over")
    client.post("/logout")

    _login(client, VOLUNTEER)
    assert client.post(f"/front-desk/volunteers/{ids['other']}/hand-over").status_code == 302
    assert _coordinator_ids(app) == [ids["other"]]


def test_req021_coordinator_cannot_hand_role_to_self(app, client, ids):
    _login(client, COORDINATOR)
    client.post(f"/front-desk/volunteers/{ids['coordinator']}/hand-over")
    assert "The coordinator role can only go to another active volunteer." in client.get(
        "/front-desk/volunteers"
    ).get_data(as_text=True)
    assert _coordinator_ids(app) == [ids["coordinator"]]


def test_req021_hand_over_to_unknown_volunteer_is_404(app, client, ids):
    _login(client, COORDINATOR)
    assert client.post("/front-desk/volunteers/999/hand-over").status_code == 404
    assert _coordinator_ids(app) == [ids["coordinator"]]


def test_req021_hand_over_is_post_only(client, ids):
    _login(client, COORDINATOR)
    assert client.get(f"/front-desk/volunteers/{ids['volunteer']}/hand-over").status_code == 405


# REQ-021: A volunteer who is not the coordinator cannot hand over or take
# the coordinator role.
def test_req021_previous_coordinator_cannot_take_the_role_back(app, client, ids):
    _login(client, COORDINATOR)
    client.post(f"/front-desk/volunteers/{ids['volunteer']}/hand-over")
    response = client.post(f"/front-desk/volunteers/{ids['coordinator']}/hand-over")
    assert response.status_code == 403
    assert _coordinator_ids(app) == [ids["volunteer"]]


def test_req021_visitor_cannot_take_the_role(app, client, ids):
    response = client.post(f"/front-desk/volunteers/{ids['volunteer']}/hand-over")
    assert 'type="password"' in response.get_data(as_text=True)  # asked to log in
    assert _coordinator_ids(app) == [ids["coordinator"]]
