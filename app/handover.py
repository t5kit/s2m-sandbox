"""A tool that becomes available goes to the first eligible member on its
waiting list (REQ-026).

`hand_over_tool` is called whenever a tool becomes available again: when it
is returned (U-011) and when a reservation lapses (U-008); U-014 calls it
when a tool is repaired. ASM-007 (Q-014, assumption): the resulting
reservation is held for RESERVATION_HOLD like any reservation and passes to
the next member if it lapses; a member already at the 3-tool limit is
skipped and stays on the list.
"""

from datetime import datetime, timezone

from .db import get_db
from .outbox import produce_email
from .reservations import RESERVATION_HOLD, at_tool_limit
from .tools import AVAILABLE, RESERVED

RESERVED_FOR_YOU_SUBJECT = "{tool} is reserved for you"
RESERVED_FOR_YOU_BODY = (
    "Hello {member},\n\n"
    "{tool} is back, and because you were first on its waiting list it is"
    " now reserved for you. Please pick it up at the front desk within"
    " {days} days, or it passes to the next member on the list.\n\n"
    "Maple Hollow Tool Library\n"
)


def hand_over_tool(tool_id, now=None):
    """Reserve an available tool for the first eligible member on its waiting
    list, remove that member from the list and produce a notification email
    for them (REQ-026). Members already at the tool limit are skipped and
    stay on the list (ASM-007). If nobody is eligible, the tool stays
    available.

    Call it after setting the tool to available; it commits the caller's
    open transaction together with its own changes. Returns the id of the
    member the tool was reserved for, or None.
    """
    now = now or datetime.now(timezone.utc)
    conn = get_db()
    tool = conn.execute(
        "SELECT name, status FROM tools WHERE id = ?", (tool_id,)
    ).fetchone()
    if tool is None or tool["status"] != AVAILABLE:
        conn.commit()
        return None
    waiting = conn.execute(
        "SELECT w.id, w.member_id, m.name FROM waiting_list w"
        " JOIN members m ON m.id = w.member_id"
        " WHERE w.tool_id = ? ORDER BY w.id",
        (tool_id,),
    ).fetchall()
    for entry in waiting:
        if at_tool_limit(entry["member_id"], now):
            continue
        conn.execute("UPDATE tools SET status = ? WHERE id = ?", (RESERVED, tool_id))
        conn.execute(
            "INSERT INTO reservations (tool_id, member_id, reserved_at) VALUES (?, ?, ?)",
            (
                tool_id,
                entry["member_id"],
                now.astimezone(timezone.utc).isoformat(timespec="seconds"),
            ),
        )
        conn.execute("DELETE FROM waiting_list WHERE id = ?", (entry["id"],))
        produce_email(
            entry["member_id"],
            RESERVED_FOR_YOU_SUBJECT.format(tool=tool["name"]),
            RESERVED_FOR_YOU_BODY.format(
                member=entry["name"], tool=tool["name"], days=RESERVATION_HOLD.days
            ),
            now,
        )
        conn.commit()
        return entry["member_id"]
    conn.commit()
    return None
