"""Produced emails (REQ-015, REQ-026).

Producing an email records it in the `emails` outbox table, addressed to the
member's email address. Delivering it through the email service is U-018
(REQ-016), held by Q-013.
"""

from datetime import datetime, timezone

from .db import get_db


def produce_email(member_id, subject, body, now=None):
    """Record an email to the member in the outbox and return its id.

    The caller commits, so the email is recorded together with whatever
    caused it.
    """
    now = now or datetime.now(timezone.utc)
    cur = get_db().execute(
        "INSERT INTO emails (member_id, to_address, subject, body, created_at)"
        " SELECT id, email, ?, ?, ? FROM members WHERE id = ?",
        (
            subject,
            body,
            now.astimezone(timezone.utc).isoformat(timespec="seconds"),
            member_id,
        ),
    )
    return cur.lastrowid
