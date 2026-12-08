"""Loans: front desk volunteers mark reserved tools as picked up and borrowed
tools as returned (REQ-018).

Picking up a reserved tool within RESERVATION_HOLD of the reservation turns
it into a loan for the member who reserved it (REQ-008). The loan is due
LOAN_LENGTH after the pickup day (REQ-010, ASM-004). Returning the tool ends
the loan and makes the tool available, or reserves it for the first eligible
member on its waiting list (REQ-026).

Members see their current loans and due dates on the "My loans" page
(REQ-010).
"""

from datetime import datetime, timedelta, timezone

from flask import Blueprint, g, render_template, request

from .db import get_db
from .handover import hand_over_tool
from .reservations import RESERVATION_HOLD
from .tools import AVAILABLE, BORROWED, RESERVED

bp = Blueprint("loans", __name__)

# How long a loan lasts, counted from the pickup day (ASM-004, Q-006).
LOAN_LENGTH = timedelta(days=14)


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
    RESERVATION_HOLD ago, can be picked up. Returns the new loan's id, or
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


def return_tool(tool_id, now=None):
    """End the tool's current loan and make the tool available (REQ-018), or
    reserve it for the first eligible member on its waiting list (REQ-026).

    Returns True if a borrowed tool was returned, False otherwise.
    """
    now = now or datetime.now().astimezone()
    conn = get_db()
    changed = conn.execute(
        "UPDATE tools SET status = ? WHERE id = ? AND status = ?",
        (AVAILABLE, tool_id, BORROWED),
    ).rowcount
    if not changed:
        conn.rollback()
        return False
    conn.execute(
        "UPDATE loans SET returned_at = ? WHERE tool_id = ? AND returned_at IS NULL",
        (_utc_iso(now), tool_id),
    )
    hand_over_tool(tool_id, now)  # commits the return together with the hand-over
    return True


def current_loan(tool_id):
    """Return the tool's current loan (not yet returned), or None."""
    return get_db().execute(
        "SELECT * FROM loans WHERE tool_id = ? AND returned_at IS NULL"
        " ORDER BY id DESC LIMIT 1",
        (tool_id,),
    ).fetchone()


def reserved_tools():
    """Return the reserved tools with the name of the member who reserved
    each one, for the front desk."""
    return get_db().execute(
        "SELECT t.id, t.name, m.name AS borrower_name FROM tools t"
        " JOIN reservations r"
        "   ON r.id = (SELECT MAX(id) FROM reservations WHERE tool_id = t.id)"
        " JOIN members m ON m.id = r.member_id"
        " WHERE t.status = ? ORDER BY t.name COLLATE NOCASE, t.id",
        (RESERVED,),
    ).fetchall()


def borrowed_tools():
    """Return the borrowed tools with the borrower's name and the due date,
    for the front desk."""
    return get_db().execute(
        "SELECT t.id, t.name, m.name AS borrower_name, l.due_date FROM tools t"
        " JOIN loans l ON l.tool_id = t.id AND l.returned_at IS NULL"
        " JOIN members m ON m.id = l.member_id"
        " WHERE t.status = ? ORDER BY t.name COLLATE NOCASE, t.id",
        (BORROWED,),
    ).fetchall()


def member_loans(member_id):
    """Return the member's current loans (not yet returned) with the tool
    name and the due date, soonest due first."""
    return get_db().execute(
        "SELECT l.id, l.tool_id, t.name AS tool_name, l.due_date FROM loans l"
        " JOIN tools t ON t.id = l.tool_id"
        " WHERE l.member_id = ? AND l.returned_at IS NULL"
        " ORDER BY l.due_date, t.name COLLATE NOCASE, l.id",
        (member_id,),
    ).fetchall()


@bp.get("/my-loans")
def my_loans():
    """The logged-in member's loans with their due dates (REQ-010).

    Visitors not logged in as a member get the login form instead, with
    status 200 like every page without arguments (see the U-001 test that
    requests every page), and come back here after logging in.
    """
    if g.member is None:
        return render_template(
            "login.html", error=None, email="", next_url=request.path
        )
    return render_template("my_loans.html", loans=member_loans(g.member["id"]))
