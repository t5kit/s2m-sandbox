"""Loans: front desk volunteers mark reserved tools as picked up and borrowed
tools as returned (REQ-018).

Picking up a reserved tool within RESERVATION_HOLD of the reservation turns
it into a loan for the member who reserved it (REQ-008). The loan is due
LOAN_LENGTH after the pickup day (REQ-010, ASM-004). Returning the tool ends
the loan and makes the tool available, or reserves it for the first eligible
member on its waiting list (REQ-026). A tool returned damaged gets a damage
note and the status "in repair" instead (REQ-019).

Members see their current loans and due dates on the "My loans" page
(REQ-010), and can extend a loan once by EXTENSION_LENGTH while nobody else
is on the tool's waiting list (REQ-011, ASM-005). Below them, the page lists
the member's loans returned in the last PAST_LOANS_MONTHS months, newest
first (REQ-027).
"""

from calendar import monthrange
from datetime import date, datetime, timedelta, timezone

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .account_closing import delete_if_closing
from .db import get_db
from .deposits import check_amount_to_keep, deposit_outstanding, paid_deposit, refund_deposit
from .handover import hand_over_tool
from .reservations import RESERVATION_HOLD
from .tools import AVAILABLE, BORROWED, IN_REPAIR, RESERVED

bp = Blueprint("loans", __name__)

# How long a loan lasts, counted from the pickup day (ASM-004, Q-006).
LOAN_LENGTH = timedelta(days=14)

# How much later the due date moves when a loan is extended (REQ-011).
EXTENSION_LENGTH = timedelta(days=14)

# How far back the past loans list goes, counted back from today and compared
# with the return date (REQ-027, ASM-012, Q-033). Older loans are only hidden.
PAST_LOANS_MONTHS = 12

# Results of extend_loan().
EXTENDED = "extended"
ALREADY_EXTENDED = "already_extended"
SOMEONE_WAITING = "someone_waiting"
NOT_FOUND = "not_found"

EXTENDED_MESSAGE = "You extended your loan of {name}. It is now due back on {due_date}."
ALREADY_EXTENDED_MESSAGE = (
    "Your loan of {name} cannot be extended again: a loan can be extended only once."
)
SOMEONE_WAITING_MESSAGE = (
    "Your loan of {name} cannot be extended because another member is on the"
    " waiting list for it."
)

# SQL condition: someone other than the borrower of loan `l` is on the
# waiting list for its tool (ASM-005, Q-007).
_OTHERS_WAITING = (
    "EXISTS (SELECT 1 FROM waiting_list w"
    " WHERE w.tool_id = l.tool_id AND w.member_id != l.member_id)"
)


def _utc_iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def due_date_for(picked_up_at):
    """Return the due date of a loan picked up at `picked_up_at`: the pickup
    day plus LOAN_LENGTH (Q-006). The pickup day is the calendar day of the
    given time in its own time zone; `pick_up_tool` passes the server's
    local time (assumption, Q-021)."""
    return picked_up_at.date() + LOAN_LENGTH


def pick_up_tool(tool_id, now=None):
    """Start a loan for the member who reserved the tool (REQ-018, REQ-008).

    Only a tool that is reserved, with its latest reservation made less than
    RESERVATION_HOLD ago, can be picked up, and a power-tool reservation
    from the waiting list only once its deposit is paid (REQ-014).
    Returns the new loan's id, or
    None if the tool cannot be picked up. The status check and change happen
    in one UPDATE, so a tool cannot be picked up twice.
    """
    now = now or datetime.now().astimezone()
    conn = get_db()
    reservation = conn.execute(
        "SELECT r.id, r.member_id, r.reserved_at FROM tools t"
        " JOIN reservations r"
        "   ON r.id = (SELECT MAX(id) FROM reservations WHERE tool_id = t.id)"
        " WHERE t.id = ? AND t.status = ?",
        (tool_id, RESERVED),
    ).fetchone()
    if reservation is None:
        return None
    if datetime.fromisoformat(reservation["reserved_at"]) <= now - RESERVATION_HOLD:
        # The reservation has lapsed, even if the expiry job has not run yet.
        return None
    if deposit_outstanding(reservation["id"]):
        return None
    changed = conn.execute(
        "UPDATE tools SET status = ? WHERE id = ? AND status = ?",
        (BORROWED, tool_id, RESERVED),
    ).rowcount
    if not changed:
        conn.rollback()
        return None
    cur = conn.execute(
        "INSERT INTO loans (tool_id, member_id, reservation_id, picked_up_at, due_date)"
        " VALUES (?, ?, ?, ?, ?)",
        (
            tool_id,
            reservation["member_id"],
            reservation["id"],
            _utc_iso(now),
            due_date_for(now).isoformat(),
        ),
    )
    conn.commit()
    return cur.lastrowid


