"""Tests for U-021 and U-029: power-tool reservations from the waiting list
hold only if the deposit is paid by link within the 3-day hold (REQ-014,
DEC-006; ASM-010, Q-031 assumption: the deadline is the reservation hold).

Stripe (DEC-003) is replaced by FakeStripe through the PAYMENT_GATEWAY
setting, so no network is used. Q-027 (assumption): the link in the email
points to the website, which opens a Stripe Checkout for the deposit.
"""

import re
from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.db import get_db
from app.deposits import complete_deposit
from app.loans import pick_up_tool, return_tool
from app.members import verify_address
from app.outbox import member_emails
from app.reservations import expire_reservations
from app.waiting_list import JOINED, join_waiting_list
from test_catalog import add_tool
from test_deposits import FakeStripe
from test_reservations import MEMBER, OTHER

SITE_URL = "https://tools.example.org"
VOLUNTEER = {"email": "vera@example.org", "password": "front desk shift"}
LINK = re.compile(re.escape(SITE_URL) + r"(/reservations/\d+/deposit)")


@pytest.fixture
def stripe():
    return FakeStripe()


@pytest.fixture
def app(db_path, stripe):
    return create_app(
        {
            "TESTING": True,
            "DATABASE": db_path,
            "SECRET_KEY": "test-only-key",
            "PAYMENT_GATEWAY": stripe,
            "SITE_URL": SITE_URL,
        }
    )


@pytest.fixture
def now():
    return datetime.now(timezone.utc)


@pytest.fixture
def members(client):
    """Two members who can log in; `first` and `second` in line."""
    ids = {}
    for key, member in (("first", MEMBER), ("second", OTHER)):
        assert client.post("/signup", data=member).status_code == 200
        with client.application.app_context():
            ids[key] = get_db().execute(
                "SELECT id FROM members WHERE email = ?", (member["email"],)
            ).fetchone()[0]
    return ids


def _log_in(client, member):
    client.post("/logout")
    response = client.post(
        "/login", data={"email": member["email"], "password": member["password"]}
    )
    assert response.status_code == 302


def _borrowed_tool(app, name="Cordless drill", category="Power tools"):
    return add_tool(app, name, "drill.jpg", "18 V drill.", category, "borrowed")


def _join(app, tool_id, member_id):
    with app.app_context():
        assert join_waiting_list(tool_id, member_id) == JOINED


def _return(app, tool_id, at):
    with app.app_context():
        assert return_tool(tool_id, now=at)


def _expire(app, at):
    with app.app_context():
        return expire_reservations(now=at)


def _emails(app, member_id):
    with app.app_context():
        return [dict(row) for row in member_emails(member_id)]


def _link(app, member_id):
    """The deposit link (path) in the member's latest email."""
    body = _emails(app, member_id)[-1]["body"]
    match = LINK.search(body)
    assert match, body
    return match.group(1)


def _latest_reservation(app, tool_id):
    with app.app_context():
        return dict(
            get_db().execute(
                "SELECT * FROM reservations WHERE tool_id = ? ORDER BY id DESC LIMIT 1",
                (tool_id,),
            ).fetchone()
        )


def _status(app, tool_id):
    with app.app_context():
        return get_db().execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]


def _open_checkout(client, link):
    response = client.get(link)
    assert response.status_code == 303
    location = response.headers["Location"]
    assert location.startswith("https://checkout.stripe.test/")
    return location.rsplit("/", 1)[1]


def _deposit(app, session_id):
    with app.app_context():
        return get_db().execute(
            "SELECT * FROM deposits WHERE checkout_session_id = ?", (session_id,)
        ).fetchone()


def _handed_over(app, client, members, now, with_second=False):
    """A power tool returned at `now` and reserved for the first member in line."""
    tool_id = _borrowed_tool(app)
    _join(app, tool_id, members["first"])
    if with_second:
        _join(app, tool_id, members["second"])
    _return(app, tool_id, now)
    return tool_id


# REQ-014: When a power tool is reserved for a member from the waiting list,
# the notification email contains a link to pay the 30 EUR deposit online by
# card through Stripe.
def test_req014_waiting_list_email_for_power_tool_contains_deposit_link(app, client, members, now, stripe):
    tool_id = _handed_over(app, client, members, now)

    [email] = _emails(app, members["first"])
    reservation = _latest_reservation(app, tool_id)
    assert reservation["member_id"] == members["first"]
    assert f"{SITE_URL}/reservations/{reservation['id']}/deposit" in email["body"]
    assert "30.00 EUR deposit" in email["body"]
    assert "by card through Stripe" in email["body"]

    _log_in(client, MEMBER)
    session_id = _open_checkout(client, _link(app, members["first"]))
    session = stripe.sessions[session_id]
    assert session["amount"] == 3000
    assert session["currency"] == "eur"
    assert session["success_url"].startswith("http://localhost/deposits/paid?session_id=")
    assert _deposit(app, session_id)["reservation_id"] == reservation["id"]


