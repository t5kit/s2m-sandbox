"""Members reserve available tools from the catalog (REQ-008).

Reserving changes the tool's status from available to reserved and records
when the reservation was made. Reservations that are not picked up within
RESERVATION_HOLD end, and the tool becomes available again (U-008).
"""

from datetime import datetime, timedelta, timezone

import click
from flask import Blueprint, abort, flash, g, redirect, url_for
from flask.cli import with_appcontext

from .db import get_db
from .tools import AVAILABLE, RESERVED

bp = Blueprint("reservations", __name__)

RESERVED_MESSAGE = "You reserved {name}."
NOT_AVAILABLE_MESSAGE = "{name} is not available, so it cannot be reserved."

# How long a reservation is held for pickup (REQ-008).
RESERVATION_HOLD = timedelta(days=2)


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
    tool = get_db().execute("SELECT id, name FROM tools WHERE id = ?", (tool_id,)).fetchone()
    if tool is None:
        abort(404)
    if reserve_tool(tool_id, g.member["id"]) is None:
        flash(NOT_AVAILABLE_MESSAGE.format(name=tool["name"]))
    else:
        flash(RESERVED_MESSAGE.format(name=tool["name"]))
    return redirect(url_for("tools.catalog"))


def expire_reservations(now=None):
    """End every reservation not picked up within RESERVATION_HOLD of being
    made, and make its tool available again (REQ-008).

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
        "SELECT t.id AS tool_id, r.reserved_at FROM tools t"
        " JOIN reservations r"
        "   ON r.id = (SELECT MAX(id) FROM reservations WHERE tool_id = t.id)"
        " WHERE t.status = ?",
        (RESERVED,),
    ).fetchall()
    ended = 0
    for row in open_reservations:
        if datetime.fromisoformat(row["reserved_at"]) <= cutoff:
            ended += conn.execute(
                "UPDATE tools SET status = ? WHERE id = ? AND status = ?",
                (AVAILABLE, row["tool_id"], RESERVED),
            ).rowcount
    conn.commit()
    return ended


@click.command("expire-reservations")
@with_appcontext
def expire_reservations_command():
    """End reservations not picked up within 2 days (REQ-008, Q-018)."""
    ended = expire_reservations()
    click.echo(f"Ended {ended} reservation(s).")