def return_tool(tool_id, now=None, damage_note=None, volunteer_id=None, kept_cents=None):
    """End the tool's current loan and make the tool available (REQ-018), or
    reserve it for the first eligible member on its waiting list (REQ-026).

    If `damage_note` is given, the tool was returned damaged (REQ-019): the
    note is recorded and the tool gets the status "in repair" instead, until
    a volunteer marks it as repaired (`app.repairs.repair_tool`). A damaged
    return needs a note that is not blank; ValueError otherwise.

    If the loan's reservation has a paid deposit, it is refunded through
    Stripe (REQ-013): in full on an undamaged return; on a damaged return
    minus `kept_cents`, which must then be given and be between 0 and the
    deposit (ValueError otherwise, and nothing is changed).

    Returns True if a borrowed tool was returned, False otherwise.
    """
    damaged = damage_note is not None
    if damaged:
        damage_note = damage_note.strip()
        if not damage_note:
            raise ValueError("A tool returned damaged needs a note.")
    now = now or datetime.now().astimezone()
    conn = get_db()
    loan = current_loan(tool_id)
    deposit = paid_deposit(loan["reservation_id"]) if loan else None
    if not damaged:
        kept_cents = 0
    elif deposit is not None:
        if kept_cents is None:
            raise ValueError("A damaged return of a tool with a deposit needs the amount to keep.")
        check_amount_to_keep(kept_cents, deposit["amount_cents"])
    changed = conn.execute(
        "UPDATE tools SET status = ? WHERE id = ? AND status = ?",
        (IN_REPAIR if damaged else AVAILABLE, tool_id, BORROWED),
    ).rowcount
    if not changed:
        conn.rollback()
        return False
    conn.execute(
        "UPDATE loans SET returned_at = ? WHERE tool_id = ? AND returned_at IS NULL",
        (_utc_iso(now), tool_id),
    )
    if damaged:
        conn.execute(
            "INSERT INTO damage_notes (tool_id, loan_id, volunteer_id, note, created_at)"
            " VALUES (?, ?, ?, ?, ?)",
            (tool_id, loan["id"] if loan else None, volunteer_id, damage_note, _utc_iso(now)),
        )
        conn.commit()
    else:
        hand_over_tool(tool_id, now)  # commits the return together with the hand-over
    if deposit is not None:
        refund_deposit(loan["reservation_id"], kept_cents, now)
    if loan is not None:
        # A member who asked to close their account is deleted right after
        # their last tool is returned (REQ-003, DEC-001). This comes after
        # the refund, which needs the deposit's link to the reservation.
        delete_if_closing(loan["member_id"], now)
    return True


def current_loan(tool_id):
    """Return the tool's current loan (not yet returned), or None."""
    return get_db().execute(
        "SELECT * FROM loans WHERE tool_id = ? AND returned_at IS NULL"
        " ORDER BY id DESC LIMIT 1",
        (tool_id,),
    ).fetchone()