def test_req014_waiting_list_email_for_other_tools_has_no_deposit_link(app, members, now):
    tool_id = _borrowed_tool(app, "Hedge trimmer", "Garden")
    _join(app, tool_id, members["first"])
    _return(app, tool_id, now)

    [email] = _emails(app, members["first"])
    assert "deposit" not in email["body"]
    with app.app_context():
        assert pick_up_tool(tool_id, now=now + timedelta(hours=1)) is not None


def test_req014_deposit_link_needs_the_members_own_login(app, client, members, now, stripe):
    _handed_over(app, client, members, now)
    link = _link(app, members["first"])

    client.post("/logout")
    response = client.get(link)
    assert response.status_code == 200
    assert 'type="password"' in response.get_data(as_text=True)

    _log_in(client, OTHER)
    assert client.get(link).status_code == 404
    assert stripe.sessions == {}


# REQ-014, ASM-010 (U-029): If the member pays the deposit through the link
# within 3 days of the reservation being made, the reservation is kept and the
# tool can be picked up for it within those 3 days.
def test_req014_paying_within_3_days_keeps_reservation_and_allows_pickup(app, client, members, now, stripe):
    tool_id = _handed_over(app, client, members, now)
    reservation = _latest_reservation(app, tool_id)
    _log_in(client, MEMBER)
    session_id = _open_checkout(client, _link(app, members["first"]))

    response = client.get(f"/deposits/paid?session_id={session_id}", follow_redirects=True)

    assert "You paid the 30.00 EUR deposit. Cordless drill stays reserved for you" in response.get_data(as_text=True)
    assert stripe.captured == [f"pi_{session_id}"]
    deposit = _deposit(app, session_id)
    assert deposit["status"] == "paid"
    assert deposit["reservation_id"] == reservation["id"]
    # The reservation is kept: the expiry job leaves it alone within 3 days.
    assert _expire(app, now + timedelta(days=3) - timedelta(seconds=1)) == 0
    assert _latest_reservation(app, tool_id)["id"] == reservation["id"]
    with app.app_context():
        loan_id = pick_up_tool(tool_id, now=now + timedelta(days=2, hours=12))
        assert loan_id is not None
        loan = get_db().execute("SELECT * FROM loans WHERE id = ?", (loan_id,)).fetchone()
    assert loan["member_id"] == members["first"]
    assert loan["reservation_id"] == reservation["id"]


def test_req014_payment_arriving_on_day_3_is_charged_and_kept(app, client, members, now, stripe):
    # ASM-010 (U-029): the deposit deadline is the 3-day hold, not 2 days.
    tool_id = _handed_over(app, client, members, now)
    reservation = _latest_reservation(app, tool_id)
    _log_in(client, MEMBER)
    session_id = _open_checkout(client, _link(app, members["first"]))
    paid_at = now + timedelta(days=2, hours=12)

    with app.app_context():
        complete_deposit(_deposit(app, session_id), now=paid_at)

    assert stripe.captured == [f"pi_{session_id}"]
    assert _deposit(app, session_id)["status"] == "paid"
    assert _expire(app, paid_at + timedelta(hours=1)) == 0
    with app.app_context():
        assert pick_up_tool(tool_id, now=paid_at + timedelta(hours=1)) is not None
    assert _latest_reservation(app, tool_id)["id"] == reservation["id"]


def test_req014_paying_twice_charges_once(app, client, members, now, stripe):
    _handed_over(app, client, members, now)
    _log_in(client, MEMBER)
    link = _link(app, members["first"])
    first = _open_checkout(client, link)
    second = _open_checkout(client, link)
    client.get(f"/deposits/paid?session_id={first}")

    response = client.get(f"/deposits/paid?session_id={second}", follow_redirects=True)

    assert "You already paid the deposit for Cordless drill" in response.get_data(as_text=True)
    assert stripe.captured == [f"pi_{first}"]
    assert stripe.released == [f"pi_{second}"]
    # The link no longer opens a checkout once paid.
    response = client.get(link, follow_redirects=True)
    assert "You already paid the deposit for Cordless drill" in response.get_data(as_text=True)
    assert len(stripe.sessions) == 2


# REQ-014: Until the deposit is paid, the tool cannot be marked as picked up
# for that reservation.
def test_req014_unpaid_waiting_list_power_tool_cannot_be_picked_up(app, members, now):
    tool_id = _borrowed_tool(app)
    _join(app, tool_id, members["first"])
    _return(app, tool_id, now)

    with app.app_context():
        assert pick_up_tool(tool_id, now=now + timedelta(hours=1)) is None
    assert _status(app, tool_id) == "reserved"


