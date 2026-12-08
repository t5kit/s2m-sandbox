"""Emails produced by the website are recorded in the outbox table (REQ-026).

Recording an email is what "produced" means until real delivery exists
(U-018, held by Q-013).
"""

from datetime import datetime, timezone

from .db import get_db


def produce_email(member_id, subject, body, now=None):
    """Record an email to the member in the outbox, without committing.

    The caller commits, so the email is recorded in the same transaction as
    the change it reports. Returns the outbox row id.
    """
    now = now or datetime.now(timezone.utc)
    conn = get_db()
    member = conn.execute("SELECT email FROM members WHERE id = ?", (member_id,)).fetchone()
    cur = conn.execute(
        "INSERT INTO outbox (member_id, to_address, subject, body, created_at)"
        " VALUES (?, ?, ?, ?, ?)",
        (
            member_id,
            member["email"],
            subject,
            body,
            now.astimezone(timezone.utc).isoformat(timespec="seconds"),
        ),
    )
    return cur.lastrowid


def member_emails(member_id):
    """Return the emails produced for the member, oldest first."""
    return get_db().execute(
        "SELECT * FROM outbox WHERE member_id = ? ORDER BY id", (member_id,)
    ).fetchall()
