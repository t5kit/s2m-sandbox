"""Members pay a deposit online when they reserve a power tool (REQ-012).

The deposit is one fixed amount for every tool in the Power tools category
(DEC-004) and is paid by card through Stripe (DEC-003), on Stripe's hosted
Checkout page, so the site needs no JavaScript (REQ-024).

The flow:

1. The member presses Reserve on a power tool. `start_deposit` opens a
   Stripe Checkout session and records a pending row in `deposits`; the
   member is sent to Stripe. The tool is not touched yet, so it stays
   available.
2. Stripe sends the member back to `/deposits/paid` or `/deposits/cancelled`.
3. On `/deposits/paid`, `complete_deposit` asks Stripe whether the payment
   was authorised, reserves the tool and only then captures the payment.
   If the payment failed or was cancelled, no reservation is made.

Q-023 (assumption): the card payment is authorised first and captured only
once the reservation is made. If the tool was reserved by someone else in
the meantime, or the member reached the tool limit, the authorisation is
cancelled, so the member is never charged for a reservation that was not
made. An authorisation that is never completed (the member closes the
browser) is released by Stripe on its own. `CAPTURE_METHOD` holds the
choice.

The Stripe secret key is read from the STRIPE_SECRET_KEY environment
variable. Tests replace the gateway with the PAYMENT_GATEWAY setting.
"""

import base64
import json
import urllib.error
import urllib.parse
import urllib.request
from datetime import datetime, timezone

from flask import (
    Blueprint,
    abort,
    current_app,
    flash,
    g,
    redirect,
    render_template,
    request,
    url_for,
)

from .db import get_db
from .tools import AVAILABLE

bp = Blueprint("deposits", __name__)

# Tools in this category need a deposit (REQ-012).
DEPOSIT_CATEGORY = "Power tools"
# The deposit: 30 EUR for every power tool (DEC-004), in cents.
DEPOSIT_AMOUNT_CENTS = 3000
DEPOSIT_CURRENCY = "eur"
# Q-023 (assumption): authorise, then capture once the reservation is made.
CAPTURE_METHOD = "manual"

# Deposit statuses.
PENDING = "pending"  # checkout opened, not finished
PAID = "paid"  # payment captured, reservation made
CANCELLED = "cancelled"  # member cancelled, or the authorisation was released
FAILED = "failed"  # the payment did not go through

PAID_MESSAGE = "You paid the {amount} deposit and reserved {name}."
CANCELLED_MESSAGE = "The deposit payment was cancelled, so {name} was not reserved."
FAILED_MESSAGE = "The deposit payment did not go through, so {name} was not reserved."
NOT_AVAILABLE_MESSAGE = (
    "{name} was reserved by someone else while you were paying. It was not"
    " reserved for you and your card was not charged."
)
LIMIT_MESSAGE = (
    "You already have {limit} tools reserved or borrowed, so {name} was not"
    " reserved and your card was not charged."
)
UNAVAILABLE_SERVICE_MESSAGE = (
    "Online payment is not available right now, so {name} cannot be reserved."
    " Please try again later."
)


class PaymentError(Exception):
    """The payment service could not be reached or refused the request."""


def deposit_label():
    return f"{DEPOSIT_AMOUNT_CENTS / 100:.2f} {DEPOSIT_CURRENCY.upper()}"


def needs_deposit(tool):
    """True if reserving this tool needs a deposit (REQ-012)."""
    return tool["category"] == DEPOSIT_CATEGORY


