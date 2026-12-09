"""Tests for U-019: members pay a deposit online when reserving a power tool
(REQ-012).

Stripe (DEC-003) is replaced by FakeStripe through the PAYMENT_GATEWAY
setting, so no network is used. What is tested is the website's behavior:
when a reservation is made, what is charged, and what happens when the
payment fails or is cancelled.
"""

import pytest

from app import create_app
from app.db import get_db
from test_catalog import add_tool
from test_reservations import MEMBER, OTHER, _reservations, _sign_up_and_log_in, _tool_status


class FakeStripe:
    """Stands in for Stripe Checkout. `outcome` is the PaymentIntent status
    Stripe reports when the member comes back."""

    def __init__(self):
        self.sessions = {}
        self.outcome = "requires_capture"
        self.captured = []
        self.released = []
        self.fail_create = False
        self.fail_capture = False

    def create_checkout(self, amount_cents, currency, description, success_url, cancel_url, reference):
        from app.deposits import PaymentError

        if self.fail_create:
            raise PaymentError("service down")
        session_id = f"cs_test_{len(self.sessions) + 1}"
        self.sessions[session_id] = {
            "amount": amount_cents,
            "currency": currency,
            "description": description,
            "success_url": success_url,
            "cancel_url": cancel_url,
        }
        return session_id, f"https://checkout.stripe.test/{session_id}"

    def get_payment(self, session_id):
        session = self.sessions[session_id]
        return {
            "payment_id": f"pi_{session_id}",
            "status": self.outcome,
            "amount": session["amount"],
            "currency": session["currency"],
        }

    def capture(self, payment_id):
        from app.deposits import PaymentError

        if self.fail_capture:
            raise PaymentError("capture refused")
        self.captured.append(payment_id)

    def release(self, payment_id):
        self.released.append(payment_id)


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
        }
    )


@pytest.fixture
def logged_in(client):
    _sign_up_and_log_in(client, MEMBER)
    return client


def _power_tool(app, name="Cordless drill"):
    return add_tool(app, name, "drill.jpg", "18 V drill.", "Power tools")


def _start(client, tool_id):
    """Press Reserve; return the Checkout session id the member is sent to."""
    response = client.post(f"/tools/{tool_id}/reserve")
    assert response.status_code == 303
    location = response.headers["Location"]
    assert location.startswith("https://checkout.stripe.test/")
    return location.rsplit("/", 1)[1]


def _deposits(app):
    with app.app_context():
        return [dict(r) for r in get_db().execute("SELECT * FROM deposits ORDER BY id")]


# REQ-012: Reserving a tool in the Power tools category requires paying the
# deposit online by card through Stripe.
def test_req012_reserving_a_power_tool_sends_the_member_to_stripe_and_does_not_reserve_yet(
    app, logged_in, stripe
):
    tool_id = _power_tool(app)

    session_id = _start(logged_in, tool_id)

    # No reservation before the deposit is paid; the tool stays available.
    assert _tool_status(app, tool_id) == "available"
    assert _reservations(app) == []
    session = stripe.sessions[session_id]
    assert session["success_url"].startswith("http://localhost/deposits/paid?session_id=")
    assert session["cancel_url"].startswith("http://localhost/deposits/cancelled?session_id=")
    [deposit] = _deposits(app)
    assert deposit["status"] == "pending"
    assert deposit["tool_id"] == tool_id


def test_req012_paying_the_deposit_reserves_the_power_tool(app, logged_in, stripe):
    tool_id = _power_tool(app)
    session_id = _start(logged_in, tool_id)

    response = logged_in.get(f"/deposits/paid?session_id={session_id}", follow_redirects=True)

    assert "You paid the 30.00 EUR deposit and reserved Cordless drill." in response.get_data(as_text=True)
    assert _tool_status(app, tool_id) == "reserved"
    [reservation] = _reservations(app)
    assert reservation["tool_id"] == tool_id
    assert reservation["email"] == MEMBER["email"]
    assert stripe.captured == [f"pi_{session_id}"]
    [deposit] = _deposits(app)
    assert deposit["status"] == "paid"
    assert deposit["payment_id"] == f"pi_{session_id}"
    assert deposit["reservation_id"] is not None


