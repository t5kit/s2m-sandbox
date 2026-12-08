"""Tests for U-013: members can extend a loan once by 14 days when nobody is
waiting (REQ-011, ASM-005).

Loans are started with `pick_up_tool` at fixed times, so the due dates are
known (14 days after the pickup day, Q-006).
"""

from datetime import datetime, timezone

from app.db import get_db
from app.waiting_list import join_waiting_list
from test_my_loans import ADA, BEN, _lend, _loan_items, _login, _sign_up

PICKUP = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)  # due 2026-12-15


def _due_date(app, tool_id):
    with app.app_context():
        return get_db().execute(
            "SELECT due_date FROM loans WHERE tool_id = ? AND returned_at IS NULL",
            (tool_id,),
        ).fetchone()[0]


def _loan_id(app, tool_id):
    with app.app_context():
        return get_db().execute(
            "SELECT id FROM loans WHERE tool_id = ? AND returned_at IS NULL", (tool_id,)
        ).fetchone()[0]


# REQ-011: A member can extend their own loan; the due date moves 14 days later.
def test_req011_member_extends_own_loan_by_14_days(app, client):
    ada = _sign_up(client, ADA)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    loan_id = _loan_id(app, hammer)
    _login(client, ADA)
    page = client.get("/my-loans").get_data(as_text=True)
    assert f'action="/my-loans/{loan_id}/extend"' in page

    response = client.post(f"/my-loans/{loan_id}/extend")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/my-loans")
    assert _due_date(app, hammer) == "2026-12-29"
    body = client.get("/my-loans").get_data(as_text=True)
    assert "You extended your loan of Claw hammer. It is now due back on 2026-12-29." in body
    items = _loan_items(body)
    assert len(items) == 1 and "2026-12-29" in items[0]
    assert f'action="/my-loans/{loan_id}/extend"' not in body


def test_req011_member_cannot_extend_another_members_loan(app, client):
    ada = _sign_up(client, ADA)
    _sign_up(client, BEN)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    loan_id = _loan_id(app, hammer)
    _login(client, BEN)

    response = client.post(f"/my-loans/{loan_id}/extend")

    assert response.status_code == 404
    assert _due_date(app, hammer) == "2026-12-15"


def test_req011_visitor_not_logged_in_cannot_extend(app, client):
    ada = _sign_up(client, ADA)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    loan_id = _loan_id(app, hammer)

    response = client.post(f"/my-loans/{loan_id}/extend")

    assert response.status_code == 302
    assert "/login" in response.headers["Location"]
    assert _due_date(app, hammer) == "2026-12-15"


# REQ-011: A loan that has already been extended once cannot be extended again.
def test_req011_loan_cannot_be_extended_twice(app, client):
    ada = _sign_up(client, ADA)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    loan_id = _loan_id(app, hammer)
    _login(client, ADA)
    client.post(f"/my-loans/{loan_id}/extend")
    assert _due_date(app, hammer) == "2026-12-29"

    response = client.post(f"/my-loans/{loan_id}/extend")

    assert response.status_code == 302
    assert _due_date(app, hammer) == "2026-12-29"
    body = client.get("/my-loans").get_data(as_text=True)
    assert "cannot be extended again: a loan can be extended only once." in body
    assert "Already extended once" in body


# REQ-011, ASM-005: no extension while another member is on the tool's waiting list.
def test_req011_loan_cannot_be_extended_while_another_member_is_waiting(app, client):
    ada = _sign_up(client, ADA)
    ben = _sign_up(client, BEN)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    loan_id = _loan_id(app, hammer)
    with app.app_context():
        join_waiting_list(hammer, ben)
    _login(client, ADA)
    page = client.get("/my-loans").get_data(as_text=True)
    assert f'action="/my-loans/{loan_id}/extend"' not in page
    assert "Cannot be extended: someone else is on the waiting list for this tool." in page

    response = client.post(f"/my-loans/{loan_id}/extend")

    assert response.status_code == 302
    assert _due_date(app, hammer) == "2026-12-15"
    body = client.get("/my-loans").get_data(as_text=True)
    assert (
        "Your loan of Claw hammer cannot be extended because another member"
        " is on the waiting list for it." in body
    )


def test_req011_waiting_list_of_another_tool_does_not_block_extension(app, client):
    ada = _sign_up(client, ADA)
    ben = _sign_up(client, BEN)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    saw = _lend(app, "Hand saw", ben, PICKUP)
    with app.app_context():
        join_waiting_list(saw, ada)
    _login(client, ADA)

    client.post(f"/my-loans/{_loan_id(app, hammer)}/extend")

    assert _due_date(app, hammer) == "2026-12-29"


def test_req011_borrower_on_own_tools_waiting_list_does_not_block_extension(app, client):
    ada = _sign_up(client, ADA)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    with app.app_context():
        join_waiting_list(hammer, ada)
    _login(client, ADA)

    client.post(f"/my-loans/{_loan_id(app, hammer)}/extend")

    assert _due_date(app, hammer) == "2026-12-29"


def test_req011_returned_loan_cannot_be_extended(app, client):
    from app.loans import return_tool

    ada = _sign_up(client, ADA)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    loan_id = _loan_id(app, hammer)
    with app.app_context():
        assert return_tool(hammer)
    _login(client, ADA)

    assert client.post(f"/my-loans/{loan_id}/extend").status_code == 404
