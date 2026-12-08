"""Members reserve available tools from the catalog (REQ-008).

Reserving changes the tool's status from available to reserved and records
when the reservation was made.
"""

from datetime import datetime, timezone

from flask import Blueprint, abort, flash, g, redirect, url_for

from .db import get_db
from .tools import AVAILABLE, RESERVED

bp = Blueprint("reservations", __name__)

RESERVED_MESSAGE = "You reserved {name}."
NOT_AVAILABLE_MESSAGE = "{name} is not available, so it cannot be reserved."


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
