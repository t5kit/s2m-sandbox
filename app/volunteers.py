"""Volunteer accounts, managed by the coordinator (REQ-021, DEC-008).

The coordinator is a volunteer account with the coordinator flag set. The
first coordinator is created on the server with `flask create-coordinator`;
no web page creates a coordinator or sets the flag, except the hand-over,
where the coordinator passes the role to another active volunteer.

Only the coordinator can create and deactivate volunteer accounts.
"""

import sqlite3

import click
from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for
from flask.cli import with_appcontext
from werkzeug.security import generate_password_hash

from .auth import coordinator_required
from .db import get_db

bp = Blueprint("volunteer_accounts", __name__, url_prefix="/front-desk/volunteers")

VOLUNTEER_FIELDS = {
    "name": "Name",
    "email": "Email address",
    "password": "Password",
}

EMAIL_TAKEN_ERROR = "An account with this email address already exists."
CREATED_MESSAGE = "Volunteer account created for {name}."
DEACTIVATED_MESSAGE = "The volunteer account of {name} is deactivated."
CANNOT_DEACTIVATE_SELF_MESSAGE = (
    "You cannot deactivate your own account; hand the coordinator role to"
    " another volunteer first."
)
HANDED_OVER_MESSAGE = "{name} is now the coordinator."
CANNOT_HAND_OVER_MESSAGE = "The coordinator role can only go to another active volunteer."
COORDINATOR_EXISTS_ERROR = (
    "A coordinator already exists. The coordinator can hand the role to"
    " another volunteer on the website."
)


def email_in_use(email):
    """True if a volunteer or a member already uses this email address.

    Both kinds of account log in on the same page with their email address
    (Q-017), so an address can belong to only one account.
    """
    conn = get_db()
    for table in ("volunteers", "members"):
        row = conn.execute(
            f"SELECT 1 FROM {table} WHERE email = ? COLLATE NOCASE", (email,)
        ).fetchone()
        if row is not None:
            return True
    return False


def create_volunteer(name, email, password, is_coordinator=False):
    """Store a new active volunteer with a hashed password and return its id."""
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO volunteers (name, email, password_hash, is_coordinator)"
        " VALUES (?, ?, ?, ?)",
        (name, email, generate_password_hash(password), 1 if is_coordinator else 0),
    )
    conn.commit()
    return cur.lastrowid


def _volunteer_or_404(volunteer_id):
    row = get_db().execute(
        "SELECT * FROM volunteers WHERE id = ?", (volunteer_id,)
    ).fetchone()
    if row is None:
        abort(404)
    return row


def _render_page(values=None, errors=(), status=200):
    volunteers = get_db().execute(
        "SELECT id, name, email, is_coordinator, active FROM volunteers"
        " ORDER BY active DESC, name"
    ).fetchall()
    return render_template(
        "volunteer_accounts.html",
        volunteers=volunteers,
        fields=VOLUNTEER_FIELDS,
        values=values or {},
        errors=list(errors),
    ), status


@bp.get("")
@coordinator_required
def index():
    return _render_page()


@bp.post("")
@coordinator_required
def create():
    """The coordinator creates a volunteer account (REQ-021)."""
    values = {
        field: request.form.get(field, "")
        if field == "password"
        else request.form.get(field, "").strip()
        for field in VOLUNTEER_FIELDS
    }
    errors = [
        f"{label} is required."
        for field, label in VOLUNTEER_FIELDS.items()
        if not values[field].strip()
    ]
    if not errors and email_in_use(values["email"]):
        errors.append(EMAIL_TAKEN_ERROR)
    if not errors:
        try:
            create_volunteer(values["name"], values["email"], values["password"])
        except sqlite3.IntegrityError:
            errors.append(EMAIL_TAKEN_ERROR)
        else:
            flash(CREATED_MESSAGE.format(name=values["name"]))
            return redirect(url_for("volunteer_accounts.index"))
    values.pop("password", None)
    return _render_page(values, errors, 400)


@bp.post("/<int:volunteer_id>/deactivate")
@coordinator_required
def deactivate(volunteer_id):
    """The coordinator deactivates a volunteer account (REQ-021)."""
    volunteer = _volunteer_or_404(volunteer_id)
    if volunteer["id"] == g.volunteer["id"]:
        flash(CANNOT_DEACTIVATE_SELF_MESSAGE)
    else:
        conn = get_db()
        conn.execute("UPDATE volunteers SET active = 0 WHERE id = ?", (volunteer_id,))
        conn.commit()
        flash(DEACTIVATED_MESSAGE.format(name=volunteer["name"]))
    return redirect(url_for("volunteer_accounts.index"))


@bp.post("/<int:volunteer_id>/hand-over")
@coordinator_required
def hand_over(volunteer_id):
    """The coordinator hands the role to another active volunteer (REQ-021).

    Afterwards the previous coordinator remains a volunteer without the flag.
    """
    volunteer = _volunteer_or_404(volunteer_id)
    if volunteer["id"] == g.volunteer["id"] or not volunteer["active"]:
        flash(CANNOT_HAND_OVER_MESSAGE)
        return redirect(url_for("volunteer_accounts.index"))
    conn = get_db()
    with conn:
        conn.execute(
            "UPDATE volunteers SET is_coordinator = 0 WHERE id = ?", (g.volunteer["id"],)
        )
        conn.execute(
            "UPDATE volunteers SET is_coordinator = 1 WHERE id = ?", (volunteer_id,)
        )
    flash(HANDED_OVER_MESSAGE.format(name=volunteer["name"]))
    return redirect(url_for("front_desk.index"))


@click.command("create-coordinator")
@click.option("--name", prompt=True, help="The coordinator's name.")
@click.option("--email", prompt=True, help="The coordinator's email address.")
@click.option(
    "--password",
    prompt=True,
    hide_input=True,
    confirmation_prompt=True,
    help="Asked for when not given, without showing it.",
)
@with_appcontext
def create_coordinator_command(name, email, password):
    """Create the first coordinator account (REQ-021, DEC-008)."""
    name, email = name.strip(), email.strip()
    if not name or not email or not password:
        raise click.ClickException("Name, email address and password are required.")
    existing = get_db().execute(
        "SELECT 1 FROM volunteers WHERE is_coordinator = 1 AND active = 1"
    ).fetchone()
    if existing is not None:
        raise click.ClickException(COORDINATOR_EXISTS_ERROR)
    if email_in_use(email):
        raise click.ClickException(EMAIL_TAKEN_ERROR)
    create_volunteer(name, email, password, is_coordinator=True)
    click.echo(f"Created the coordinator account for {name}.")
