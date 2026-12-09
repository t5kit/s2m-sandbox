"""Delivery of produced emails through a plain SMTP server (REQ-016, DEC-007).

Reminder emails (REQ-015) are produced into the `emails` table and
waiting-list notifications (REQ-026) into the `outbox` table. `deliver_emails`
sends every email in both tables that has not been sent yet to its
`to_address` and sets `sent_at`. It runs as `flask send-emails` and is safe to
run repeatedly (assumption, Q-023): an email that could not be delivered keeps
`sent_at` NULL and is tried again on the next run.

The SMTP connection details come from settings (environment variables, see
`settings_from_env`), never from the code or the repository.
"""

import smtplib
import ssl
from datetime import datetime, timezone
from email.message import EmailMessage

import click
from flask import current_app
from flask.cli import with_appcontext

from .db import get_db

# Tables that hold produced emails waiting for delivery.
EMAIL_TABLES = ("emails", "outbox")

SECURITY_STARTTLS = "starttls"
SECURITY_SSL = "ssl"
SECURITY_NONE = "none"
SECURITY_MODES = (SECURITY_STARTTLS, SECURITY_SSL, SECURITY_NONE)

# Default connection security when SMTP_SECURITY is not set (assumption, Q-023).
DEFAULT_SECURITY = SECURITY_STARTTLS
DEFAULT_PORTS = {SECURITY_STARTTLS: 587, SECURITY_SSL: 465, SECURITY_NONE: 25}

SMTP_TIMEOUT_SECONDS = 30


class MailNotConfigured(Exception):
    """The SMTP settings needed to deliver emails are missing or invalid."""


def settings_from_env(environ):
    """Read the SMTP settings from environment variables (REQ-016).

    SMTP_HOST, SMTP_PORT, SMTP_USERNAME, SMTP_PASSWORD, SMTP_SENDER and
    SMTP_SECURITY (starttls, ssl or none). Unset variables become None.
    """
    return {
        "SMTP_HOST": environ.get("SMTP_HOST"),
        "SMTP_PORT": environ.get("SMTP_PORT"),
        "SMTP_USERNAME": environ.get("SMTP_USERNAME"),
        "SMTP_PASSWORD": environ.get("SMTP_PASSWORD"),
        "SMTP_SENDER": environ.get("SMTP_SENDER"),
        "SMTP_SECURITY": environ.get("SMTP_SECURITY"),
    }


def _settings(config):
    host = config.get("SMTP_HOST")
    sender = config.get("SMTP_SENDER")
    if not host or not sender:
        raise MailNotConfigured("SMTP_HOST and SMTP_SENDER must be set.")
    security = (config.get("SMTP_SECURITY") or DEFAULT_SECURITY).lower()
    if security not in SECURITY_MODES:
        raise MailNotConfigured(
            f"SMTP_SECURITY must be one of {', '.join(SECURITY_MODES)}."
        )
    port = config.get("SMTP_PORT") or DEFAULT_PORTS[security]
    try:
        port = int(port)
    except ValueError:
        raise MailNotConfigured("SMTP_PORT must be a number.") from None
    return {
        "host": host,
        "port": port,
        "username": config.get("SMTP_USERNAME") or None,
        "password": config.get("SMTP_PASSWORD") or "",
        "sender": sender,
        "security": security,
    }


def _connect(settings):
    if settings["security"] == SECURITY_SSL:
        smtp = smtplib.SMTP_SSL(
            settings["host"],
            settings["port"],
            timeout=SMTP_TIMEOUT_SECONDS,
            context=ssl.create_default_context(),
        )
    else:
        smtp = smtplib.SMTP(
            settings["host"], settings["port"], timeout=SMTP_TIMEOUT_SECONDS
        )
        if settings["security"] == SECURITY_STARTTLS:
            smtp.starttls(context=ssl.create_default_context())
    if settings["username"]:
        smtp.login(settings["username"], settings["password"])
    return smtp


def _pending(conn):
    pending = []
    for table in EMAIL_TABLES:
        rows = conn.execute(
            f"SELECT id, to_address, subject, body FROM {table}"
            " WHERE sent_at IS NULL ORDER BY id"
        ).fetchall()
        pending.extend((table, row) for row in rows)
    return pending


def deliver_emails(now=None):
    """Send every produced email not sent yet via SMTP to the member's email
    address, and mark it sent (REQ-016).

    Raises MailNotConfigured if the SMTP settings are missing. Returns the
    number of emails delivered.
    """
    conn = get_db()
    pending = _pending(conn)
    if not pending:
        return 0
    settings = _settings(current_app.config)
    delivered = 0
    smtp = _connect(settings)
    try:
        for table, row in pending:
            message = EmailMessage()
            message["From"] = settings["sender"]
            message["To"] = row["to_address"]
            message["Subject"] = row["subject"]
            message.set_content(row["body"])
            try:
                smtp.send_message(message)
            except (smtplib.SMTPRecipientsRefused, smtplib.SMTPDataError,
                    smtplib.SMTPSenderRefused) as exc:
                current_app.logger.warning(
                    "Email %s #%s was not delivered: %s", table, row["id"], exc
                )
                continue
            sent_at = (now or datetime.now(timezone.utc)).astimezone(timezone.utc)
            conn.execute(
                f"UPDATE {table} SET sent_at = ? WHERE id = ?",
                (sent_at.isoformat(timespec="seconds"), row["id"]),
            )
            conn.commit()
            delivered += 1
    finally:
        try:
            smtp.quit()
        except smtplib.SMTPException:
            smtp.close()
    return delivered


@click.command("send-emails")
@with_appcontext
def send_emails_command():
    """Deliver produced emails through the SMTP server (REQ-016, Q-023)."""
    try:
        delivered = deliver_emails()
    except MailNotConfigured as exc:
        raise click.ClickException(str(exc)) from None
    click.echo(f"Delivered {delivered} email(s).")
