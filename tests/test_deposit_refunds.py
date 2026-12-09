"""Tests for U-020: power-tool deposits are refunded through Stripe on return
or lapse, minus what a volunteer keeps for damage (REQ-013, DEC-003,
DEC-005).

Stripe is replaced by RefundingStripe through the PAYMENT_GATEWAY setting,
so no network is used. Members pay the deposit through the website's real
flow (U-019); volunteers return tools through the front desk.
"""

from datetime import datetime, timedelta, timezone

import pytest
from werkzeug.security import generate_password_hash

from app import create_app
from app.db import get_db
from app.deposits import PaymentError, refund_deposit
from app.loans import pick_up_tool, return_tool
from app.reservations import expire_reservations
from app.waiting_list import JOINED, join_waiting_list
from test_catalog import add_tool
from test_deposits import FakeStripe
from test_reservations import MEMBER, _sign_up_and_log_in, _tool_status

VOLUNTEER = {"name": "Vera Oak", "email": "vera@example.org", "password": "front desk shift"}
NOTE = "Chuck is bent."


class RefundingStripe(FakeStripe):
    """FakeStripe that also records refunds."""

    def __init__(self):
        super().__init__()
        self.refunds = []
        self.fail_refund = False

    def refund(self, payment_id, amount_cents, idempotency_key):
        if self.fail_refund:
            raise PaymentError("refund refused")
        self.refunds.append((payment_id, amount_cents))
        return f"re_{len(self.refunds)}"


@pytest.fixture
def stripe():
    return RefundingStripe()


@pytest.fixture
def app(db_path, stripe):
    return create_app(
        {
            "TESTING": True,
            "DATABASE": db_path,
            "SECRET_KEY": "test-only-key",
            "PAYMENT_GATEWAY": stripe,
        }
    )


@pytest.fixture
def volunteer(app):
    with app.app_context():
        conn = get_db()
        conn.execute(
            "INSERT INTO volunteers (name, email, password_hash) VALUES (?, ?, ?)",
            (VOLUNTEER["name"], VOLUNTEER["email"], generate_password_hash(VOLUNTEER["password"])),
        )
        conn.commit()
    return VOLUNTEER


def _paid_reservation(app, client, name="Cordless drill"):
    """A member pays the deposit and reserves a power tool. Returns
    (tool id, Stripe payment id)."""
    tool_id = add_tool(app, name, "drill.jpg", "18 V drill.", "Power tools")
    _sign_up_and_log_in(client, MEMBER)
    response = client.post(f"/tools/{tool_id}/reserve")
    session_id = response.headers["Location"].rsplit("/", 1)[1]
    client.get(f"/deposits/paid?session_id={session_id}")
    assert _tool_status(app, tool_id) == "reserved"
    client.post("/logout")
    return tool_id, f"pi_{session_id}"


def _borrowed_power_tool(app, client):
    tool_id, payment_id = _paid_reservation(app, client)
    with app.app_context():
        assert pick_up_tool(tool_id) is not None
    return tool_id, payment_id


def _volunteer_returns(client, tool_id, **data):
    client.post("/login", data={"email": VOLUNTEER["email"], "password": VOLUNTEER["password"]})
    return client.post(f"/front-desk/tools/{tool_id}/return", data=data, follow_redirects=True)


def _refunds(app):
    with app.app_context():
        return [dict(r) for r in get_db().execute("SELECT * FROM deposit_refunds ORDER BY id")]


# REQ-013: When a volunteer marks a power tool as returned undamaged, the
# member's deposit is refunded through Stripe.
def test_req013_undamaged_return_refunds_the_full_deposit_through_stripe(
    app, client, stripe, volunteer
):
    tool_id, payment_id = _borrowed_power_tool(app, client)

    response = _volunteer_returns(client, tool_id)

    page = response.get_data(as_text=True)
    assert "Cordless drill is returned and available again." in page
    assert "The deposit was refunded through Stripe: 30.00 EUR" in page
    assert stripe.refunds == [(payment_id, 3000)]
    [refund] = _refunds(app)
    assert refund["status"] == "refunded"
    assert refund["refunded_cents"] == 3000
    assert refund["kept_cents"] == 0
    assert refund["refund_id"] == "re_1"


def test_req013_deposit_is_refunded_only_once(app, client, stripe, volunteer):
    tool_id, payment_id = _borrowed_power_tool(app, client)
    _volunteer_returns(client, tool_id)
    with app.app_context():
        reservation_id = get_db().execute("SELECT MAX(id) FROM reservations").fetchone()[0]
        assert refund_deposit(reservation_id) is None
    assert stripe.refunds == [(payment_id, 3000)]


def test_req013_tools_without_a_deposit_are_returned_without_refund(
    app, client, stripe, volunteer
):
    tool_id = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden")
    _sign_up_and_log_in(client, MEMBER)
    client.post(f"/tools/{tool_id}/reserve")
    with app.app_context():
        assert pick_up_tool(tool_id) is not None
    _volunteer_returns(client, tool_id)
    assert _tool_status(app, tool_id) == "available"
    assert stripe.refunds == []
    assert _refunds(app) == []


# REQ-013: On a damaged return the volunteer must enter the amount of the
# deposit to keep, between 0 and the full deposit; any other amount is refused.
def test_req013_return_form_asks_for_the_amount_to_keep_for_power_tools(
    app, client, volunteer
):
    tool_id, _ = _borrowed_power_tool(app, client)
    client.post("/login", data={"email": VOLUNTEER["email"], "password": VOLUNTEER["password"]})
    page = client.get("/front-desk").get_data(as_text=True)
    form = page[page.index(f'action="/front-desk/tools/{tool_id}/return"'):]
    form = form[: form.index("</form>")]
    assert 'name="deposit_kept"' in form
    assert "0 to 30.00" in form


