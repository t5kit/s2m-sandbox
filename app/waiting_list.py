"""Members join the waiting list of a tool that is not available (REQ-017).

Each tool has an ordered waiting list. Being on a list does not count toward
the 3-tool limit (ASM-007, Q-014). Handing the tool to the first member in
line when it comes back is in app/handover.py (REQ-026).
"""

from datetime import datetime, timezone

from flask import Blueprint, abort, flash, g, redirect, url_for

from .db import get_db
from .tools import AVAILABLE

bp = Blueprint("waiting_list", __name__)

# Results of join_waiting_list().
JOINED = "joined"
ALREADY_ON_LIST = "already_on_list"
TOOL_AVAILABLE = "tool_available"

JOINED_MESSAGE = "You joined the waiting list for {name}."
ALREADY_ON_LIST_MESSAGE = "You are already on the waiting list for {name}."
TOOL_AVAILABLE_MESSAGE = "{name} is available, so you can reserve it instead of joining its waiting list."


def join_waiting_list(tool_id, member_id, now=None):
    """Add the member to the end of the tool's waiting list.

    Returns JOINED, ALREADY_ON_LIST, or TOOL_AVAILABLE (a member cannot join
    the list of an available tool). The status check and the insert happen
    in one statement, so the tool cannot become available in between.
    """
    now = now or datetime.now(timezone.utc)
    conn = get_db()
    added = conn.execute(
        "INSERT OR IGNORE INTO waiting_list (tool_id, member_id, joined_at)"
        " SELECT id, ?, ? FROM tools WHERE id = ? AND status != ?",
        (
            member_id,
            now.astimezone(timezone.utc).isoformat(timespec="seconds"),
            tool_id,
            AVAILABLE,
        ),
    ).rowcount
    conn.commit()
    if added:
        return JOINED
    if is_waiting(tool_id, member_id):
        return ALREADY_ON_LIST
    return TOOL_AVAILABLE


def waiting_members(tool_id):
    """Return the ids of the members on the tool's waiting list, first in line first."""
    rows = get_db().execute(
        "SELECT member_id FROM waiting_list WHERE tool_id = ? ORDER BY id",
        (tool_id,),
    ).fetchall()
    return [row["member_id"] for row in rows]


def is_waiting(tool_id, member_id):
    """Return whether the member is on the tool's waiting list."""
    return (
        get_db().execute(
            "SELECT 1 FROM waiting_list WHERE tool_id = ? AND member_id = ?",
            (tool_id, member_id),
        ).fetchone()
        is not None
    )


def waiting_tool_ids(member_id):
    """Return the ids of the tools whose waiting list the member is on."""
    rows = get_db().execute(
        "SELECT tool_id FROM waiting_list WHERE member_id = ?", (member_id,)
    ).fetchall()
    return {row["tool_id"] for row in rows}


@bp.post("/tools/<int:tool_id>/wait")
def join(tool_id):
    if g.member is None:
        # Only logged-in members can join a waiting list (REQ-017).
        return redirect(url_for("auth.login", next=url_for("tools.catalog")))
    tool = get_db().execute("SELECT id, name FROM tools WHERE id = ?", (tool_id,)).fetchone()
    if tool is None:
        abort(404)
    result = join_waiting_list(tool_id, g.member["id"])
    message = {
        JOINED: JOINED_MESSAGE,
        ALREADY_ON_LIST: ALREADY_ON_LIST_MESSAGE,
        TOOL_AVAILABLE: TOOL_AVAILABLE_MESSAGE,
    }[result]
    flash(message.format(name=tool["name"]))
    return redirect(url_for("tools.catalog"))
