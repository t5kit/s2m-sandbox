"""Tests for U-022 together with the deposit work (U-019, U-020): what
deleting an account does to the member's deposits (REQ-003, DEC-009).

DEC-009 (Q-029): the member's deposit and refund records are kept with
their amount, dates, Stripe payment id and refund outcome, but no longer
point to the member or to a reservation. Q-023 (assumption): a paid deposit
for a reservation that was never picked up is refunded in full when the
account is deleted.

Stripe is replaced by RefundingStripe, so no network is used.
"""

import sqlite3

import pytest

from app import create_app
from app.db import get_db
from test_account_closing import _member_exists, _personal_data_stored
from test_deposit_refunds import (
    RefundingStripe,
    _borrowed_power_tool,
    _paid_reservation,
    _refunds,
    _volunteer_returns,
)
from test_deposit_refunds import volunteer  # noqa: F401  (fixture)
from test_reservations import MEMBER


@pytest.fixture
def stripe():
    return RefundingStripe()


@pytest.fixture
def app(db_path, stripe):
    return create_app(
        {
            "TESTING": True,
            "DATABASE": db_path,
            "SECRET_KEY": "test-only-key",
            "PAYMENT_GATEWAY": stripe,
        }
    )


def _member_id(app):
    with app.app_context():
        return get_db().execute(
            "SELECT id FROM members WHERE email = ?", (MEMBER["email"],)
        ).fetchone()[0]


def _close_account(client):
    client.post("/login", data={"email": MEMBER["email"], "password": MEMBER["password"]})
    return client.post("/account/close")


def _deposits(app):
    with app.app_context():
        return [dict(r) for r in get_db().execute("SELECT * FROM deposits ORDER BY id")]


# REQ-003 criteria 5 and 6 (DEC-009): a member who paid a deposit can close
# their account; the deposit and refund records stay, without the link to
# the member or the reservation.
def test_req003_member_with_refunded_deposit_can_close_and_records_are_kept(
    app, client, stripe, volunteer  # noqa: F811
):
    tool_id, payment_id = _borrowed_power_tool(app, client)
    member_id = _member_id(app)
    _volunteer_returns(client, tool_id)
    client.post("/logout")
    [before] = _deposits(app)
    [refund_before] = _refunds(app)

    _close_account(client)

    assert not _member_exists(app, member_id)
    assert not _personal_data_stored(app, MEMBER)
    [deposit] = _deposits(app)
    assert deposit["member_id"] is None
    assert deposit["reservation_id"] is None
    for kept in ("id", "amount_cents", "currency", "status", "payment_id", "created_at", "paid_at"):
        assert deposit[kept] == before[kept]
    assert deposit["payment_id"] == payment_id
    assert deposit["paid_at"] is not None
    assert _refunds(app) == [refund_before]
    assert refund_before["status"] == "refunded"


# REQ-003 criterion 4 with a deposit: the last tool is a power tool; it is
# refunded on return (REQ-013), then the member is deleted, and the
# volunteer is still told when the refund failed (Q-026).
def test_req003_last_power_tool_returned_refunds_then_deletes_member(
    app, client, stripe, volunteer  # noqa: F811
):
    tool_id, payment_id = _borrowed_power_tool(app, client)
    member_id = _member_id(app)
    _close_account(client)
    client.post("/logout")
    assert _member_exists(app, member_id), "the tool is still out"
    stripe.fail_refund = True

    response = _volunteer_returns(client, tool_id)

    assert not _member_exists(app, member_id)
    assert "Please refund it from the Stripe dashboard." in response.get_data(as_text=True)
    [deposit] = _deposits(app)
    assert (deposit["member_id"], deposit["reservation_id"]) == (None, None)
    assert deposit["payment_id"] == payment_id
    [refund] = _refunds(app)
    assert refund["deposit_id"] == deposit["id"]
    assert (refund["status"], refund["refunded_cents"], refund["kept_cents"]) == ("failed", 3000, 0)


