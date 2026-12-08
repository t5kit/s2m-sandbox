"""Tools and the public catalog (REQ-005)."""

from flask import Blueprint, render_template

from .db import get_db

# Every tool has exactly one of these categories (REQ-005).
CATEGORIES = ("Garden", "Power tools", "Hand tools", "Ladders", "Other")

# Tool statuses. Only "available" tools are shown as available (REQ-005).
AVAILABLE = "available"
RESERVED = "reserved"
BORROWED = "borrowed"
IN_REPAIR = "in_repair"
STATUSES = (AVAILABLE, RESERVED, BORROWED, IN_REPAIR)

STATUS_LABELS = {
    AVAILABLE: "Available",
    RESERVED: "Reserved",
    BORROWED: "Borrowed",
    IN_REPAIR: "In repair",
}

# Tool photos are files in this folder under app/static/ (assumption Q-019).
PHOTO_FOLDER = "photos"

bp = Blueprint("tools", __name__)


def all_tools():
    """Return every tool in the catalog, ordered by name."""
    return get_db().execute(
        "SELECT id, name, photo, description, category, status"
        " FROM tools ORDER BY name COLLATE NOCASE, id"
    ).fetchall()


@bp.get("/catalog")
def catalog():
    """The public catalog; no login needed (REQ-005)."""
    return render_template(
        "catalog.html",
        tools=all_tools(),
        available=AVAILABLE,
        status_labels=STATUS_LABELS,
        photo_folder=PHOTO_FOLDER,
    )
