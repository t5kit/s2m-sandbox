"""Tests for U-018: produced emails are delivered to members through a plain
SMTP server configured by settings (REQ-016, DEC-007).

A small SMTP server runs in a thread on localhost and records every message
it receives, so the tests see what really arrives over SMTP.
"""

import base64
import pathlib
import smtplib
import socketserver
import threading
from datetime import datetime, timedelta, timezone
from email import message_from_bytes, policy

import pytest

from app import create_app
from app.db import get_db
from app.loans import pick_up_tool, return_tool
from app.mail import MailNotConfigured, deliver_emails
from app.reminders import send_reminders
from app.reservations import reserve_tool
from app.waiting_list import JOINED, join_waiting_list
from test_catalog import add_tool

SMTP_VARIABLES = (
    "SMTP_HOST",
    "SMTP_PORT",
    "SMTP_USERNAME",
    "SMTP_PASSWORD",
    "SMTP_SENDER",
    "SMTP_SECURITY",
)
T0 = datetime(2026, 12, 1, 10, 0, tzinfo=timezone.utc)  # pickup; due 2026-12-15
REMINDER_DAY = datetime(2026, 12, 13, 9, 0, tzinfo=timezone.utc)  # D-2 (Q-012)
SMTP_LOGIN = ("library-mailer", "test-smtp-password")
SENDER = "Maple Hollow Tool Library <library@example.org>"


class _SMTPHandler(socketserver.StreamRequestHandler):
    """Just enough of SMTP (RFC 5321, AUTH PLAIN) for smtplib."""

    def _reply(self, line):
        self.wfile.write((line + "\r\n").encode())

    def handle(self):
        server = self.server
        envelope = {"from": None, "to": [], "user": None}
        self._reply("220 test SMTP server ready")
        while True:
            raw = self.rfile.readline()
            if not raw:
                return
            line = raw.decode().rstrip("\r\n")
            verb = line.split(" ", 1)[0].upper()
            if verb == "EHLO":
                self._reply("250-localhost")
                self._reply("250 AUTH PLAIN")
            elif verb == "HELO":
                self._reply("250 localhost")
            elif verb == "AUTH":
                parts = line.split()
                if len(parts) != 3 or parts[1].upper() != "PLAIN":
                    self._reply("504 only AUTH PLAIN with initial response")
                    continue
                _, user, password = base64.b64decode(parts[2]).decode().split("\0")
                if (user, password) == server.login:
                    envelope["user"] = user
                    self._reply("235 authenticated")
                else:
                    self._reply("535 bad credentials")
            elif verb == "MAIL":
                if server.login and envelope["user"] is None:
                    self._reply("530 authentication required")
                    continue
                envelope["from"] = line.split(":", 1)[1].strip().split()[0].strip("<>")
                envelope["to"] = []
                self._reply("250 ok")
            elif verb == "RCPT":
                address = line.split(":", 1)[1].strip().split()[0].strip("<>")
                if address in server.refused:
                    self._reply("550 no such mailbox")
                    continue
                envelope["to"].append(address)
                self._reply("250 ok")
            elif verb == "DATA":
                self._reply("354 end with <CRLF>.<CRLF>")
                data = []
                while True:
                    chunk = self.rfile.readline()
                    if chunk in (b".\r\n", b""):
                        break
                    if chunk.startswith(b".."):
                        chunk = chunk[1:]
                    data.append(chunk)
                server.received.append(
                    {
                        "from": envelope["from"],
                        "to": list(envelope["to"]),
                        "user": envelope["user"],
                        "message": message_from_bytes(b"".join(data), policy=policy.default),
                    }
                )
                self._reply("250 queued")
            elif verb == "RSET":
                envelope.update({"from": None, "to": []})
                self._reply("250 ok")
            elif verb == "NOOP":
                self._reply("250 ok")
            elif verb == "QUIT":
                self._reply("221 bye")
                return
            else:
                self._reply("502 not implemented")


class _SMTPServer(socketserver.ThreadingTCPServer):
    daemon_threads = True
    allow_reuse_address = True


@pytest.fixture
def smtp_server():
    server = _SMTPServer(("127.0.0.1", 0), _SMTPHandler)
    server.received = []
    server.refused = set()
    server.login = SMTP_LOGIN
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server
    server.shutdown()
    server.server_close()


