"""Kitchen safety game for children in the Kids area.

A virtual stove: children learn to keep back, get a grown-up and observe
heat without touching the stove. Four age levels (2-3, 4-5, 6-7, 8-10) share one game
and one positive-only rule: a tap that is not the expected step never
advances, never counts and never marks a choice. It only guides back
to the expected step. There is no time limit and no score.
"""
from __future__ import annotations

from flask import Blueprint, render_template

from .auth import login_required


bp = Blueprint("kids_kitchen", __name__, url_prefix="/kids/kitchen")

# Age levels: younger children get fewer steps and one clear target,
# older children get the full realistic sequence. Step ids are the
# contract with static/js/kids_kitchen_logic.js and the template.
KITCHEN_LEVELS = {
    "2-3": {
        "ageDe": "2 bis 3 Jahre",
        "ageEn": "ages 2 to 3",
        "steps": ["fetch-adult"],
    },
    "4-5": {
        "ageDe": "4 bis 5 Jahre",
        "ageEn": "ages 4 to 5",
        "steps": ["fetch-adult", "measure"],
    },
    "6-7": {
        "ageDe": "6 bis 7 Jahre",
        "ageEn": "ages 6 to 7",
        "steps": ["fetch-adult", "measure", "knob-off"],
    },
    "8-10": {
        "ageDe": "8 bis 10 Jahre",
        "ageEn": "ages 8 to 10",
        "steps": ["fetch-adult", "measure", "knob-off", "cool-down"],
    },
}


def kitchen_config() -> dict:
    """JSON-safe game configuration embedded into the kitchen template."""
    return {"levels": KITCHEN_LEVELS}


@bp.after_request
def _private_response(response):
    response.headers["Cache-Control"] = "private, no-store"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["X-Robots-Tag"] = "noindex, nofollow"
    return response


@bp.get("")
@bp.get("/")
@login_required
def index():
    """Kitchen safety: switch the stove off, step by step, ages 2-10."""
    return render_template(
        "kids/kitchen.html", kitchen_config=kitchen_config(), kids_mode=True
    )
