"""Tools in repair (REQ-019).

A tool returned damaged has the status "in repair" and a damage note
(`app.loans.return_tool`). It is not available and cannot be reserved until
a volunteer marks it as repaired on the front desk screens (ASM-008, Q-015).
It then becomes available, or is reserved for the first eligible member on
its waiting list (REQ-026, `app.handover.hand_over_tool`).
"""

from datetime import datetime, timezone

from .db import get_db
from .handover import hand_over_tool
from .tools import AVAILABLE, IN_REPAIR


def in_repair_tools():
    """Return the tools in repair with their open damage note, for the front
    desk: tool id and name, the note, and when it was written."""
    return get_db().execute(
        "SELECT t.id, t.name, d.note, d.created_at FROM tools t"
        " LEFT JOIN damage_notes d ON d.id = ("
        "   SELECT MAX(id) FROM damage_notes"
        "   WHERE tool_id = t.id AND repaired_at IS NULL)"
        " WHERE t.status = ? ORDER BY t.name COLLATE NOCASE, t.id",
        (IN_REPAIR,),
    ).fetchall()


def repair_tool(tool_id, now=None):
    """Mark an "in repair" tool as repaired: its damage notes are closed and
    the tool becomes available, or is reserved for the first eligible member
    on its waiting list (REQ-019, REQ-026).

    Returns True if a tool in repair was repaired, False otherwise. The
    status check and change happen in one UPDATE, so a tool is repaired once.
    """
    now = now or datetime.now(timezone.utc)
    conn = get_db()
    changed = conn.execute(
        "UPDATE tools SET status = ? WHERE id = ? AND status = ?",
        (AVAILABLE, tool_id, IN_REPAIR),
    ).rowcount
    if not changed:
        conn.rollback()
        return False
    conn.execute(
        "UPDATE damage_notes SET repaired_at = ? WHERE tool_id = ? AND repaired_at IS NULL",
        (now.astimezone(timezone.utc).isoformat(timespec="seconds"), tool_id),
    )
    hand_over_tool(tool_id, now)  # commits the repair together with the hand-over
    return True
