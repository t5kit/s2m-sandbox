"""Tools and the public catalog (REQ-005), with search and filter (REQ-006)."""

from flask import Blueprint, g, render_template, request

from .db import get_db

# Every tool has exactly one of these categories (REQ-005).
CATEGORIES = ("Garden", "Power tools", "Hand tools", "Ladders", "Cleaning", "Other")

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


def find_tools(query="", category=""):
    """Return the tools whose name contains `query` (ignoring case) and,
    if `category` is one of CATEGORIES, that are in that category (REQ-006).

    An empty query or category does not filter. Matching is done in Python
    with casefold() so that it ignores case for non-ASCII letters too and
    treats characters such as % and _ literally.
    """
    needle = query.strip().casefold()
    return [
        tool
        for tool in all_tools()
        if needle in tool["name"].casefold()
        and (category not in CATEGORIES or tool["category"] == category)
    ]


@bp.get("/catalog")
def catalog():
    """The public catalog; no login needed for browsing, searching or
    filtering (REQ-005, REQ-006, ASM-002)."""
    query = request.args.get("q", "").strip()
    category = request.args.get("category", "")
    if category not in CATEGORIES:
        category = ""
    from .deposits import DEPOSIT_CATEGORY, deposit_label
    from .waiting_list import waiting_tool_ids

    waiting = waiting_tool_ids(g.member["id"]) if g.member is not None else set()
    return render_template(
        "catalog.html",
        tools=find_tools(query, category),
        query=query,
        category=category,
        categories=CATEGORIES,
        filtered=bool(query or category),
        available=AVAILABLE,
        status_labels=STATUS_LABELS,
        photo_folder=PHOTO_FOLDER,
        waiting=waiting,
        deposit_category=DEPOSIT_CATEGORY,
        deposit=deposit_label(),
    )