@pytest.mark.parametrize("amount", [None, "", "  ", "-1", "30.01", "31", "abc", "1.234", "1e2"])
def test_req013_damaged_return_with_missing_or_out_of_range_amount_is_refused(
    app, client, stripe, volunteer, amount
):
    tool_id, _ = _borrowed_power_tool(app, client)
    data = {"damaged": "1", "damage_note": NOTE}
    if amount is not None:
        data["deposit_kept"] = amount

    response = _volunteer_returns(client, tool_id, **data)

    assert "enter the amount of the deposit to keep, between 0 and 30.00 EUR" in response.get_data(
        as_text=True
    )
    assert _tool_status(app, tool_id) == "borrowed"
    assert stripe.refunds == []
    assert _refunds(app) == []


@pytest.mark.parametrize("kept", [None, -1, 3001])
def test_req013_return_tool_refuses_damaged_return_without_valid_amount(
    app, client, stripe, kept
):
    tool_id, _ = _borrowed_power_tool(app, client)
    with app.app_context():
        with pytest.raises(ValueError):
            return_tool(tool_id, damage_note=NOTE, kept_cents=kept)
    assert _tool_status(app, tool_id) == "borrowed"
    assert stripe.refunds == []


# REQ-013: After a damaged return, the deposit minus the amount kept is
# refunded through Stripe; keeping the full deposit means no refund.
@pytest.mark.parametrize(
    "amount, kept_cents, refunded_cents",
    [("12.50", 1250, 1750), ("0", 0, 3000), ("29,99", 2999, 1)],
)
def test_req013_damaged_return_refunds_deposit_minus_amount_kept(
    app, client, stripe, volunteer, amount, kept_cents, refunded_cents
):
    tool_id, payment_id = _borrowed_power_tool(app, client)

    response = _volunteer_returns(
        client, tool_id, damaged="1", damage_note=NOTE, deposit_kept=amount
    )

    assert "Cordless drill is returned damaged and is now in repair." in response.get_data(
        as_text=True
    )
    assert _tool_status(app, tool_id) == "in_repair"
    assert stripe.refunds == [(payment_id, refunded_cents)]
    [refund] = _refunds(app)
    assert (refund["status"], refund["kept_cents"], refund["refunded_cents"]) == (
        "refunded",
        kept_cents,
        refunded_cents,
    )


def test_req013_keeping_the_full_deposit_makes_no_refund(app, client, stripe, volunteer):
    tool_id, _ = _borrowed_power_tool(app, client)

    response = _volunteer_returns(
        client, tool_id, damaged="1", damage_note=NOTE, deposit_kept="30"
    )

    assert "The whole deposit of 30.00 EUR was kept, so nothing was refunded." in (
        response.get_data(as_text=True)
    )
    assert _tool_status(app, tool_id) == "in_repair"
    assert stripe.refunds == []
    [refund] = _refunds(app)
    assert (refund["status"], refund["kept_cents"], refund["refunded_cents"]) == ("kept", 3000, 0)


# REQ-013: When a reservation for a power tool lapses without pickup, the
# member's full deposit is refunded through Stripe.
def test_req013_lapsed_power_tool_reservation_refunds_the_full_deposit(app, client, stripe):
    tool_id, payment_id = _paid_reservation(app, client)

    with app.app_context():
        # Still held after 2 days: the hold is 3 days (REQ-008, U-029).
        assert expire_reservations(now=datetime.now(timezone.utc) + timedelta(days=2)) == 0
    assert stripe.refunds == []

    with app.app_context():
        assert expire_reservations(now=datetime.now(timezone.utc) + timedelta(days=3)) == 1
        # Running the job again does not refund again.
        expire_reservations(now=datetime.now(timezone.utc) + timedelta(days=4))

    assert _tool_status(app, tool_id) == "available"
    assert stripe.refunds == [(payment_id, 3000)]
    [refund] = _refunds(app)
    assert (refund["status"], refund["kept_cents"]) == ("refunded", 0)


def test_req013_lapse_refunds_even_when_the_tool_passes_to_the_waiting_list(
    app, client, stripe
):
    tool_id, payment_id = _paid_reservation(app, client)
    with app.app_context():
        conn = get_db()
        waiting = conn.execute(
            "INSERT INTO members (name, email, phone, home_address, password_hash)"
            " VALUES ('Ben Oak', 'ben@example.org', '555-0102', '3 Elm Road', 'x')"
        ).lastrowid
        conn.commit()
        assert join_waiting_list(tool_id, waiting) == JOINED
        assert expire_reservations(now=datetime.now(timezone.utc) + timedelta(days=3)) == 1
    assert _tool_status(app, tool_id) == "reserved"
    assert stripe.refunds == [(payment_id, 3000)]


# Q-026 (assumption): if Stripe refuses the refund, the return still happens
# and the volunteer is told to refund from Stripe's dashboard.
def test_req013_failed_refund_still_returns_the_tool_and_tells_the_volunteer(
    app, client, stripe, volunteer
):
    tool_id, _ = _borrowed_power_tool(app, client)
    stripe.fail_refund = True

    response = _volunteer_returns(client, tool_id)

    assert "Please refund it from the Stripe dashboard." in response.get_data(as_text=True)
    assert _tool_status(app, tool_id) == "available"
    [refund] = _refunds(app)
    assert refund["status"] == "failed"
