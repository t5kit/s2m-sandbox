"""Members close their account; their personal data is then deleted (REQ-003).

DEC-001 (Q-001): a member's name, email address, phone number and home
address are kept until the member asks to close their account; there is no
automatic deletion. A member with no tool out is deleted at once. A member
who still has a tool out keeps their account until the last tool is
returned, and is deleted right after that (`app.loans.return_tool` calls
`delete_if_closing`).

ASM-009 (Q-022, assumption): a logged-in member asks with a "Close my
account" action on the website, which asks them to confirm. When the account
is deleted, their open reservations and waiting-list places are cancelled
with it; a cancelled reservation's tool goes to its waiting list or becomes
available (REQ-026).

Q-030 (assumption): deleting an account also deletes the rows linked to it
(past loans and reservations, and the produced emails, which hold the email
address and name); damage notes are kept without their loan. All of this is
in `delete_member`.

DEC-009 (Q-029): the member's deposit and deposit refund records are kept,
with amount, dates, Stripe payment id and refund outcome, but the deposit's
link to the member and the reservation is removed. Q-023 (assumption): a
paid deposit for a reservation that was never picked up is refunded in full
before the account is deleted, as for a lapsed reservation.
"""

from datetime import datetime, timezone

from flask import Blueprint, flash, g, redirect, render_template, request, session, url_for

from .db import get_db
from .deposits import PAID, refund_deposit
from .handover import hand_over_tool
from .tools import AVAILABLE, RESERVED

bp = Blueprint("account_closing", __name__)

# Results of request_account_closing().
DELETED = "deleted"
PENDING = "pending"

DELETED_MESSAGE = "Your account is closed and your personal details have been deleted."
PENDING_MESSAGE = (
    "Your account will be closed and your personal details deleted as soon as"
    " you have returned the {count} tool(s) you still have on loan."
)


def _utc_iso(moment):
    return moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def open_loan_count(member_id):
    """Return how many tools the member has out (loans not yet returned)."""
    return get_db().execute(
        "SELECT COUNT(*) FROM loans WHERE member_id = ? AND returned_at IS NULL",
        (member_id,),
    ).fetchone()[0]


def closing_requested(member_id):
    """True if the member asked to close their account and is waiting for
    their last tool to be returned."""
    return (
        get_db().execute(
            "SELECT 1 FROM account_closures WHERE member_id = ?", (member_id,)
        ).fetchone()
        is not None
    )


def delete_member(member_id, now=None):
    """Delete the member's account and every row that holds their personal
    data, and commit (REQ-003, Q-030).

    Open reservations and waiting-list places are cancelled (ASM-009): each
    tool the member had reserved goes to the next member on its waiting list,
    or becomes available. Only call this when the member has no tool out.
    """
    now = now or datetime.now(timezone.utc)
    conn = get_db()
    # Tools currently reserved for this member: the member holds the tool's
    # latest reservation and the tool is still "reserved".
    reserved_tool_ids = [
        row["id"]
        for row in conn.execute(
            "SELECT t.id FROM tools t"
            " JOIN reservations r"
            "   ON r.id = (SELECT MAX(id) FROM reservations WHERE tool_id = t.id)"
            " WHERE t.status = ? AND r.member_id = ?",
            (RESERVED, member_id),
        ).fetchall()
    ]
    # Q-023 (assumption): a paid deposit whose reservation never became a
    # loan (still held, or lapsed before the expiry job ran) is refunded in
    # full, as for a lapse. Deposits already refunded are skipped.
    for row in conn.execute(
        "SELECT d.reservation_id FROM deposits d"
        " JOIN reservations r ON r.id = d.reservation_id"
        " WHERE r.member_id = ? AND d.status = ?"
        " AND NOT EXISTS (SELECT 1 FROM loans l WHERE l.reservation_id = r.id)",
        (member_id, PAID),
    ).fetchall():
        refund_deposit(row["reservation_id"], 0, now)
    # DEC-009 (Q-029): deposit and refund records are kept for bookkeeping,
    # without their link to the member and the reservation.
    conn.execute(
        "UPDATE deposits SET member_id = NULL, reservation_id = NULL"
        " WHERE member_id = ?"
        " OR reservation_id IN (SELECT id FROM reservations WHERE member_id = ?)",
        (member_id, member_id),
    )
    member_loans = "SELECT id FROM loans WHERE member_id = ?"
    conn.execute(
        "DELETE FROM loan_reminders WHERE loan_id IN (" + member_loans + ")"
        " OR email_id IN (SELECT id FROM emails WHERE member_id = ?)",
        (member_id, member_id),
    )
    conn.execute(
        "DELETE FROM loan_extensions WHERE loan_id IN (" + member_loans + ")", (member_id,)
    )
    conn.execute(
        "UPDATE damage_notes SET loan_id = NULL WHERE loan_id IN (" + member_loans + ")",
        (member_id,),
    )
    conn.execute("DELETE FROM loans WHERE member_id = ?", (member_id,))
    conn.execute("DELETE FROM reservations WHERE member_id = ?", (member_id,))
    conn.execute("DELETE FROM waiting_list WHERE member_id = ?", (member_id,))
    conn.execute("DELETE FROM emails WHERE member_id = ?", (member_id,))
    conn.execute("DELETE FROM outbox WHERE member_id = ?", (member_id,))
    conn.execute("DELETE FROM account_closures WHERE member_id = ?", (member_id,))
    conn.execute("DELETE FROM members WHERE id = ?", (member_id,))
    for tool_id in reserved_tool_ids:
        conn.execute(
            "UPDATE tools SET status = ? WHERE id = ? AND status = ?",
            (AVAILABLE, tool_id, RESERVED),
        )
        hand_over_tool(tool_id, now)  # commits
    conn.commit()


def request_account_closing(member_id, now=None):
    """The member asks to close their account (REQ-003, DEC-001).

    With no tool out, the account is deleted at once and DELETED is returned.
    Otherwise the request is recorded, the account stays until the last tool
    is returned, and PENDING is returned.
    """
    now = now or datetime.now(timezone.utc)
    if open_loan_count(member_id) == 0:
        delete_member(member_id, now)
        return DELETED
    conn = get_db()
    conn.execute(
        "INSERT OR IGNORE INTO account_closures (member_id, requested_at) VALUES (?, ?)",
        (member_id, _utc_iso(now)),
    )
    conn.commit()
    return PENDING


def delete_if_closing(member_id, now=None):
    """Delete the member right away if they asked to close their account and
    have no tool out any more (DEC-001). Returns True if they were deleted."""
    if closing_requested(member_id) and open_loan_count(member_id) == 0:
        delete_member(member_id, now)
        return True
    return False


@bp.route("/account/close", methods=["GET", "POST"])
def close_account():
    """"Close my account" with a confirmation step (ASM-009).

    Visitors not logged in as a member get the login form, with status 200
    like every page without arguments (see the U-001 test that requests
    every page), and come back here after logging in.
    """
    if g.member is None:
        return render_template("login.html", error=None, email="", next_url=request.path)
    member_id = g.member["id"]
    if request.method == "POST":
        result = request_account_closing(member_id)
        if result == DELETED:
            session.clear()
            flash(DELETED_MESSAGE)
            return redirect(url_for("home"))
        flash(PENDING_MESSAGE.format(count=open_loan_count(member_id)))
        return redirect(url_for("account_closing.close_account"))
    return render_template(
        "close_account.html",
        pending=closing_requested(member_id),
        tools_out=open_loan_count(member_id),
    )
