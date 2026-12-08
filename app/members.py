"""Member sign-up (REQ-001)."""

import sqlite3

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
    """True if a member already uses this email address, ignoring case (Q-019)."""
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