def test_req012_returning_to_the_paid_page_twice_reserves_and_charges_once(app, logged_in, stripe):
    tool_id = _power_tool(app)
    session_id = _start(logged_in, tool_id)
    logged_in.get(f"/deposits/paid?session_id={session_id}")
    logged_in.get(f"/deposits/paid?session_id={session_id}")

    assert len(_reservations(app)) == 1
    assert stripe.captured == [f"pi_{session_id}"]


def test_req012_catalog_shows_that_a_power_tool_needs_a_deposit(app, logged_in):
    _power_tool(app)
    add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden")
    body = logged_in.get("/catalog").get_data(as_text=True)
    assert body.count("Reserve and pay 30.00 EUR deposit") == 1


def test_req012_another_members_session_cannot_be_used(app, client, stripe):
    tool_id = _power_tool(app)
    _sign_up_and_log_in(client, MEMBER)
    session_id = _start(client, tool_id)
    client.post("/logout")
    _sign_up_and_log_in(client, OTHER)

    assert client.get(f"/deposits/paid?session_id={session_id}").status_code == 404
    assert _reservations(app) == []
    assert stripe.captured == []


# REQ-012: The deposit charged is 30 EUR for every tool in the Power tools
# category.
def test_req012_deposit_is_30_eur_for_every_power_tool(app, logged_in, stripe):
    first = _power_tool(app, "Cordless drill")
    second = _power_tool(app, "Chainsaw")

    for tool_id in (first, second):
        session = stripe.sessions[_start(logged_in, tool_id)]
        assert session["amount"] == 3000
        assert session["currency"] == "eur"
    assert [d["amount_cents"] for d in _deposits(app)] == [3000, 3000]


def test_req012_a_payment_for_a_different_amount_does_not_reserve(app, logged_in, stripe):
    tool_id = _power_tool(app)
    session_id = _start(logged_in, tool_id)
    stripe.sessions[session_id]["amount"] = 100

    logged_in.get(f"/deposits/paid?session_id={session_id}")

    assert _tool_status(app, tool_id) == "available"
    assert _reservations(app) == []
    assert stripe.captured == []


# REQ-012: If the deposit payment fails or is cancelled, no reservation is
# made and the tool stays available.
def test_req012_cancelled_payment_makes_no_reservation(app, logged_in, stripe):
    tool_id = _power_tool(app)
    session_id = _start(logged_in, tool_id)

    response = logged_in.get(f"/deposits/cancelled?session_id={session_id}", follow_redirects=True)

    assert "The deposit payment was cancelled, so Cordless drill was not reserved." in response.get_data(as_text=True)
    assert _tool_status(app, tool_id) == "available"
    assert _reservations(app) == []
    assert _deposits(app)[0]["status"] == "cancelled"
    # A cancelled checkout cannot be turned into a reservation afterwards.
    logged_in.get(f"/deposits/paid?session_id={session_id}")
    assert _reservations(app) == []
    assert stripe.captured == []


@pytest.mark.parametrize("outcome", ["requires_payment_method", "canceled", None])
def test_req012_failed_payment_makes_no_reservation(app, logged_in, stripe, outcome):
    tool_id = _power_tool(app)
    session_id = _start(logged_in, tool_id)
    stripe.outcome = outcome

    response = logged_in.get(f"/deposits/paid?session_id={session_id}", follow_redirects=True)

    assert "The deposit payment did not go through, so Cordless drill was not reserved." in response.get_data(as_text=True)
    assert _tool_status(app, tool_id) == "available"
    assert _reservations(app) == []
    assert stripe.captured == []
    assert _deposits(app)[0]["status"] == "failed"


