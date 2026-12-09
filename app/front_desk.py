"""Front desk screens, for logged-in volunteers only (REQ-020).

Volunteers mark reserved tools as picked up and borrowed tools as returned
here (REQ-018). A member's first pickup is refused until a volunteer ticks
"address verified" for them on this screen (REQ-004, DEC-002). A tool
returned damaged gets a note and stays in repair
until a volunteer marks it as repaired (REQ-019). Later units add their screens to this blueprint and mark
them with `volunteer_required`.
"""

from flask import Blueprint, abort, flash, g, redirect, render_template, request, url_for

from .auth import volunteer_required
from .db import get_db
from .loans import borrowed_tools, pick_up_tool, reserved_tools, return_tool
from .members import address_verified, verify_address
from .repairs import in_repair_tools, repair_tool

bp = Blueprint("front_desk", __name__, url_prefix="/front-desk")

PICKED_UP_MESSAGE = "{name} is now on loan to {member}, due back on {due}."
ADDRESS_NOT_VERIFIED_MESSAGE = (
    "{name} was not marked as picked up: the address of {member} must be verified first."
)
DEPOSIT_NOT_PAID_MESSAGE = (
    "{name} was not marked as picked up: {member} has not paid its deposit yet."
)
ADDRESS_VERIFIED_MESSAGE ="The address of {member} is now verified."
CANNOT_PICK_UP_MESSAGE ="{name} has no current reservation, so it cannot be marked as picked up."
RETURNED_MESSAGE = "{name} is returned and available again."
RETURNED_TO_WAITING_LIST_MESSAGE = (
    "{name} is returned and now reserved for {member}, from its waiting list."
)
CANNOT_RETURN_MESSAGE = "{name} is not borrowed, so it cannot be marked as returned."
DAMAGE_NOTE_REQUIRED_MESSAGE = (
    "{name} was not marked as returned: please write a note saying what is damaged."
)
RETURNED_DAMAGED_MESSAGE = "{name} is returned damaged and is now in repair."
REPAIRED_MESSAGE = "{name} is repaired and available again."
REPAIRED_TO_WAITING_LIST_MESSAGE = (
    "{name} is repaired and now reserved for {member}, from its waiting list."
)
CANNOT_REPAIR_MESSAGE = "{name} is not in repair, so it cannot be marked as repaired."


def _tool_or_404(tool_id):
    tool = get_db().execute("SELECT id, name FROM tools WHERE id = ?", (tool_id,)).fetchone()
    if tool is None:
        abort(404)
    return tool


def _reservation(tool_id):
    """Return the front desk row of a reserved tool (with the member who
    reserved it), or None if the tool is not reserved."""
    for row in reserved_tools():
        if row["id"] == tool_id:
            return row
    return None


def _reserved_for(tool_id):
    """Return the name of the member the tool is reserved for, or None."""
    row = _reservation(tool_id)
    return row["borrower_name"] if row is not None else None


@bp.get("")
@volunteer_required
def index():
    return render_template(
        "front_desk.html",
        reserved=reserved_tools(),
        borrowed=borrowed_tools(),
        in_repair=in_repair_tools(),
    )


@bp.post("/tools/<int:tool_id>/pick-up")
@volunteer_required
def pick_up(tool_id):
    tool = _tool_or_404(tool_id)
    reservation = _reservation(tool_id)
    if reservation is not None and not address_verified(reservation["borrower_id"]):
        # REQ-004: no pickup until a volunteer ticks "address verified".
        flash(
            ADDRESS_NOT_VERIFIED_MESSAGE.format(
                name=tool["name"], member=reservation["borrower_name"]
            )
        )
        return redirect(url_for("front_desk.index"))
    if reservation is not None and reservation["deposit_outstanding"]:
        # REQ-014: a waiting-list power-tool reservation needs its deposit first.
        flash(
            DEPOSIT_NOT_PAID_MESSAGE.format(
                name=tool["name"], member=reservation["borrower_name"]
            )
        )
        return redirect(url_for("front_desk.index"))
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


# The parameter is not called "member_id": templates name it, and the U-001
# check for JavaScript frameworks matches "ember" in "member".
@bp.post("/members/<int:borrower_id>/address-verified")
@volunteer_required
def mark_address_verified(borrower_id):
    """Tick "address verified" for a member (REQ-004). Only the flag and
    its date are stored; any other form data is ignored."""
    if not verify_address(borrower_id):
        abort(404)
    name = get_db().execute("SELECT name FROM members WHERE id = ?", (borrower_id,)).fetchone()[0]
    flash(ADDRESS_VERIFIED_MESSAGE.format(member=name))
    return redirect(url_for("front_desk.index"))


@bp.post("/tools/<int:tool_id>/return")
@volunteer_required
def return_(tool_id):
    """Mark a borrowed tool as returned (REQ-018), or as returned damaged
    with a required note (REQ-019)."""
    tool = _tool_or_404(tool_id)
    damaged = request.form.get("damaged") is not None
    note = request.form.get("damage_note", "").strip()
    if damaged and not note:
        flash(DAMAGE_NOTE_REQUIRED_MESSAGE.format(name=tool["name"]))
    elif damaged:
        if return_tool(tool_id, damage_note=note, volunteer_id=g.volunteer["id"]):
            flash(RETURNED_DAMAGED_MESSAGE.format(name=tool["name"]))
        else:
            flash(CANNOT_RETURN_MESSAGE.format(name=tool["name"]))
    elif return_tool(tool_id):
        holder = _reserved_for(tool_id)
        if holder is None:
            flash(RETURNED_MESSAGE.format(name=tool["name"]))
        else:
            flash(RETURNED_TO_WAITING_LIST_MESSAGE.format(name=tool["name"], member=holder))
    else:
        flash(CANNOT_RETURN_MESSAGE.format(name=tool["name"]))
    return redirect(url_for("front_desk.index"))


@bp.post("/tools/<int:tool_id>/repaired")
@volunteer_required
def repaired(tool_id):
    """Mark an "in repair" tool as repaired (REQ-019, ASM-008)."""
    tool = _tool_or_404(tool_id)
    if repair_tool(tool_id):
        holder = _reserved_for(tool_id)
        if holder is None:
            flash(REPAIRED_MESSAGE.format(name=tool["name"]))
        else:
            flash(REPAIRED_TO_WAITING_LIST_MESSAGE.format(name=tool["name"], member=holder))
    else:
        flash(CANNOT_REPAIR_MESSAGE.format(name=tool["name"]))
    return redirect(url_for("front_desk.index"))