@pytest.fixture
def mail_app(db_path, smtp_server):
    """An app whose SMTP settings point to the test SMTP server."""
    return create_app(
        {
            "TESTING": True,
            "DATABASE": db_path,
            "SECRET_KEY": "test-only-key",
            "SMTP_HOST": "127.0.0.1",
            "SMTP_PORT": str(smtp_server.server_address[1]),
            "SMTP_USERNAME": SMTP_LOGIN[0],
            "SMTP_PASSWORD": SMTP_LOGIN[1],
            "SMTP_SENDER": SENDER,
            "SMTP_SECURITY": "none",
        }
    )


def _add_member(app, name, email):
    with app.app_context():
        conn = get_db()
        cur = conn.execute(
            "INSERT INTO members (name, email, phone, home_address, password_hash)"
            " VALUES (?, ?, '555-0101', '12 Willow Lane', 'x')",
            (name, email),
        )
        conn.commit()
        return cur.lastrowid


def _lend(app, member_id, name="Claw hammer"):
    tool_id = add_tool(app, name, "hammer.jpg", "A hammer.", "Hand tools")
    with app.app_context():
        assert reserve_tool(tool_id, member_id, now=T0) is not None
        assert pick_up_tool(tool_id, now=T0) is not None
    return tool_id


def _produce_reminder(app, member_id):
    _lend(app, member_id)
    with app.app_context():
        assert send_reminders(now=REMINDER_DAY) == 1


def _produce_waiting_list_email(app, borrower_id, waiting_id):
    tool_id = _lend(app, borrower_id, "Hedge trimmer")
    with app.app_context():
        assert join_waiting_list(tool_id, waiting_id, now=T0) == JOINED
        assert return_tool(tool_id, now=T0 + timedelta(days=3))


def _deliver(app):
    with app.app_context():
        return deliver_emails(now=REMINDER_DAY)


# REQ-016: Reminder and waiting-list emails are sent via SMTP to the
# member's email address. With the settings pointing to a test SMTP server,
# a reminder and a waiting-list notification are received by that server,
# addressed to the member.
def test_req016_reminder_is_received_by_smtp_server_addressed_to_member(mail_app, smtp_server):
    ada = _add_member(mail_app, "Ada Birch", "ada@example.org")
    _produce_reminder(mail_app, ada)

    assert _deliver(mail_app) == 1

    assert len(smtp_server.received) == 1
    received = smtp_server.received[0]
    assert received["to"] == ["ada@example.org"]
    assert received["message"]["To"] == "ada@example.org"
    assert "Claw hammer" in received["message"]["Subject"]
    assert "2026-12-15" in received["message"].get_content()


def test_req016_waiting_list_notification_is_received_addressed_to_member(mail_app, smtp_server):
    ada = _add_member(mail_app, "Ada Birch", "ada@example.org")
    ben = _add_member(mail_app, "Ben Cedar", "ben@example.org")
    _produce_waiting_list_email(mail_app, ada, ben)

    assert _deliver(mail_app) == 1

    assert len(smtp_server.received) == 1
    received = smtp_server.received[0]
    assert received["to"] == ["ben@example.org"]
    assert received["message"]["To"] == "ben@example.org"
    assert "Hedge trimmer" in received["message"]["Subject"]
    assert "reserved for you" in received["message"].get_content()


def test_req016_delivered_emails_are_marked_sent_and_not_sent_twice(mail_app, smtp_server):
    ada = _add_member(mail_app, "Ada Birch", "ada@example.org")
    ben = _add_member(mail_app, "Ben Cedar", "ben@example.org")
    _produce_reminder(mail_app, ada)
    _produce_waiting_list_email(mail_app, ada, ben)

    assert _deliver(mail_app) == 2
    assert _deliver(mail_app) == 0

    assert sorted(r["to"][0] for r in smtp_server.received) == [
        "ada@example.org",
        "ben@example.org",
    ]
    with mail_app.app_context():
        conn = get_db()
        for table in ("emails", "outbox"):
            unsent = conn.execute(
                f"SELECT COUNT(*) FROM {table} WHERE sent_at IS NULL"
            ).fetchone()[0]
            assert unsent == 0