def test_req012_payment_that_cannot_be_captured_makes_no_reservation(app, logged_in, stripe):
    tool_id = _power_tool(app)
    session_id = _start(logged_in, tool_id)
    stripe.fail_capture = True

    logged_in.get(f"/deposits/paid?session_id={session_id}")

    assert _tool_status(app, tool_id) == "available"
    assert _reservations(app) == []
    assert _deposits(app)[0]["status"] == "failed"


def test_req012_payment_service_unreachable_makes_no_reservation(app, logged_in, stripe):
    tool_id = _power_tool(app)
    stripe.fail_create = True

    response = logged_in.post(f"/tools/{tool_id}/reserve", follow_redirects=True)

    assert "Online payment is not available right now" in response.get_data(as_text=True)
    assert _tool_status(app, tool_id) == "available"
    assert _reservations(app) == []
    assert _deposits(app) == []


def test_req012_without_stripe_key_a_power_tool_cannot_be_reserved(db_path, client):
    app = create_app(
        {"TESTING": True, "DATABASE": db_path, "SECRET_KEY": "test-only-key", "STRIPE_SECRET_KEY": None}
    )
    client = app.test_client()
    tool_id = _power_tool(app)
    _sign_up_and_log_in(client, MEMBER)

    response = client.post(f"/tools/{tool_id}/reserve", follow_redirects=True)

    assert "Online payment is not available right now" in response.get_data(as_text=True)
    assert _tool_status(app, tool_id) == "available"
    assert _reservations(app) == []


# Q-025 (assumption): a member is never charged for a reservation that could
# not be made; the card authorisation is released instead.
def test_req012_tool_taken_while_paying_is_not_charged(app, client, stripe):
    tool_id = _power_tool(app)
    _sign_up_and_log_in(client, MEMBER)
    first = _start(client, tool_id)
    client.post("/logout")
    _sign_up_and_log_in(client, OTHER)
    second = _start(client, tool_id)
    client.get(f"/deposits/paid?session_id={second}")
    client.post("/logout")
    client.post("/login", data={"email": MEMBER["email"], "password": MEMBER["password"]})

    response = client.get(f"/deposits/paid?session_id={first}", follow_redirects=True)

    assert "was reserved by someone else while you were paying" in response.get_data(as_text=True)
    assert [r["email"] for r in _reservations(app)] == [OTHER["email"]]
    assert stripe.captured == [f"pi_{second}"]
    assert stripe.released == [f"pi_{first}"]


def test_req012_reserved_power_tool_does_not_start_a_payment(app, logged_in, stripe):
    tool_id = add_tool(app, "Sander", "sander.jpg", "Orbital sander.", "Power tools", "reserved")

    response = logged_in.post(f"/tools/{tool_id}/reserve", follow_redirects=True)

    assert "Sander is not available, so it cannot be reserved." in response.get_data(as_text=True)
    assert stripe.sessions == {}


def test_req012_member_logged_out_on_return_logs_in_first(app, client, stripe):
    tool_id = _power_tool(app)
    _sign_up_and_log_in(client, MEMBER)
    session_id = _start(client, tool_id)
    client.post("/logout")

    response = client.get(f"/deposits/paid?session_id={session_id}")

    assert response.status_code == 200
    assert 'type="password"' in response.get_data(as_text=True)
    assert _reservations(app) == []


# REQ-012: Reserving tools in other categories requires no deposit.
@pytest.mark.parametrize("category", ["Garden", "Hand tools", "Ladders", "Cleaning", "Other"])
def test_req012_other_categories_are_reserved_without_a_deposit(app, logged_in, stripe, category):
    tool_id = add_tool(app, "Thing", "thing.jpg", "A tool.", category)

    response = logged_in.post(f"/tools/{tool_id}/reserve")

    assert response.status_code == 302
    assert response.headers["Location"].endswith("/catalog")
    assert _tool_status(app, tool_id) == "reserved"
    assert len(_reservations(app)) == 1
    assert stripe.sessions == {}
    assert _deposits(app) == []
    body = logged_in.get("/catalog").get_data(as_text=True)
    assert "deposit" not in body