class StripeGateway:
    """Stripe Checkout through Stripe's HTTP API (DEC-003)."""

    API = "https://api.stripe.com/v1/"

    def __init__(self, secret_key):
        if not secret_key:
            raise PaymentError("STRIPE_SECRET_KEY is not set")
        self._auth = "Basic " + base64.b64encode(f"{secret_key}:".encode()).decode()

    def _call(self, method, path, params=None):
        data = urllib.parse.urlencode(params or {}).encode() if method == "POST" else None
        url = self.API + path
        if method == "GET" and params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", self._auth)
        try:
            with urllib.request.urlopen(req, timeout=20) as response:
                return json.load(response)
        except (urllib.error.URLError, OSError, ValueError) as exc:
            raise PaymentError(str(exc)) from exc

    def create_checkout(self, amount_cents, currency, description, success_url, cancel_url, reference):
        """Open a Checkout session; return (session id, URL to send the member to)."""
        session = self._call(
            "POST",
            "checkout/sessions",
            {
                "mode": "payment",
                "payment_method_types[0]": "card",
                "line_items[0][quantity]": 1,
                "line_items[0][price_data][currency]": currency,
                "line_items[0][price_data][unit_amount]": amount_cents,
                "line_items[0][price_data][product_data][name]": description,
                "payment_intent_data[capture_method]": CAPTURE_METHOD,
                "client_reference_id": reference,
                "success_url": success_url,
                "cancel_url": cancel_url,
            },
        )
        return session["id"], session["url"]

    def get_payment(self, session_id):
        """Return the session's payment as a dict with `payment_id`,
        `status` (Stripe's PaymentIntent status, or None), `amount` and
        `currency`."""
        session = self._call(
            "GET",
            f"checkout/sessions/{urllib.parse.quote(session_id, safe='')}",
            {"expand[]": "payment_intent"},
        )
        intent = session.get("payment_intent") or {}
        return {
            "payment_id": intent.get("id"),
            "status": intent.get("status"),
            "amount": session.get("amount_total"),
            "currency": session.get("currency"),
        }

    def capture(self, payment_id):
        self._call("POST", f"payment_intents/{urllib.parse.quote(payment_id, safe='')}/capture")

    def release(self, payment_id):
        """Cancel an authorised payment so the member is not charged."""
        self._call("POST", f"payment_intents/{urllib.parse.quote(payment_id, safe='')}/cancel")


def get_gateway():
    gateway = current_app.config.get("PAYMENT_GATEWAY")
    if gateway is not None:
        return gateway
    return StripeGateway(current_app.config.get("STRIPE_SECRET_KEY"))


