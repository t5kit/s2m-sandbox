"""Front desk screens, for logged-in volunteers only (REQ-020).

Volunteers mark reserved tools as picked up and borrowed tools as returned
here (REQ-018). Later units add their screens to this blueprint and mark
them with `volunteer_required`.
"""

from flask import Blueprint, abort, flash, redirect, render_template, url_for

from .auth import volunteer_required
from .db import get_db
from .loans import borrowed_tools, pick_up_tool, reserved_tools, return_tool

bp = Blueprint("front_desk", __name__, url_prefix="/front-desk")

PICKED_UP_MESSAGE = "{name} is now on loan to {member}, due back on {due}."
CANNOT_PICK_UP_MESSAGE = "{name} has no current reservation, so it cannot be marked as picked up."
RETURNED_MESSAGE = "{name} is returned and available again."
CANNOT_RETURN_MESSAGE = "{name} is not borrowed, so it cannot be marked as returned."


def _tool_or_404(tool_id):
    tool = get_db().execute("SELECT id, name FROM tools WHERE id = ?", (tool_id,)).fetchone()
    if tool is None:
        abort(404)
    return tool


@bp.get("")
@volunteer_required
def index():
    return render_template(
        "front_desk.html", reserved=reserved_tools(), borrowed=borrowed_tools()
    )


@bp.post("/tools/<int:tool_id>/pick-up")
@volunteer_required
def pick_up(tool_id):
    tool = _tool_or_404(tool_id)
    loan_id = pick_up_tool(tool_id)
    if loan_id is None:
        flash(CANNOT_PICK_UP_MESSAGE.format(name=tool["name"]))
    else:
        loan = get_db().execute(
            "SELECT l.due_date, m.name FROM loans l JOIN members m ON m.id = l.member_id"
            " WHERE l.id = ?",
            (loan_id,),
        ).fetchone()
        flash(PICKED_UP_MESSAGE.format(name=tool["name"], member=loan["name"], due=loan["due_date"]))
    return redirect(url_for("front_desk.index"))


@bp.post("/tools/<int:tool_id>/return")
@volunteer_required
def return_(tool_id):
    tool = _tool_or_404(tool_id)
    if return_tool(tool_id):
        flash(RETURNED_MESSAGE.format(name=tool["name"]))
    else:
        flash(CANNOT_RETURN_MESSAGE.format(name=tool["name"]))
    return redirect(url_for("front_desk.index"))
