"""Tests for U-017 and U-028: a due-date reminder email is produced 2 days
before each loan is due (REQ-015, Q-012).

Loans are started with `pick_up_tool` at fixed times, so the due dates are
known (14 days after the pickup day, Q-006). "Produced" means recorded in
the `emails` outbox; delivery is U-018.
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.db import get_db
from app.loans import EXTENDED, extend_loan, return_tool
from app.reminders import send_reminders
from test_my_loans import ADA, BEN, _lend, _sign_up

PICKUP = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)  # due 2026-12-15


def _day(year, month, day):
    """A moment during the given day (UTC, like the pickup times)."""
    return datetime(year, month, day, 9, 0, tzinfo=timezone.utc)


def _run(app, now):
    with app.app_context():
        return send_reminders(now=now)


def _emails(app):
    with app.app_context():
        return get_db().execute(
            "SELECT member_id, to_address, subject, body FROM emails ORDER BY id"
        ).fetchall()


def _loan_id(app, tool_id):
    with app.app_context():
        return get_db().execute(
            "SELECT id FROM loans WHERE tool_id = ? ORDER BY id DESC", (tool_id,)
        ).fetchone()[0]


# REQ-015, Q-012: For a loan due on day D, one reminder email is produced
# for the borrowing member on day D-2.
def test_req015_one_reminder_is_produced_for_the_borrower_on_day_d_minus_2(app, client):
    ada = _sign_up(client, ADA)
    _lend(app, "Claw hammer", ada, PICKUP)

    assert _run(app, _day(2026, 12, 13)) == 1

    emails = _emails(app)
    assert len(emails) == 1
    assert emails[0]["member_id"] == ada
    assert emails[0]["to_address"] == ADA["email"]


# REQ-015, Q-012: no other reminder for that due date, in particular none on
# day D-3 (the old reminder day) or earlier.
@pytest.mark.parametrize("day", [1, 5, 10, 11, 12])
def test_req015_no_reminder_before_day_d_minus_2(app, client, day):
    ada = _sign_up(client, ADA)
    _lend(app, "Claw hammer", ada, PICKUP)

    assert _run(app, _day(2026, 12, day)) == 0

    assert _emails(app) == []


# REQ-015, Q-012: running the job every day from pickup to past the due date
# produces exactly one reminder, on day D-2.
def test_req015_daily_runs_produce_exactly_one_reminder_on_day_d_minus_2(app, client):
    ada = _sign_up(client, ADA)
    _lend(app, "Claw hammer", ada, PICKUP)

    produced = {day: _run(app, _day(2026, 12, day)) for day in range(1, 21)}

    assert {day: n for day, n in produced.items() if n} == {13: 1}
    assert len(_emails(app)) == 1


def test_req015_reminder_is_produced_only_once_per_loan(app, client):
    ada = _sign_up(client, ADA)
    _lend(app, "Claw hammer", ada, PICKUP)

    _run(app, _day(2026, 12, 13))
    assert _run(app, _day(2026, 12, 13)) == 0
    assert _run(app, _day(2026, 12, 14)) == 0

    assert len(_emails(app)) == 1


def test_req015_each_borrower_gets_a_reminder_for_their_own_loan(app, client):
    ada = _sign_up(client, ADA)
    ben = _sign_up(client, BEN)
    _lend(app, "Claw hammer", ada, PICKUP)
    _lend(app, "Hand saw", ben, PICKUP)
    _lend(app, "Wood chisel", ben, PICKUP + timedelta(days=2))  # due 2026-12-17

    assert _run(app, _day(2026, 12, 13)) == 2

    emails = _emails(app)
    assert {(e["to_address"], "Claw hammer" in e["body"]) for e in emails} == {
        (ADA["email"], True),
        (BEN["email"], False),
    }
    assert "Hand saw" in [e for e in emails if e["member_id"] == ben][0]["body"]


def test_req015_no_reminder_for_overdue_loans(app, client):
    ada = _sign_up(client, ADA)
    _lend(app, "Claw hammer", ada, PICKUP)

    assert _run(app, _day(2026, 12, 15)) == 0
    assert _run(app, _day(2026, 12, 20)) == 0

    assert _emails(app) == []


# REQ-015: The reminder names the tool and its due date.
def test_req015_reminder_names_the_tool_and_its_due_date(app, client):
    ada = _sign_up(client, ADA)
    _lend(app, "Claw hammer", ada, PICKUP)

    _run(app, _day(2026, 12, 13))

    email = _emails(app)[0]
    assert "Claw hammer" in email["subject"]
    assert "2026-12-15" in email["subject"]
    assert "Claw hammer" in email["body"]
    assert "2026-12-15" in email["body"]


# REQ-015, Q-012: If the loan is extended before day D-2, the reminder
# follows the new due date.
@pytest.mark.parametrize("extended_on", [5, 12])
def test_req015_extended_loan_reminder_follows_the_new_due_date(app, client, extended_on):
    ada = _sign_up(client, ADA)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    with app.app_context():
        assert (
            extend_loan(_loan_id(app, hammer), ada, now=_day(2026, 12, extended_on))
            == EXTENDED
        )

    # Old reminder day (due 2026-12-15, so day D-2 is 2026-12-13): nothing.
    assert _run(app, _day(2026, 12, 13)) == 0
    assert _emails(app) == []
    # New due date 2026-12-29, so the reminder comes on 2026-12-27, not on
    # 2026-12-26 (day D-3).
    assert _run(app, _day(2026, 12, 26)) == 0
    assert _run(app, _day(2026, 12, 27)) == 1
    assert _run(app, _day(2026, 12, 28)) == 0

    emails = _emails(app)
    assert len(emails) == 1
    assert "2026-12-29" in emails[0]["body"]
    assert "2026-12-15" not in emails[0]["body"]


# REQ-015: No reminder is produced for a loan that has already been returned.
def test_req015_no_reminder_for_a_returned_loan(app, client):
    ada = _sign_up(client, ADA)
    hammer = _lend(app, "Claw hammer", ada, PICKUP)
    with app.app_context():
        assert return_tool(hammer, now=_day(2026, 12, 10)) is True

    assert _run(app, _day(2026, 12, 13)) == 0

    assert _emails(app) == []


# REQ-015, Q-018: the job runs as a repeatable `flask send-reminders` command.
def test_req015_flask_send_reminders_command_produces_due_reminders(app, client):
    ada = _sign_up(client, ADA)
    # Picked up 12 days ago (server local time), so due in 2 days.
    _lend(app, "Claw hammer", ada, datetime.now().astimezone() - timedelta(days=12))
    runner = app.test_cli_runner()

    first = runner.invoke(args=["send-reminders"])
    second = runner.invoke(args=["send-reminders"])

    assert first.exit_code == 0
    assert "Produced 1 reminder(s)." in first.output
    assert "Produced 0 reminder(s)." in second.output
    assert len(_emails(app)) == 1