def _iso(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def start_deposit(tool, member_id, now=None):
    """Open a checkout for the tool's deposit and record it as pending.

    Returns the URL to send the member to. Raises PaymentError if the
    payment service cannot be used.
    """
    now = now or datetime.now(timezone.utc)
    gateway = get_gateway()
    success_url = url_for("deposits.paid", _external=True) + "?session_id={CHECKOUT_SESSION_ID}"
    cancel_url = url_for("deposits.cancelled", _external=True) + "?session_id={CHECKOUT_SESSION_ID}"
    session_id, checkout_url = gateway.create_checkout(
        DEPOSIT_AMOUNT_CENTS,
        DEPOSIT_CURRENCY,
        f"Deposit for {tool['name']}",
        success_url,
        cancel_url,
        f"tool-{tool['id']}-member-{member_id}",
    )
    conn = get_db()
    conn.execute(
        "INSERT INTO deposits (checkout_session_id, tool_id, member_id, amount_cents,"
        " currency, status, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
        (session_id, tool["id"], member_id, DEPOSIT_AMOUNT_CENTS, DEPOSIT_CURRENCY, PENDING, _iso(now)),
    )
    conn.commit()
    return checkout_url


def _claim(deposit_id):
    """Move a pending deposit to 'processing' so only one request handles it."""
    conn = get_db()
    claimed = conn.execute(
        "UPDATE deposits SET status = 'processing' WHERE id = ? AND status = ?",
        (deposit_id, PENDING),
    ).rowcount
    conn.commit()
    return bool(claimed)


def _finish(deposit_id, status, payment_id=None, reservation_id=None, now=None):
    conn = get_db()
    conn.execute(
        "UPDATE deposits SET status = ?, payment_id = COALESCE(?, payment_id),"
        " reservation_id = ?, paid_at = ? WHERE id = ?",
        (
            status,
            payment_id,
            reservation_id,
            _iso(now) if status == PAID else None,
            deposit_id,
        ),
    )
    conn.commit()


def complete_deposit(deposit, now=None):
    """Check the deposit's payment with Stripe and, if it was authorised,
    reserve the tool and capture the payment (REQ-012).

    Returns one of the *_MESSAGE templates describing the outcome.
    """
    # reservations imports this module, so it is imported here.
    from .reservations import at_tool_limit, reserve_tool

    now = now or datetime.now(timezone.utc)
    if not _claim(deposit["id"]):
        return None
    try:
        gateway = get_gateway()
        payment = gateway.get_payment(deposit["checkout_session_id"])
    except PaymentError:
        # Could not check: leave it pending so the member can retry the link.
        get_db().execute(
            "UPDATE deposits SET status = ? WHERE id = ?", (PENDING, deposit["id"])
        )
        get_db().commit()
        return UNAVAILABLE_SERVICE_MESSAGE
    payment_id = payment["payment_id"]
    authorised = (
        payment["status"] == "requires_capture"
        and payment["amount"] == deposit["amount_cents"]
        and (payment["currency"] or "").lower() == deposit["currency"]
    )
    if not authorised:
        _finish(deposit["id"], FAILED, payment_id)
        return FAILED_MESSAGE

    if at_tool_limit(deposit["member_id"], now):
        message = LIMIT_MESSAGE
        reservation_id = None
    else:
        reservation_id = reserve_tool(deposit["tool_id"], deposit["member_id"], now)
        message = NOT_AVAILABLE_MESSAGE
    if reservation_id is None:
        try:
            gateway.release(payment_id)
        except PaymentError:
            pass  # Stripe releases uncaptured authorisations on its own.
        _finish(deposit["id"], CANCELLED, payment_id)
        return message

    try:
        gateway.capture(payment_id)
    except PaymentError:
        # No money taken: undo the reservation so the tool stays available.
        conn = get_db()
        conn.execute("DELETE FROM reservations WHERE id = ?", (reservation_id,))
        conn.execute(
            "UPDATE tools SET status = ? WHERE id = ?", (AVAILABLE, deposit["tool_id"])
        )
        conn.commit()
        _finish(deposit["id"], FAILED, payment_id)
        return FAILED_MESSAGE
    _finish(deposit["id"], PAID, payment_id, reservation_id, now)
    return PAID_MESSAGE


def _members_deposit():
    session_id = request.args.get("session_id", "")
    deposit = get_db().execute(
        "SELECT d.*, t.name AS tool_name FROM deposits d JOIN tools t ON t.id = d.tool_id"
        " WHERE d.checkout_session_id = ? AND d.member_id = ?",
        (session_id, g.member["id"]),
    ).fetchone()
    if deposit is None:
        abort(404)
    return deposit


def _login_form():
    """Members who come back from Stripe logged out log in first and then
    return here. Shown with status 200 like other members-only pages (see
    the U-001 test that requests every page)."""
    return render_template(
        "login.html", error=None, email="", next_url=request.full_path
    )


@bp.get("/deposits/paid")
def paid():
    if g.member is None:
        return _login_form()
    deposit = _members_deposit()
    from .reservations import MAX_TOOLS_PER_MEMBER

    message = complete_deposit(deposit)
    if message is not None:
        flash(
            message.format(
                name=deposit["tool_name"], amount=deposit_label(), limit=MAX_TOOLS_PER_MEMBER
            )
        )
    return redirect(url_for("tools.catalog"))


@bp.get("/deposits/cancelled")
def cancelled():
    if g.member is None:
        return _login_form()
    deposit = _members_deposit()
    conn = get_db()
    changed = conn.execute(
        "UPDATE deposits SET status = ? WHERE id = ? AND status = ?",
        (CANCELLED, deposit["id"], PENDING),
    ).rowcount
    conn.commit()
    if changed:
        flash(CANCELLED_MESSAGE.format(name=deposit["tool_name"]))
    return redirect(url_for("tools.catalog"))