def test_req016_refused_email_stays_unsent_and_is_retried(mail_app, smtp_server):
    ada = _add_member(mail_app, "Ada Birch", "ada@example.org")
    ben = _add_member(mail_app, "Ben Cedar", "ben@example.org")
    _produce_reminder(mail_app, ada)
    _produce_waiting_list_email(mail_app, ada, ben)
    smtp_server.refused.add("ada@example.org")

    assert _deliver(mail_app) == 1
    assert [r["to"] for r in smtp_server.received] == [["ben@example.org"]]

    smtp_server.refused.clear()
    assert _deliver(mail_app) == 1
    assert [r["to"] for r in smtp_server.received][-1] == ["ada@example.org"]


# REQ-016: The SMTP host, port, login, password and sender address are read
# from settings; changing them requires no code change.
def test_req016_smtp_settings_are_read_from_environment(db_path, smtp_server, monkeypatch):
    monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
    monkeypatch.setenv("SMTP_PORT", str(smtp_server.server_address[1]))
    monkeypatch.setenv("SMTP_USERNAME", SMTP_LOGIN[0])
    monkeypatch.setenv("SMTP_PASSWORD", SMTP_LOGIN[1])
    monkeypatch.setenv("SMTP_SENDER", "desk@example.org")
    monkeypatch.setenv("SMTP_SECURITY", "none")
    app = create_app({"TESTING": True, "DATABASE": db_path, "SECRET_KEY": "test-only-key"})
    ada = _add_member(app, "Ada Birch", "ada@example.org")
    _produce_reminder(app, ada)

    assert _deliver(app) == 1

    received = smtp_server.received[0]
    assert received["user"] == SMTP_LOGIN[0]
    assert received["from"] == "desk@example.org"
    assert received["message"]["From"] == "desk@example.org"


def test_req016_wrong_smtp_password_delivers_nothing(mail_app, smtp_server):
    ada = _add_member(mail_app, "Ada Birch", "ada@example.org")
    _produce_reminder(mail_app, ada)
    mail_app.config["SMTP_PASSWORD"] = "wrong"

    with pytest.raises(smtplib.SMTPAuthenticationError):
        _deliver(mail_app)

    assert smtp_server.received == []
    with mail_app.app_context():
        assert get_db().execute(
            "SELECT COUNT(*) FROM emails WHERE sent_at IS NULL"
        ).fetchone()[0] == 1


def test_req016_missing_smtp_settings_are_reported(app):
    ada = _add_member(app, "Ada Birch", "ada@example.org")
    _produce_reminder(app, ada)
    app.config.update(SMTP_HOST=None, SMTP_SENDER=None)

    with pytest.raises(MailNotConfigured):
        _deliver(app)

    result = app.test_cli_runner().invoke(args=["send-emails"])
    assert result.exit_code != 0
    assert "SMTP_HOST" in result.output


def test_req016_send_emails_command_delivers_produced_emails(mail_app, smtp_server):
    ada = _add_member(mail_app, "Ada Birch", "ada@example.org")
    _produce_reminder(mail_app, ada)

    result = mail_app.test_cli_runner().invoke(args=["send-emails"])

    assert result.exit_code == 0, result.output
    assert "Delivered 1 email(s)." in result.output
    assert [r["to"] for r in smtp_server.received] == [["ada@example.org"]]


# REQ-016: No SMTP credentials are stored in the source code or the
# repository.
def test_req016_app_has_no_built_in_smtp_settings_or_credentials(db_path, monkeypatch):
    for name in SMTP_VARIABLES:
        monkeypatch.delenv(name, raising=False)

    app = create_app({"TESTING": True, "DATABASE": db_path, "SECRET_KEY": "test-only-key"})

    for name in SMTP_VARIABLES:
        assert app.config[name] is None, name


def test_req016_no_smtp_credentials_file_in_repository():
    root = pathlib.Path(__file__).resolve().parent.parent
    names = [p.name for p in root.iterdir()] + [p.name for p in (root / "app").iterdir()]
    assert not any(name == ".env" or name.startswith(".env.") for name in names)
