"""Tests for U-008 and U-029: reservations not picked up within 3 days end and
the tool becomes available again (REQ-008).

The job is `expire_reservations(now)`, run by `flask expire-reservations`
(assumption Q-018). Tools are inserted directly into the database (ASM-001).
"""

from datetime import datetime, timedelta, timezone

import pytest

from app.db import get_db
from app.reservations import expire_reservations, reserve_tool
from test_catalog import add_tool, parse_catalog

MADE_AT = datetime(2026, 12, 1, 9, 0, tzinfo=timezone.utc)


@pytest.fixture
def member_id(app):
    with app.app_context():
        conn = get_db()
        cur = conn.execute(
            "INSERT INTO members (name, email, phone, home_address, password_hash)"
            " VALUES ('Ada Birch', 'ada@example.org', '555-0101', '12 Willow Lane', 'x')"
        )
        conn.commit()
        return cur.lastrowid


def _reserve(app, tool_id, member_id, at):
    with app.app_context():
        assert reserve_tool(tool_id, member_id, now=at) is not None


def _expire(app, now):
    with app.app_context():
        return expire_reservations(now=now)


def _tool_status(app, tool_id):
    with app.app_context():
        return get_db().execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]


def _set_status(app, tool_id, status):
    with app.app_context():
        conn = get_db()
        conn.execute("UPDATE tools SET status = ? WHERE id = ?", (status, tool_id))
        conn.commit()


# REQ-008 (U-029): A reservation not picked up within 3 days of being made
# ends, and the tool becomes available again.
def test_req008_reservation_not_picked_up_within_3_days_ends_and_tool_is_available(
    app, client, member_id
):
    tool_id = add_tool(app, "Hedge trimmer", "hedge.jpg", "Electric trimmer.", "Garden")
    _reserve(app, tool_id, member_id, MADE_AT)

    assert _expire(app, MADE_AT + timedelta(days=3)) == 1

    assert _tool_status(app, tool_id) == "available"
    entry = parse_catalog(client.get("/catalog"))[tool_id]
    assert "available" in entry["classes"]["availability"]
    # The tool can be reserved again.
    _reserve(app, tool_id, member_id, MADE_AT + timedelta(days=4))
    assert _tool_status(app, tool_id) == "reserved"


@pytest.mark.parametrize(
    "age",
    [
        timedelta(0),
        timedelta(days=1),
        timedelta(days=2),
        timedelta(days=2, hours=12),
        timedelta(days=3) - timedelta(seconds=1),
    ],
)
def test_req008_reservation_younger_than_3_days_is_kept(app, member_id, age):
    tool_id = add_tool(app, "Rake", "rake.jpg", "Leaf rake.", "Garden")
    _reserve(app, tool_id, member_id, MADE_AT)

    assert _expire(app, MADE_AT + age) == 0

    assert _tool_status(app, tool_id) == "reserved"


def test_req008_only_lapsed_reservations_end(app, member_id):
    old = add_tool(app, "Old drill", "drill.jpg", "18 V drill.", "Power tools")
    fresh = add_tool(app, "Fresh ladder", "ladder.jpg", "5 steps.", "Ladders")
    _reserve(app, old, member_id, MADE_AT)
    _reserve(app, fresh, member_id, MADE_AT + timedelta(days=1, hours=12))

    assert _expire(app, MADE_AT + timedelta(days=3, hours=1)) == 1

    assert _tool_status(app, old) == "available"
    assert _tool_status(app, fresh) == "reserved"


@pytest.mark.parametrize("status", ["borrowed", "in_repair"])
def test_req008_picked_up_or_unavailable_tools_are_not_made_available(app, member_id, status):
    # A tool that was picked up (borrowed) is no longer held by its reservation.
    tool_id = add_tool(app, "Shovel", "shovel.jpg", "Garden shovel.", "Garden")
    _reserve(app, tool_id, member_id, MADE_AT)
    _set_status(app, tool_id, status)

    assert _expire(app, MADE_AT + timedelta(days=5)) == 0

    assert _tool_status(app, tool_id) == status


def test_req008_new_reservation_after_a_lapse_is_held_for_its_own_3_days(app, member_id):
    tool_id = add_tool(app, "Wheelbarrow", "wheelbarrow.jpg", "90 litres.", "Other")
    _reserve(app, tool_id, member_id, MADE_AT)
    _expire(app, MADE_AT + timedelta(days=3))
    second = MADE_AT + timedelta(days=4)
    _reserve(app, tool_id, member_id, second)

    assert _expire(app, second + timedelta(days=2)) == 0
    assert _tool_status(app, tool_id) == "reserved"
    assert _expire(app, second + timedelta(days=3)) == 1
    assert _tool_status(app, tool_id) == "available"


def test_req008_expiry_is_safe_to_run_repeatedly(app, member_id):
    tool_id = add_tool(app, "Saw", "saw.jpg", "Hand saw.", "Hand tools")
    _reserve(app, tool_id, member_id, MADE_AT)
    later = MADE_AT + timedelta(days=4)

    assert _expire(app, later) == 1
    assert _expire(app, later) == 0
    assert _tool_status(app, tool_id) == "available"


def test_req008_reservation_time_in_another_time_zone_is_compared_correctly(app, member_id):
    tool_id = add_tool(app, "Sander", "sander.jpg", "Orbital sander.", "Power tools")
    _reserve(app, tool_id, member_id, MADE_AT)
    plus_five = timezone(timedelta(hours=5))
    # 1 hour before the 3 days are up, expressed in UTC+5.
    almost = (MADE_AT + timedelta(days=3, hours=-1)).astimezone(plus_five)

    assert _expire(app, almost) == 0
    assert _expire(app, almost + timedelta(hours=1)) == 1


def test_req008_flask_expire_reservations_command_ends_lapsed_reservations(app, member_id):
    now = datetime.now(timezone.utc)
    lapsed = add_tool(app, "Pruner", "pruner.jpg", "Bypass pruner.", "Garden")
    kept = add_tool(app, "Hammer", "hammer.jpg", "Claw hammer.", "Hand tools")
    _reserve(app, lapsed, member_id, now - timedelta(days=3, minutes=1))
    _reserve(app, kept, member_id, now - timedelta(days=2, hours=1))

    result = app.test_cli_runner().invoke(args=["expire-reservations"])

    assert result.exit_code == 0, result.output
    assert "Ended 1 reservation(s)." in result.output
    assert _tool_status(app, lapsed) == "available"
    assert _tool_status(app, kept) == "reserved"