@pytest.mark.parametrize("outcome", ["cancelled", "failed"])
def test_req014_cancelled_or_failed_deposit_still_blocks_pickup(app, client, members, now, stripe, outcome):
    tool_id = _handed_over(app, client, members, now)
    _log_in(client, MEMBER)
    session_id = _open_checkout(client, _link(app, members["first"]))
    if outcome == "cancelled":
        response = client.get(f"/deposits/cancelled?session_id={session_id}", follow_redirects=True)
        assert "Cordless drill stays reserved for you" in response.get_data(as_text=True)
    else:
        stripe.outcome = "requires_payment_method"
        response = client.get(f"/deposits/paid?session_id={session_id}", follow_redirects=True)
        assert "The deposit payment did not go through" in response.get_data(as_text=True)
    assert "until its 3 days are over" in response.get_data(as_text=True)

    assert stripe.captured == []
    assert _status(app, tool_id) == "reserved"
    with app.app_context():
        assert pick_up_tool(tool_id, now=now + timedelta(hours=1)) is None
    # The member can still pay with the link afterwards.
    assert _open_checkout(client, _link(app, members["first"]))


def test_req014_front_desk_refuses_pickup_until_deposit_is_paid(app, client, members, now):
    tool_id = _handed_over(app, client, members, now)
    with app.app_context():
        assert verify_address(members["first"])
        conn = get_db()
        conn.execute(
            "INSERT INTO volunteers (name, email, password_hash) VALUES ('Vera Oak', ?, ?)",
            (VOLUNTEER["email"], generate_password_hash(VOLUNTEER["password"])),
        )
        conn.commit()
    _log_in(client, VOLUNTEER)

    page = client.get("/front-desk").get_data(as_text=True)
    assert "Deposit not paid yet" in page
    response = client.post(f"/front-desk/tools/{tool_id}/pick-up", follow_redirects=True)

    assert (
        "Cordless drill was not marked as picked up: Ada Birch has not paid its deposit yet."
        in response.get_data(as_text=True)
    )
    assert _status(app, tool_id) == "reserved"


# REQ-014, ASM-010 (U-029): If the deposit is not paid within 3 days of the
# reservation being made, the reservation ends and the tool is reserved for
# the next member on the waiting list, who gets the email; if the list is
# empty, the tool becomes available.
def test_req014_unpaid_reservation_passes_to_next_member_with_their_own_link(app, client, members, now):
    tool_id = _handed_over(app, client, members, now, with_second=True)
    first_reservation = _latest_reservation(app, tool_id)

    assert _expire(app, now + timedelta(days=2)) == 0
    assert _expire(app, now + timedelta(days=3) - timedelta(seconds=1)) == 0
    assert _latest_reservation(app, tool_id)["id"] == first_reservation["id"]
    assert _expire(app, now + timedelta(days=3)) == 1

    second_reservation = _latest_reservation(app, tool_id)
    assert second_reservation["member_id"] == members["second"]
    assert second_reservation["id"] != first_reservation["id"]
    assert _status(app, tool_id) == "reserved"
    [email] = _emails(app, members["second"])
    assert f"/reservations/{second_reservation['id']}/deposit" in email["body"]


def test_req014_unpaid_reservation_with_empty_list_makes_tool_available(app, client, members, now):
    tool_id = _handed_over(app, client, members, now)

    assert _expire(app, now + timedelta(days=3) - timedelta(seconds=1)) == 0
    assert _expire(app, now + timedelta(days=3)) == 1

    assert _status(app, tool_id) == "available"


# REQ-014: The payment link of a reservation that has ended can no longer be
# used to pay.
def test_req014_link_of_ended_reservation_opens_no_payment(app, client, members, now, stripe):
    tool_id = _handed_over(app, client, members, now - timedelta(days=3, minutes=1))
    link = _link(app, members["first"])
    _log_in(client, MEMBER)

    # Lapsed, even before the expiry job has run.
    response = client.get(link, follow_redirects=True)
    assert "Your reservation of Cordless drill has ended" in response.get_data(as_text=True)

    _expire(app, now)
    assert _status(app, tool_id) == "available"
    response = client.get(link, follow_redirects=True)
    assert "Your reservation of Cordless drill has ended" in response.get_data(as_text=True)
    assert stripe.sessions == {}


def test_req014_checkout_finished_after_reservation_ended_is_not_charged(app, client, members, now, stripe):
    tool_id = _handed_over(app, client, members, now, with_second=True)
    _log_in(client, MEMBER)
    session_id = _open_checkout(client, _link(app, members["first"]))
    # The reservation passes to the next member while the checkout is open.
    _expire(app, now + timedelta(days=3))

    response = client.get(f"/deposits/paid?session_id={session_id}", follow_redirects=True)

    assert "Your reservation of Cordless drill has ended" in response.get_data(as_text=True)
    assert stripe.captured == []
    assert stripe.released == [f"pi_{session_id}"]
    assert _deposit(app, session_id)["status"] == "cancelled"
    assert _latest_reservation(app, tool_id)["member_id"] == members["second"]


def test_req014_payment_arriving_after_3_days_is_not_charged(app, client, members, now, stripe):
    _handed_over(app, client, members, now)
    _log_in(client, MEMBER)
    session_id = _open_checkout(client, _link(app, members["first"]))

    with app.app_context():
        complete_deposit(_deposit(app, session_id), now=now + timedelta(days=3, minutes=1))

    assert stripe.captured == []
    assert stripe.released == [f"pi_{session_id}"]
    assert _deposit(app, session_id)["status"] == "cancelled"
