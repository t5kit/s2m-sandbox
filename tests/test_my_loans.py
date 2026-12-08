"""Tests for U-012: members can see the due date of each of their loans
(REQ-010).

Loans are started with `pick_up_tool` at fixed times, so the due dates are
known (ASM-004, Q-006: 14 days after the pickup day).
"""

from datetime import datetime, timezone

from app.db import get_db
from app.loans import pick_up_tool, return_tool
from app.reservations import reserve_tool
from test_catalog import add_tool

ADA = {
    "name": "Ada Birch",
    "email": "ada@example.org",
    "phone": "555-0101",
    "home_address": "12 Willow Lane, Maple Hollow",
    "password": "correct horse battery",
}
BEN = {
    "name": "Ben Alder",
    "email": "ben@example.org",
    "phone": "555-0102",
    "home_address": "3 Elm Road, Maple Hollow",
    "password": "another long password",
}


def _sign_up(client, member):
    assert client.post("/signup", data=member).status_code == 200
    with client.application.app_context():
        return get_db().execute(
            "SELECT id FROM members WHERE email = ?", (member["email"],)
        ).fetchone()[0]


def _login(client, member):
    response = client.post("/login", data={"email": member["email"], "password": member["password"]})
    assert response.status_code == 302


def _lend(app, name, member_id, picked_up_at):
    """Add a tool and lend it to the member, picked up at `picked_up_at`."""
    tool_id = add_tool(app, name, "tool.jpg", f"A {name.lower()}.", "Hand tools")
    with app.app_context():
        assert reserve_tool(tool_id, member_id, now=picked_up_at) is not None
        assert pick_up_tool(tool_id, now=picked_up_at) is not None
    return tool_id


def _loan_items(body):
    """The text of each entry of the loans list on the page."""
    start = body.find('<ul class="loan-list">')
    if start == -1:
        return []
    section = body[start:body.index("</ul>", start)]
    return [" ".join(item.split("</li>")[0].split()) for item in section.split("<li")[1:]]


# REQ-010: The member can see the due date of each of their loans.
def test_req010_member_sees_due_date_of_each_of_their_loans(app, client):
    ada = _sign_up(client, ADA)
    hammer = _lend(app, "Claw hammer", ada, datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc))
    saw = _lend(app, "Hand saw", ada, datetime(2026, 12, 5, 10, 0, tzinfo=timezone.utc))
    _login(client, ADA)

    response = client.get("/my-loans")

    assert response.status_code == 200
    body = response.get_data(as_text=True)
    items = _loan_items(body)
    assert len(items) == 2
    assert any("Claw hammer" in i and "2026-12-15" in i for i in items)
    assert any("Hand saw" in i and "2026-12-19" in i for i in items)
    assert f'data-tool-id="{hammer}"' in body
    assert f'data-tool-id="{saw}"' in body


def test_req010_member_does_not_see_other_members_loans(app, client):
    ada = _sign_up(client, ADA)
    ben = _sign_up(client, BEN)
    _lend(app, "Claw hammer", ada, datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc))
    _lend(app, "Pipe wrench", ben, datetime(2026, 12, 2, 10, 0, tzinfo=timezone.utc))
    _login(client, BEN)

    items = _loan_items(client.get("/my-loans").get_data(as_text=True))

    assert len(items) == 1
    assert "Pipe wrench" in items[0] and "2026-12-16" in items[0]


def test_req010_returned_loans_are_no_longer_listed(app, client):
    ada = _sign_up(client, ADA)
    hammer = _lend(app, "Claw hammer", ada, datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc))
    with app.app_context():
        assert return_tool(hammer)
    _login(client, ADA)

    body = client.get("/my-loans").get_data(as_text=True)

    assert _loan_items(body) == []
    assert "You have no tools on loan." in body


def test_req010_loans_page_is_for_logged_in_members_only(app, client):
    ada = _sign_up(client, ADA)
    _lend(app, "Claw hammer", ada, datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc))

    body = client.get("/my-loans").get_data(as_text=True)

    assert "Claw hammer" not in body
    assert 'action="/login"' in body
    assert 'name="next" value="/my-loans"' in body


def test_req010_member_reaches_loans_page_from_the_menu(client):
    _sign_up(client, ADA)
    assert 'href="/my-loans"' not in client.get("/").get_data(as_text=True)
    _login(client, ADA)
    assert 'href="/my-loans"' in client.get("/").get_data(as_text=True)