def reserved_tools():
    """Return the reserved tools with the id and name of the member who
    reserved each one, whether that member's address is verified
    (REQ-004), and whether the reservation still waits for its deposit
    (REQ-014), for the front desk."""
    return get_db().execute(
        "SELECT t.id, t.name, m.id AS borrower_id, m.name AS borrower_name,"
        " m.address_verified, r.deposit_due AND NOT EXISTS (SELECT 1 FROM deposits d"
        "   WHERE d.reservation_id = r.id AND d.status = 'paid') AS deposit_outstanding"
        " FROM tools t"
        " JOIN reservations r"
        "   ON r.id = (SELECT MAX(id) FROM reservations WHERE tool_id = t.id)"
        " JOIN members m ON m.id = r.member_id"
        " WHERE t.status = ? ORDER BY t.name COLLATE NOCASE, t.id",
        (RESERVED,),
    ).fetchall()


def borrowed_tools():
    """Return the borrowed tools with the borrower's name, the due date and
    the paid deposit in cents (NULL if none, REQ-013), for the front desk."""
    return get_db().execute(
        "SELECT t.id, t.name, m.name AS borrower_name, l.due_date,"
        " d.amount_cents AS deposit_cents FROM tools t"
        " JOIN loans l ON l.tool_id = t.id AND l.returned_at IS NULL"
        " JOIN members m ON m.id = l.member_id"
        " LEFT JOIN deposits d ON d.reservation_id = l.reservation_id AND d.status = 'paid'"
        " WHERE t.status = ? ORDER BY t.name COLLATE NOCASE, t.id",
        (BORROWED,),
    ).fetchall()


def _extension_refusal(conn, loan_id, member_id):
    """Return why the member's loan cannot be extended right now (NOT_FOUND,
    ALREADY_EXTENDED or SOMEONE_WAITING), or None if it can."""
    loan = conn.execute(
        "SELECT EXISTS (SELECT 1 FROM loan_extensions e WHERE e.loan_id = l.id) AS extended,"
        f" {_OTHERS_WAITING} AS others_waiting FROM loans l"
        " WHERE l.id = ? AND l.member_id = ? AND l.returned_at IS NULL",
        (loan_id, member_id),
    ).fetchone()
    if loan is None:
        return NOT_FOUND
    if loan["extended"]:
        return ALREADY_EXTENDED
    if loan["others_waiting"]:
        return SOMEONE_WAITING
    return None


def extend_loan(loan_id, member_id, now=None):
    """Extend the member's current loan: its due date moves EXTENSION_LENGTH
    later (REQ-011).

    Returns EXTENDED, ALREADY_EXTENDED (a loan is extended at most once),
    SOMEONE_WAITING (another member is on the tool's waiting list, ASM-005),
    or NOT_FOUND (the member has no current loan with this id). The checks
    and the recording of the extension happen in one INSERT, so a loan
    cannot be extended twice.
    """
    now = now or datetime.now().astimezone()
    conn = get_db()
    refusal = _extension_refusal(conn, loan_id, member_id)
    if refusal is not None:
        return refusal
    added = conn.execute(
        "INSERT OR IGNORE INTO loan_extensions (loan_id, extended_at)"
        " SELECT l.id, ? FROM loans l"
        " WHERE l.id = ? AND l.member_id = ? AND l.returned_at IS NULL"
        f" AND NOT {_OTHERS_WAITING}",
        (_utc_iso(now), loan_id, member_id),
    ).rowcount
    if not added:
        # Something changed since the check above.
        conn.rollback()
        return _extension_refusal(conn, loan_id, member_id) or NOT_FOUND
    due_date = conn.execute("SELECT due_date FROM loans WHERE id = ?", (loan_id,)).fetchone()[0]
    new_due_date = date.fromisoformat(due_date) + EXTENSION_LENGTH
    conn.execute(
        "UPDATE loans SET due_date = ? WHERE id = ?", (new_due_date.isoformat(), loan_id)
    )
    conn.commit()
    return EXTENDED


