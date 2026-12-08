"""Front desk screens, for logged-in volunteers only (REQ-020).

Later units (for example pickup and return, U-011) add their screens to this
blueprint and mark them with `volunteer_required`.
"""

from flask import Blueprint, render_template

from .auth import volunteer_required

bp = Blueprint("front_desk", __name__, url_prefix="/front-desk")


@bp.get("")
@volunteer_required
def index():
    return render_template("front_desk.html")
