"""Tests for U-030: members can see a list of their past loans with the tool,
the pickup date and the return date (REQ-027).

Past loans are loans whose tool was returned (ASM-011, Q-032). The list is a
"Past loans" section of the "My loans" page. Times are at midday UTC so the
displayed calendar dates do not depend on the server's time zone.
"""

from datetime import datetime, timedelta, timezone

from app.db import get_db
from app.loans import pick_up_tool, return_tool
from app.reservations import expire_reservations, reserve_tool
from test_catalog import add_tool
from test_my_loans import ADA, BEN, _lend, _login, _sign_up


def _at(day):
    return datetime(2026, 12, day, 12, 0, tzinfo=timezone.utc)


def _past_loan_items(body):
    """The text of each entry of the past loans list on the page."""
    start = body.find('<ul class="past-loan-list">')
    if start == -1:
        return []
    section = body[start:body.index("</ul>", start)]
    return [" ".join(item.split("</li>")[0].split()) for item in section.split("<li")[1:]]


def _lend_and_return(app, name, member_id, picked_up_day, returned_day):
    tool_id = _lend(app, name, member_id, _at(picked_up_day))
    with app.app_context():
        assert return_tool(tool_id, now=_at(returned_day))
    return tool_id


# REQ-027 (ASM-011): one entry per returned loan, with tool, pickup and return date.
def test_req027_member_sees_each_returned_loan_with_tool_pickup_and_return_date(app, client):
    ada = _sign_up(client, ADA)
    hammer = _lend_and_return(app, "Claw hammer", ada, 1, 8)
    _lend_and_return(app, "Hand saw", ada, 2, 10)
    # The same tool borrowed a second time is a second entry.
    with app.app_context():
        assert reserve_tool(hammer, ada, now=_at(11)) is not None
        assert pick_up_tool(hammer, now=_at(11)) is not None
        assert return_tool(hammer, now=_at(20))
    _login(client, ADA)

    response = client.get("/my-loans")

    assert response.status_code == 200
    items = _past_loan_items(response.get_data(as_text=True))
    assert len(items) == 3
    assert any("Claw hammer" in i and "2026-12-01" in i and "2026-12-08" in i for i in items)
    assert any("Hand saw" in i and "2026-12-02" in i and "2026-12-10" in i for i in items)
    assert any("Claw hammer" in i and "2026-12-11" in i and "2026-12-20" in i for i in items)


# REQ-027 (ASM-011): a loan that is still out is not a past loan.
def test_req027_loan_still_out_is_not_in_past_loans(app, client):
    ada = _sign_up(client, ADA)
    _lend_and_return(app, "Claw hammer", ada, 1, 8)
    _lend(app, "Pipe wrench", ada, _at(3))
    _login(client, ADA)

    items = _past_loan_items(client.get("/my-loans").get_data(as_text=True))

    assert len(items) == 1
    assert "Claw hammer" in items[0]
    assert not any("Pipe wrench" in i for i in items)


# REQ-027: a reservation that lapsed without pickup is not a past loan.
def test_req027_lapsed_reservation_is_not_in_past_loans(app, client):
    ada = _sign_up(client, ADA)
    ladder = add_tool(app, "Step ladder", "tool.jpg", "A step ladder.", "Ladders")
    with app.app_context():
        assert reserve_tool(ladder, ada, now=_at(1)) is not None
        assert expire_reservations(now=_at(1) + timedelta(days=4)) == 1
    _login(client, ADA)

    body = client.get("/my-loans").get_data(as_text=True)

    assert _past_loan_items(body) == []
    assert "Step ladder" not in body
    assert "You have no past loans." in body


# REQ-027: a member only ever sees their own past loans.
def test_req027_member_sees_only_their_own_past_loans(app, client):
    ada = _sign_up(client, ADA)
    ben = _sign_up(client, BEN)
    _lend_and_return(app, "Claw hammer", ada, 1, 8)
    _lend_and_return(app, "Pipe wrench", ben, 2, 9)
    _login(client, BEN)

    body = client.get("/my-loans").get_data(as_text=True)
    items = _past_loan_items(body)

    assert len(items) == 1
    assert "Pipe wrench" in items[0]
    assert "Claw hammer" not in body


# REQ-027: visitors who are not logged in see no loan list.
def test_req027_visitor_cannot_see_any_past_loans(app, client):
    ada = _sign_up(client, ADA)
    _lend_and_return(app, "Claw hammer", ada, 1, 8)
    with app.app_context():
        assert get_db().execute("SELECT COUNT(*) FROM loans").fetchone()[0] == 1

    body = client.get("/my-loans").get_data(as_text=True)

    assert _past_loan_items(body) == []
    assert "Claw hammer" not in body
    assert 'action="/login"' in body
