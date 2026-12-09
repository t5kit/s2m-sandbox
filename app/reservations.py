"""Members reserve available tools from the catalog (REQ-008).

Reserving changes the tool's status from available to reserved and records
when the reservation was made. Reservations that are not picked up within
RESERVATION_HOLD end, and the tool becomes available again (U-008).
A member can have at most MAX_TOOLS_PER_MEMBER tools reserved or borrowed
at the same time (REQ-009). Power tools are reserved only once the member
has paid the deposit online (REQ-012, app/deposits.py).
"""

from datetime import datetime, timedelta, timezone

import click
from flask import Blueprint, abort, flash, g, redirect, url_for
from flask.cli import with_appcontext

from .db import get_db
from .deposits import (
    UNAVAILABLE_SERVICE_MESSAGE,
    PaymentError,
    needs_deposit,
    refund_deposit,
    start_deposit,
)
from .tools import AVAILABLE, RESERVED

bp = Blueprint("reservations", __name__)

RESERVED_MESSAGE = "You reserved {name}."
NOT_AVAILABLE_MESSAGE = "{name} is not available, so it cannot be reserved."
LIMIT_MESSAGE = (
    "You cannot reserve {name}: members can have at most {limit} tools"
    " reserved or borrowed at the same time, and you already have {count}."
    " Return a tool or wait for a reservation to end, then try again."
)

# How many tools a member can have reserved or borrowed at once (REQ-009).
MAX_TOOLS_PER_MEMBER = 3

# How long a reservation is held for pickup (REQ-008).
RESERVATION_HOLD = timedelta(days=3)


def tools_held_count(member_id, now=None):
    """Return how many tools the member has reserved or borrowed right now,
    together (REQ-009).

    A reservation counts while its tool is still "reserved" for the member
    (it is the tool's latest reservation) and it was made less than
    RESERVATION_HOLD ago; a lapsed reservation has ended even if the expiry
    job has not run yet, as for pickup. A loan counts until it is returned.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - RESERVATION_HOLD
    conn = get_db()
    reservations = conn.execute(
        "SELECT r.reserved_at FROM tools t"
        " JOIN reservations r"
        "   ON r.id = (SELECT MAX(id) FROM reservations WHERE tool_id = t.id)"
        " WHERE t.status = ? AND r.member_id = ?",
        (RESERVED, member_id),
    ).fetchall()
    reserved = sum(
        1 for row in reservations if datetime.fromisoformat(row["reserved_at"]) > cutoff
    )
    borrowed = conn.execute(
        "SELECT COUNT(*) FROM loans WHERE member_id = ? AND returned_at IS NULL",
        (member_id,),
    ).fetchone()[0]
    return reserved + borrowed


def at_tool_limit(member_id, now=None):
    """True if the member already has MAX_TOOLS_PER_MEMBER tools reserved or
    borrowed, so they cannot get another one (REQ-009)."""
    return tools_held_count(member_id, now) >= MAX_TOOLS_PER_MEMBER


def reserve_tool(tool_id, member_id, now=None):
    """Reserve the tool for the member if it is available right now.

    Returns the new reservation's id, or None if the tool is not available
    (reserved, borrowed or in repair). The status check and change happen in
    one UPDATE, so two members cannot reserve the same tool.
    """
    now = now or datetime.now(timezone.utc)
    conn = get_db()
    changed = conn.execute(
        "UPDATE tools SET status = ? WHERE id = ? AND status = ?",
        (RESERVED, tool_id, AVAILABLE),
    ).rowcount
    if not changed:
        conn.rollback()
        return None
    cur = conn.execute(
        "INSERT INTO reservations (tool_id, member_id, reserved_at) VALUES (?, ?, ?)",
        (tool_id, member_id, now.astimezone(timezone.utc).isoformat(timespec="seconds")),
    )
    conn.commit()
    return cur.lastrowid


@bp.post("/tools/<int:tool_id>/reserve")
def reserve(tool_id):
    if g.member is None:
        # Visitors who are not logged in cannot reserve (REQ-008). After
        # logging in they come back to the catalog.
        return redirect(url_for("auth.login", next=url_for("tools.catalog")))
    tool = get_db().execute(
        "SELECT id, name, category, status FROM tools WHERE id = ?", (tool_id,)
    ).fetchone()
    if tool is None:
        abort(404)
    count = tools_held_count(g.member["id"])
    if count >= MAX_TOOLS_PER_MEMBER:
        flash(LIMIT_MESSAGE.format(name=tool["name"], limit=MAX_TOOLS_PER_MEMBER, count=count))
    elif needs_deposit(tool):
        # Power tools are reserved only after the deposit is paid online
        # (REQ-012); the tool stays available until then.
        if tool["status"] != AVAILABLE:
            flash(NOT_AVAILABLE_MESSAGE.format(name=tool["name"]))
        else:
            try:
                return redirect(start_deposit(tool, g.member["id"]), code=303)
            except PaymentError:
                flash(UNAVAILABLE_SERVICE_MESSAGE.format(name=tool["name"]))
    elif reserve_tool(tool_id, g.member["id"]) is None:
        flash(NOT_AVAILABLE_MESSAGE.format(name=tool["name"]))
    else:
        flash(RESERVED_MESSAGE.format(name=tool["name"]))
    return redirect(url_for("tools.catalog"))


def expire_reservations(now=None):
    """End every reservation not picked up within RESERVATION_HOLD of being
    made, and make its tool available again (REQ-008), or reserve it for the
    next eligible member on its waiting list (REQ-026). A paid deposit for
    the lapsed reservation is refunded in full (REQ-013).

    A reservation is still open while its tool is "reserved" and it is the
    tool's latest reservation; picking the tool up changes the tool's status,
    so picked-up reservations are left alone. Safe to run repeatedly (Q-018):
    a tool that is already available is not changed again.

    Returns the number of reservations that ended.
    """
    now = now or datetime.now(timezone.utc)
    cutoff = now - RESERVATION_HOLD
    conn = get_db()
    open_reservations = conn.execute(
        "SELECT t.id AS tool_id, r.id AS reservation_id, r.reserved_at FROM tools t"
        " JOIN reservations r"
        "   ON r.id = (SELECT MAX(id) FROM reservations WHERE tool_id = t.id)"
        " WHERE t.status = ?",
        (RESERVED,),
    ).fetchall()
    # handover imports this module, so it is imported here, not at the top.
    from .handover import hand_over_tool

    ended = 0
    for row in open_reservations:
        if datetime.fromisoformat(row["reserved_at"]) <= cutoff:
            changed = conn.execute(
                "UPDATE tools SET status = ? WHERE id = ? AND status = ?",
                (AVAILABLE, row["tool_id"], RESERVED),
            ).rowcount
            if changed:
                ended += 1
                # The tool goes to the next member on its waiting list, if
                # any (REQ-026); hand_over_tool commits.
                hand_over_tool(row["tool_id"], now)
                # A paid deposit is refunded in full (REQ-013, DEC-005). This
                # covers reservations made from a waiting list too.
                refund_deposit(row["reservation_id"], 0, now)
    conn.commit()
    return ended


@click.command("expire-reservations")
@with_appcontext
def expire_reservations_command():
    """End reservations not picked up within 3 days (REQ-008, Q-018)."""
    ended = expire_reservations()
    click.echo(f"Ended {ended} reservation(s).")
