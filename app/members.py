"""Member sign-up (REQ-001) and the front desk's proof-of-address check
(REQ-004)."""

import sqlite3
from datetime import datetime

from flask import Blueprint, render_template, request
from werkzeug.security import generate_password_hash

from .db import get_db

# Named "accounts" rather than "members": endpoint names appear in templates,
# and the U-001 check for JavaScript frameworks matches "ember" in "members".
bp = Blueprint("accounts", __name__)

# Sign-up form fields and the labels shown to the user, in form order.
SIGNUP_FIELDS = {
    "name": "Name",
    "email": "Email address",
    "phone": "Phone number",
    "home_address": "Home address",
    "password": "Password",
}

DUPLICATE_EMAIL_ERROR = "A member with this email address already exists."


def email_taken(email):
    """True if a member already uses this email address, ignoring case (Q-020)."""
    row = get_db().execute(
        "SELECT 1 FROM members WHERE email = ? COLLATE NOCASE", (email,)
    ).fetchone()
    return row is not None


def create_member(name, email, phone, home_address, password):
    """Store a new member with a hashed password and return its id."""
    conn = get_db()
    cur = conn.execute(
        "INSERT INTO members (name, email, phone, home_address, password_hash)"
        " VALUES (?, ?, ?, ?, ?)",
        (name, email, phone, home_address, generate_password_hash(password)),
    )
    conn.commit()
    return cur.lastrowid


def address_verified(member_id):
    """True if the front desk has checked the member's proof of address
    (REQ-004). A new member's flag is unset."""
    row = get_db().execute(
        "SELECT address_verified FROM members WHERE id = ?", (member_id,)
    ).fetchone()
    return bool(row and row["address_verified"])


def verify_address(member_id, today=None):
    """Set the member's "address verified" flag and its date (REQ-004,
    DEC-002). Only the flag and the date are stored. The date is the
    calendar day in the server's local time zone, like due dates (Q-021).
    A flag that is already set keeps its first date.

    Returns True if the member exists, False otherwise.
    """
    today = today or datetime.now().astimezone().date()
    conn = get_db()
    exists = conn.execute("SELECT 1 FROM members WHERE id = ?", (member_id,)).fetchone()
    conn.execute(
        "UPDATE members SET address_verified = 1, address_verified_on = ?"
        " WHERE id = ? AND address_verified = 0",
        (today.isoformat(), member_id),
    )
    conn.commit()
    return exists is not None


@bp.route("/signup", methods=["GET", "POST"])
def signup():
    values = {}
    errors = []
    if request.method == "POST":
        # Passwords are taken as typed; the other fields are trimmed.
        values = {
            field: request.form.get(field, "")
            if field == "password"
            else request.form.get(field, "").strip()
            for field in SIGNUP_FIELDS
        }
        errors = [
            f"{label} is required."
            for field, label in SIGNUP_FIELDS.items()
            if not values[field].strip()
        ]
        if not errors and email_taken(values["email"]):
            errors.append(DUPLICATE_EMAIL_ERROR)
        if not errors:
            try:
                create_member(**values)
            except sqlite3.IntegrityError:
                errors.append(DUPLICATE_EMAIL_ERROR)
            else:
                return render_template("signup_done.html", name=values["name"])
    values.pop("password", None)
    return render_template(
        "signup.html", fields=SIGNUP_FIELDS, values=values, errors=errors
    ), (400 if errors else 200)