def member_loans(member_id):
    """Return the member's current loans (not yet returned) with the tool
    name, the due date, whether the loan was already extended, and whether
    another member is on the tool's waiting list, soonest due first."""
    return get_db().execute(
        "SELECT l.id, l.tool_id, t.name AS tool_name, l.due_date,"
        " EXISTS (SELECT 1 FROM loan_extensions e WHERE e.loan_id = l.id) AS extended,"
        f" {_OTHERS_WAITING} AS others_waiting FROM loans l"
        " JOIN tools t ON t.id = l.tool_id"
        " WHERE l.member_id = ? AND l.returned_at IS NULL"
        " ORDER BY l.due_date, t.name COLLATE NOCASE, l.id",
        (member_id,),
    ).fetchall()


def _local_date(utc_iso):
    """The calendar day, in the server's local time, of a stored UTC time."""
    return datetime.fromisoformat(utc_iso).astimezone().date().isoformat()


def local_today():
    """Today's date in the server's local time. Tests replace it to pin the
    12-month window of the past loans list (REQ-027)."""
    return date.today()


def _months_before(day, months):
    """The same day of the month `months` months before `day`, or the last day
    of that month when it is shorter (29 February -> 28 February)."""
    year, month_index = divmod(day.year * 12 + day.month - 1 - months, 12)
    month = month_index + 1
    return date(year, month, min(day.day, monthrange(year, month)[1]))


def past_loans(member_id, today=None):
    """Return the member's past loans: loans whose tool was returned
    (REQ-027, ASM-011, Q-032) within the PAST_LOANS_MONTHS months before
    `today` (default: local_today()), that oldest day included (ASM-012,
    Q-033), with the tool name, the pickup date and the return date, most
    recently returned first.

    Loans still out are left out; listing them too would mean dropping the
    `returned_at IS NOT NULL` condition. Lapsed reservations never create a
    loan, so they never appear. Older loans are only hidden, never deleted.
    """
    oldest = _months_before(today or local_today(), PAST_LOANS_MONTHS).isoformat()
    rows = get_db().execute(
        "SELECT l.id, l.tool_id, t.name AS tool_name, l.picked_up_at, l.returned_at"
        " FROM loans l JOIN tools t ON t.id = l.tool_id"
        " WHERE l.member_id = ? AND l.returned_at IS NOT NULL"
        " ORDER BY l.returned_at DESC, l.id DESC",
        (member_id,),
    ).fetchall()
    loans = [
        {
            "id": row["id"],
            "tool_id": row["tool_id"],
            "tool_name": row["tool_name"],
            "picked_up_on": _local_date(row["picked_up_at"]),
            "returned_on": _local_date(row["returned_at"]),
        }
        for row in rows
    ]
    # Compared on the local calendar day of the return, like the page shows it.
    return [loan for loan in loans if loan["returned_on"] >= oldest]


@bp.get("/my-loans")
def my_loans():
    """The logged-in member's loans with their due dates (REQ-010), and
    their loans returned in the last 12 months, newest first (REQ-027).

    Visitors not logged in as a member get the login form instead, with
    status 200 like every page without arguments (see the U-001 test that
    requests every page), and come back here after logging in.
    """
    if g.member is None:
        return render_template(
            "login.html", error=None, email="", next_url=request.path
        )
    return render_template(
        "my_loans.html",
        loans=member_loans(g.member["id"]),
        past_loans=past_loans(g.member["id"]),
    )


@bp.post("/my-loans/<int:loan_id>/extend")
def extend(loan_id):
    """Extend one of the logged-in member's loans (REQ-011)."""
    if g.member is None:
        return redirect(url_for("auth.login", next=url_for("loans.my_loans")))
    result = extend_loan(loan_id, g.member["id"])
    if result == NOT_FOUND:
        abort(404)
    loan = get_db().execute(
        "SELECT t.name, l.due_date FROM loans l JOIN tools t ON t.id = l.tool_id"
        " WHERE l.id = ?",
        (loan_id,),
    ).fetchone()
    message = {
        EXTENDED: EXTENDED_MESSAGE,
        ALREADY_EXTENDED: ALREADY_EXTENDED_MESSAGE,
        SOMEONE_WAITING: SOMEONE_WAITING_MESSAGE,
    }[result]
    flash(message.format(name=loan["name"], due_date=loan["due_date"]))
    return redirect(url_for("loans.my_loans"))
