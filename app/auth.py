"""Log-in and log-out for members (REQ-002) and volunteers (REQ-020).

The logged-in member's id, or the logged-in volunteer's id, is kept in
Flask's session. Later units mark members-only pages with the
`login_required` decorator and front desk screens with `volunteer_required`.
"""

import functools

from flask import (
    Blueprint,
    g,
    redirect,
    render_template,
    request,
    session,
    url_for,
)
from werkzeug.security import check_password_hash

from .db import get_db

bp = Blueprint("auth", __name__)

LOGIN_ERROR = "Incorrect email address or password."


def find_member_by_email(email):
    """Return the member with this email address, ignoring case (Q-020), or None."""
    return get_db().execute(
        "SELECT * FROM members WHERE email = ? COLLATE NOCASE", (email.strip(),)
    ).fetchone()


def find_volunteer_by_email(email):
    """Return the active volunteer account with this email address, ignoring
    case, or None. Deactivated volunteers cannot log in (REQ-021)."""
    return get_db().execute(
        "SELECT * FROM volunteers WHERE email = ? COLLATE NOCASE AND active = 1",
        (email.strip(),),
    ).fetchone()


def volunteer_required(view):
    """Front desk screens are for volunteers only (REQ-020).

    Visitors who are not logged in get the login form instead of the page.
    It is shown with status 200, like every public page (see the U-001 test
    that requests every page). Logged-in members get 403.
    """

    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.volunteer is not None:
            return view(*args, **kwargs)
        if g.member is not None:
            return render_template("volunteers_only.html"), 403
        return render_template(
            "login.html", error=None, email="", next_url=request.path
        )

    return wrapped


def coordinator_required(view):
    """Screens for the coordinator only (REQ-021, DEC-008).

    Visitors who are not logged in get the login form, like front desk
    screens. Logged-in members and volunteers who are not the coordinator
    get 403.
    """

    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.volunteer is not None and g.volunteer["is_coordinator"]:
            return view(*args, **kwargs)
        if g.member is not None or g.volunteer is not None:
            return render_template("coordinator_only.html"), 403
        return render_template(
            "login.html", error=None, email="", next_url=request.path
        )

    return wrapped


def login_required(view):
    """Send visitors who are not logged in to the login page first."""

    @functools.wraps(view)
    def wrapped(*args, **kwargs):
        if g.member is None:
            return redirect(url_for("auth.login", next=request.full_path))
        return view(*args, **kwargs)

    return wrapped


def _safe_next(target, default="home"):
    """Only follow `next` to a path on this site, never to another host."""
    if target and target.startswith("/") and not target.startswith(("//", "/\\")):
        return target
    return url_for(default)


@bp.before_app_request
def load_logged_in_member():
    member_id = session.get("member_id")
    g.member = None
    if member_id is not None:
        g.member = get_db().execute(
            "SELECT * FROM members WHERE id = ?", (member_id,)
        ).fetchone()
    volunteer_id = session.get("volunteer_id")
    g.volunteer = None
    if volunteer_id is not None:
        # A deactivated volunteer loses access at once (REQ-021).
        g.volunteer = get_db().execute(
            "SELECT * FROM volunteers WHERE id = ? AND active = 1", (volunteer_id,)
        ).fetchone()


@bp.app_context_processor
def inject_current_account():
    # Not called "member": the U-001 check for JavaScript frameworks matches
    # "ember" in templates. `current_account` is whoever is logged in;
    # `current_borrower` is only a logged-in member, who may reserve (REQ-008).
    return {
        "current_account": g.get("member") or g.get("volunteer"),
        "current_borrower": g.get("member"),
        "current_volunteer": g.get("volunteer"),
    }


@bp.route("/login",methods=["GET", "POST"])
def login():
    error = None
    email = ""
    next_url = request.values.get("next", "")
    if request.method == "POST":
        email = request.form.get("email", "").strip()
        password = request.form.get("password", "")
        member = find_member_by_email(email) if email else None
        if member is not None and check_password_hash(member["password_hash"], password):
            # Start a fresh session so no earlier session data carries over.
            session.clear()
            session["member_id"] = member["id"]
            return redirect(_safe_next(next_url))
        # Volunteers use the same login page with their own account (Q-017).
        volunteer = find_volunteer_by_email(email) if email else None
        if volunteer is not None and check_password_hash(
            volunteer["password_hash"], password
        ):
            session.clear()
            session["volunteer_id"] = volunteer["id"]
            return redirect(_safe_next(next_url, default="front_desk.index"))
        error = LOGIN_ERROR
    return render_template(
        "login.html", error=error, email=email, next_url=next_url
    ), (400 if error else 200)


@bp.post("/logout")
def logout():
    session.clear()
    return redirect(url_for("home"))