def test_req003_damaged_last_power_tool_keeps_amount_and_deletes_member(
    app, client, stripe, volunteer  # noqa: F811
):
    tool_id, payment_id = _borrowed_power_tool(app, client)
    member_id = _member_id(app)
    _close_account(client)
    client.post("/logout")

    response = _volunteer_returns(
        client, tool_id, damaged="1", damage_note="Chuck is bent.", deposit_kept="10"
    )

    assert not _member_exists(app, member_id)
    assert "The deposit was refunded through Stripe: 20.00 EUR (kept 10.00 EUR)." in (
        response.get_data(as_text=True)
    )
    assert stripe.refunds == [(payment_id, 2000)]
    [refund] = _refunds(app)
    assert (refund["kept_cents"], refund["refunded_cents"]) == (1000, 2000)


# Q-023 (assumption): a paid reservation cancelled by closing the account
# gets the full deposit back, as for a lapse.
def test_req003_closing_with_paid_reservation_refunds_full_deposit(app, client, stripe):
    tool_id, payment_id = _paid_reservation(app, client)
    member_id = _member_id(app)

    _close_account(client)

    assert not _member_exists(app, member_id)
    assert stripe.refunds == [(payment_id, 3000)]
    [deposit] = _deposits(app)
    assert (deposit["member_id"], deposit["reservation_id"]) == (None, None)
    [refund] = _refunds(app)
    assert (refund["deposit_id"], refund["status"]) == (deposit["id"], "refunded")
    with app.app_context():
        status = get_db().execute("SELECT status FROM tools WHERE id = ?", (tool_id,)).fetchone()[0]
    assert status == "available"


def test_req003_closing_does_not_refund_a_deposit_twice(app, client, stripe, volunteer):  # noqa: F811
    tool_id, payment_id = _borrowed_power_tool(app, client)
    _volunteer_returns(client, tool_id)
    client.post("/logout")

    _close_account(client)

    assert stripe.refunds == [(payment_id, 3000)]


# DEC-009: databases created while deposits.member_id was NOT NULL are
# rebuilt so deposits can lose their member link, keeping every row.
def test_req003_existing_database_lets_deposits_lose_their_member(db_path, stripe):
    config = {"TESTING": True, "DATABASE": db_path, "PAYMENT_GATEWAY": stripe}
    create_app(config)
    conn = sqlite3.connect(db_path)
    conn.executescript(
        "DROP TABLE deposits;"
        "CREATE TABLE deposits (id INTEGER PRIMARY KEY AUTOINCREMENT,"
        " checkout_session_id TEXT NOT NULL UNIQUE,"
        " tool_id INTEGER NOT NULL REFERENCES tools (id),"
        " member_id INTEGER NOT NULL REFERENCES members (id),"
        " amount_cents INTEGER NOT NULL, currency TEXT NOT NULL, status TEXT NOT NULL,"
        " payment_id TEXT, reservation_id INTEGER REFERENCES reservations (id),"
        " created_at TEXT NOT NULL, paid_at TEXT);"
        "INSERT INTO tools (id, name, photo, description, category)"
        " VALUES (1, 'Drill', 'd.jpg', 'Drill.', 'Power tools');"
        "INSERT INTO members (id, name, email, phone, home_address, password_hash)"
        " VALUES (1, 'A', 'a@example.org', '1', 'x', 'h');"
        "INSERT INTO deposits (id, checkout_session_id, tool_id, member_id, amount_cents,"
        " currency, status, payment_id, created_at, paid_at) VALUES"
        " (7, 'cs_1', 1, 1, 3000, 'eur', 'paid', 'pi_1', '2026-01-01', '2026-01-01');"
    )
    conn.close()

    app = create_app(config)

    with app.app_context():
        conn = get_db()
        notnull = {r[1]: r[3] for r in conn.execute("PRAGMA table_info(deposits)")}
        assert notnull["member_id"] == 0
        conn.execute("UPDATE deposits SET member_id = NULL WHERE id = 7")
        row = conn.execute("SELECT * FROM deposits").fetchone()
        assert (row["id"], row["payment_id"], row["amount_cents"]) == (7, "pi_1", 3000)
        assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
