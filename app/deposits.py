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
4. When the tool comes back or the reservation lapses, `refund_deposit`
   refunds the deposit through Stripe, minus what a volunteer keeps for
   damage (REQ-013).

Q-025 (assumption): the card payment is authorised first and captured only
once the reservation is made. If the tool was reserved by someone else in
the meantime, or the member reached the tool limit, the authorisation is
cancelled, so the member is never charged for a reservation that was not
made. An authorisation that is never completed (the member closes the
browser) is released by Stripe on its own. `CAPTURE_METHOD` holds the
choice.

A power tool reserved from the waiting list (REQ-014, DEC-006) is reserved
before its deposit is paid, with `reservations.deposit_due` set. The email
to the member contains `deposit_link`; it opens a Checkout session for that
reservation, and `complete_deposit` captures the payment only while the
reservation is still held (made less than RESERVATION_HOLD ago and still
the tool's current reservation). Otherwise the authorisation is released,
so the link of an ended reservation can no longer be used to pay. The tool
cannot be picked up until the deposit is paid (`deposit_outstanding`).

Q-027 (assumption): the link in the email points to this website, which
asks the member to log in and then opens a fresh Stripe Checkout session,
because a Checkout session expires after at most 24 hours, before the
reservation hold (RESERVATION_HOLD, 3 days) is over. The website's address comes from the SITE_URL setting.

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
# Q-025 (assumption): authorise, then capture once the reservation is made.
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

# Messages for the deposit of a waiting-list reservation (REQ-014).
HOLD_PAID_MESSAGE = (
    "You paid the {amount} deposit. {name} stays reserved for you: please pick"
    " it up at the front desk."
)
HOLD_FAILED_MESSAGE = (
    "The deposit payment did not go through. {name} stays reserved for you"
    " until its {days} days are over; you can try again with the link in your email."
)
HOLD_CANCELLED_MESSAGE = (
    "The deposit payment was cancelled. {name} stays reserved for you until"
    " its {days} days are over; you can pay with the link in your email."
)
HOLD_ENDED_MESSAGE = (
    "Your reservation of {name} has ended, so its deposit can no longer be paid."
    " Your card was not charged."
)
HOLD_ALREADY_PAID_MESSAGE = (
    "You already paid the deposit for {name}. Your card was not charged again."
)
HOLD_UNAVAILABLE_SERVICE_MESSAGE = (
    "Online payment is not available right now. Please try again later with"
    " the link in your email."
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

    def _call(self, method, path, params=None, idempotency_key=None):
        data = urllib.parse.urlencode(params or {}).encode() if method == "POST" else None
        url = self.API + path
        if method == "GET" and params:
            url += "?" + urllib.parse.urlencode(params)
        req = urllib.request.Request(url, data=data, method=method)
        req.add_header("Authorization", self._auth)
        if idempotency_key:
            req.add_header("Idempotency-Key", idempotency_key)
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

    def refund(self, payment_id, amount_cents, idempotency_key):
        """Refund `amount_cents` of a captured payment to the card it was
        paid with (REQ-013); return Stripe's refund id. The idempotency key
        makes Stripe refund at most once per deposit."""
        refund = self._call(
            "POST",
            "refunds",
            {"payment_intent": payment_id, "amount": amount_cents},
            idempotency_key=idempotency_key,
        )
        return refund["id"]


def get_gateway():
    gateway = current_app.config.get("PAYMENT_GATEWAY")
    if gateway is not None:
        return gateway
    return StripeGateway(current_app.config.get("STRIPE_SECRET_KEY"))


def _iso(now):
    return now.astimezone(timezone.utc).isoformat(timespec="seconds")


def deposit_link(reservation_id):
    """The link, for the email, to pay the deposit of a waiting-list
    reservation (REQ-014, Q-027)."""
    site = current_app.config["SITE_URL"].rstrip("/")
    return f"{site}/reservations/{reservation_id}/deposit"


def deposit_paid(reservation_id):
    """True if a deposit was paid for the reservation."""
    return (
        get_db().execute(
            "SELECT 1 FROM deposits WHERE reservation_id = ? AND status = ?",
            (reservation_id, PAID),
        ).fetchone()
        is not None
    )


def deposit_outstanding(reservation_id):
    """True if the reservation is waiting for its deposit (REQ-014): it was
    made from the waiting list for a power tool and nothing was paid yet.
    Such a reservation cannot be picked up."""
    row = get_db().execute(
        "SELECT deposit_due FROM reservations WHERE id = ?", (reservation_id,)
    ).fetchone()
    return bool(row and row["deposit_due"]) and not deposit_paid(reservation_id)


def hold_is_open(reservation_id, now=None):
    """True while the reservation is held: its tool is still reserved, it is
    the tool's latest reservation, and it was made less than
    RESERVATION_HOLD ago (even if the expiry job has not run yet)."""
    # reservations imports this module, so it is imported here.
    from .reservations import RESERVATION_HOLD
    from .tools import RESERVED

    now = now or datetime.now(timezone.utc)
    row = get_db().execute(
        "SELECT r.reserved_at FROM reservations r JOIN tools t ON t.id = r.tool_id"
        " WHERE r.id = ? AND t.status = ?"
        " AND r.id = (SELECT MAX(id) FROM reservations WHERE tool_id = r.tool_id)",
        (reservation_id, RESERVED),
    ).fetchone()
    return row is not None and datetime.fromisoformat(row["reserved_at"]) > now - RESERVATION_HOLD


def start_deposit(tool, member_id, now=None, reservation_id=None):
    """Open a checkout for the tool's deposit and record it as pending.

    `reservation_id` is given for the deposit of a waiting-list reservation
    that already exists (REQ-014). Returns the URL to send the member to.
    Raises PaymentError if the payment service cannot be used.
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
        f"tool-{tool['id']}-member-{member_id}"
        + (f"-reservation-{reservation_id}" if reservation_id is not None else ""),
    )
    conn = get_db()
    conn.execute(
        "INSERT INTO deposits (checkout_session_id, tool_id, member_id, amount_cents,"
        " currency, status, reservation_id, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
        (
            session_id,
            tool["id"],
            member_id,
            DEPOSIT_AMOUNT_CENTS,
            DEPOSIT_CURRENCY,
            PENDING,
            reservation_id,
            _iso(now),
        ),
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
        " reservation_id = COALESCE(?, reservation_id), paid_at = ? WHERE id = ?",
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
    if deposit["reservation_id"] is not None:
        return _complete_hold_deposit(deposit, gateway, payment_id, authorised, now)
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


def _complete_hold_deposit(deposit, gateway, payment_id, authorised, now):
    """Finish the deposit of a waiting-list reservation (REQ-014): capture
    the payment only while the reservation is held and not paid yet;
    otherwise release the authorisation so the member is not charged."""
    reservation_id = deposit["reservation_id"]
    if not authorised:
        _finish(deposit["id"], FAILED, payment_id)
        return HOLD_FAILED_MESSAGE
    if deposit_paid(reservation_id) or not hold_is_open(reservation_id, now):
        message = HOLD_ALREADY_PAID_MESSAGE if deposit_paid(reservation_id) else HOLD_ENDED_MESSAGE
        try:
            gateway.release(payment_id)
        except PaymentError:
            pass  # Stripe releases uncaptured authorisations on its own.
        _finish(deposit["id"], CANCELLED, payment_id)
        return message
    try:
        gateway.capture(payment_id)
    except PaymentError:
        _finish(deposit["id"], FAILED, payment_id)
        return HOLD_FAILED_MESSAGE
    _finish(deposit["id"], PAID, payment_id, reservation_id, now)
    return HOLD_PAID_MESSAGE


# --- Refunds (REQ-013, DEC-005) -------------------------------------------
#
# The deposit is refunded in full when the tool is returned undamaged or the
# reservation lapses without pickup; on a damaged return the volunteer keeps
# 0 up to the full deposit and the rest is refunded. Every refund goes
# through `refund_deposit`, and is recorded in `deposit_refunds`, at most
# once per deposit.
#
# Q-026 (assumption): if Stripe cannot be reached or refuses the refund, the
# return or lapse still happens; the refund is recorded as 'failed' and the
# volunteer is told to refund it from Stripe's dashboard. The choice is
# made in refund_deposit's `except PaymentError` branch.

# Outcomes of refund_deposit().
REFUNDED = "refunded"  # money sent back through Stripe
KEPT_IN_FULL = "kept"  # the volunteer kept the whole deposit: no refund
REFUND_FAILED = "failed"  # Stripe could not make the refund (Q-026)


def paid_deposit(reservation_id):
    """Return the paid deposit of a reservation, or None if it has none."""
    if reservation_id is None:
        return None
    return get_db().execute(
        "SELECT * FROM deposits WHERE reservation_id = ? AND status = ?",
        (reservation_id, PAID),
    ).fetchone()


def deposit_refund(deposit_id):
    """Return the refund recorded for a deposit, or None. Looked up by the
    deposit, not the reservation, because deleting an account removes the
    deposit's link to the reservation (REQ-003, DEC-009)."""
    return get_db().execute(
        "SELECT * FROM deposit_refunds WHERE deposit_id = ?", (deposit_id,)
    ).fetchone()


def parse_amount_to_keep(text):
    """Read the amount of the deposit to keep, as entered by a volunteer in
    euros ("12", "12.5" or "12.50"), and return it in cents.

    Raises ValueError unless it is a number between 0 and the deposit, with
    at most two decimals (REQ-013).
    """
    text = (text or "").strip().replace(",", ".")
    whole, _, cents = text.partition(".")
    if not whole.isdigit() or (cents and not (cents.isdigit() and len(cents) <= 2)):
        raise ValueError("not an amount")
    amount = int(whole) * 100 + int(cents.ljust(2, "0") or 0)
    check_amount_to_keep(amount)
    return amount


def check_amount_to_keep(kept_cents, deposit_cents=DEPOSIT_AMOUNT_CENTS):
    """Raise ValueError unless 0 <= kept_cents <= the deposit (REQ-013)."""
    if isinstance(kept_cents, bool) or not isinstance(kept_cents, int):
        raise ValueError("The amount to keep must be a whole number of cents.")
    if not 0 <= kept_cents <= deposit_cents:
        raise ValueError("The amount to keep must be between 0 and the deposit.")


def refund_deposit(reservation_id, kept_cents=0, now=None):
    """Refund a reservation's paid deposit through Stripe, minus `kept_cents`
    that the library keeps for damage (REQ-013, DEC-005).

    Returns REFUNDED, KEPT_IN_FULL, REFUND_FAILED, or None if the reservation
    has no paid deposit or it was already handled. Raises ValueError if
    `kept_cents` is not between 0 and the deposit.
    """
    deposit = paid_deposit(reservation_id)
    if deposit is None:
        return None
    check_amount_to_keep(kept_cents, deposit["amount_cents"])
    now = now or datetime.now(timezone.utc)
    conn = get_db()
    refund_cents = deposit["amount_cents"] - kept_cents
    # Claim the deposit first, so it is never refunded twice.
    claimed = conn.execute(
        "INSERT OR IGNORE INTO deposit_refunds (deposit_id, kept_cents, refunded_cents,"
        " status, created_at) VALUES (?, ?, ?, ?, ?)",
        (deposit["id"], kept_cents, refund_cents, "processing", _iso(now)),
    ).rowcount
    conn.commit()
    if not claimed:
        return None
    if refund_cents == 0:
        status, refund_id = KEPT_IN_FULL, None
    else:
        try:
            refund_id = get_gateway().refund(
                deposit["payment_id"], refund_cents, f"deposit-{deposit['id']}-refund"
            )
            status = REFUNDED
        except PaymentError:
            status, refund_id = REFUND_FAILED, None
    conn.execute(
        "UPDATE deposit_refunds SET status = ?, refund_id = ? WHERE deposit_id = ?",
        (status, refund_id, deposit["id"]),
    )
    conn.commit()
    return status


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
    from .reservations import MAX_TOOLS_PER_MEMBER, RESERVATION_HOLD

    message = complete_deposit(deposit)
    if message is not None:
        flash(
            message.format(
                name=deposit["tool_name"],
                amount=deposit_label(),
                limit=MAX_TOOLS_PER_MEMBER,
                days=RESERVATION_HOLD.days,
            )
        )
    return redirect(url_for("tools.catalog"))


@bp.get("/reservations/<int:reservation_id>/deposit")
def pay_reservation_deposit(reservation_id):
    """The link in the waiting-list email (REQ-014): open a Stripe Checkout
    for the reservation's deposit, while the reservation is held."""
    if g.member is None:
        return _login_form()
    reservation = get_db().execute(
        "SELECT r.id, t.id AS tool_id, t.name FROM reservations r"
        " JOIN tools t ON t.id = r.tool_id"
        " WHERE r.id = ? AND r.member_id = ? AND r.deposit_due = 1",
        (reservation_id, g.member["id"]),
    ).fetchone()
    if reservation is None:
        abort(404)
    if deposit_paid(reservation_id):
        flash(HOLD_ALREADY_PAID_MESSAGE.format(name=reservation["name"]))
    elif not hold_is_open(reservation_id):
        flash(HOLD_ENDED_MESSAGE.format(name=reservation["name"]))
    else:
        tool = {"id": reservation["tool_id"], "name": reservation["name"]}
        try:
            return redirect(
                start_deposit(tool, g.member["id"], reservation_id=reservation_id), code=303
            )
        except PaymentError:
            flash(HOLD_UNAVAILABLE_SERVICE_MESSAGE)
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
        from .reservations import RESERVATION_HOLD

        message = HOLD_CANCELLED_MESSAGE if deposit["reservation_id"] else CANCELLED_MESSAGE
        flash(message.format(name=deposit["tool_name"], days=RESERVATION_HOLD.days))
    return redirect(url_for("tools.catalog"))
