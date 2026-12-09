"""Due-date reminder emails (REQ-015).

For a loan due on day D, one reminder email is produced for the borrowing
member on day D - REMINDER_DAYS_BEFORE, that is day D-2 (Q-012). Days are
counted in the server's local time zone, the same way due dates are set in
`app/loans.py` (assumption, Q-021). The job runs as `flask send-reminders`
and is safe to run repeatedly (Q-018).
"""

from datetime import datetime, timedelta

import click
from flask.cli import with_appcontext

from .db import get_db
from .emails import produce_email

# How many days before the due date the reminder is produced (Q-012).
REMINDER_DAYS_BEFORE = 2

REMINDER_SUBJECT = "Reminder: {tool} is due back on {due_date}"
REMINDER_BODY = (
    "Hello {member},\n\n"
    "This is a reminder that the {tool} you borrowed from the tool library"
    " is due back on {due_date}.\n\n"
    "Thank you!\n"
)


def send_reminders(now=None):
    """Produce a reminder email for every loan not yet returned whose due
    date is REMINDER_DAYS_BEFORE days after today (REQ-015).

    A loan gets at most one reminder per due date, so running the job again
    produces nothing twice. If a run is missed, the next run before the due
    date catches up. A loan extended before its reminder day gets the
    reminder for its new due date only.

    Returns the number of reminders produced.
    """
    now = now or datetime.now().astimezone()
    today = now.date()
    latest_due_date = today + timedelta(days=REMINDER_DAYS_BEFORE)
    conn = get_db()
    loans = conn.execute(
        "SELECT l.id, l.member_id, l.due_date, t.name AS tool_name, m.name AS member_name"
        " FROM loans l"
        " JOIN tools t ON t.id = l.tool_id"
        " JOIN members m ON m.id = l.member_id"
        " WHERE l.returned_at IS NULL AND l.due_date > ? AND l.due_date <= ?"
        " AND NOT EXISTS (SELECT 1 FROM loan_reminders r"
        "   WHERE r.loan_id = l.id AND r.due_date = l.due_date)"
        " ORDER BY l.id",
        (today.isoformat(), latest_due_date.isoformat()),
    ).fetchall()
    for loan in loans:
        values = {
            "member": loan["member_name"],
            "tool": loan["tool_name"],
            "due_date": loan["due_date"],
        }
        email_id = produce_email(
            loan["member_id"],
            REMINDER_SUBJECT.format(**values),
            REMINDER_BODY.format(**values),
            now=now,
        )
        conn.execute(
            "INSERT INTO loan_reminders (loan_id, due_date, email_id) VALUES (?, ?, ?)",
            (loan["id"], loan["due_date"], email_id),
        )
    conn.commit()
    return len(loans)


@click.command("send-reminders")
@with_appcontext
def send_reminders_command():
    """Produce due-date reminder emails 2 days before loans are due (REQ-015, Q-012, Q-018)."""
    produced = send_reminders()
    click.echo(f"Produced {produced} reminder(s).")
