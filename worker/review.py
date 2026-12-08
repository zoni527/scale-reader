"""Step 8: review page. Accept, reject or correct readings by hand.

    /              doubtful readings (with photos), then recent readings
    /r/<asset_id>  one reading, e.g. linked from Grafana's "Needs a look" table
    /photo/<id>    the photo, fetched from Immich (the browser never needs Immich's key)

Logs in to Postgres as 'reviewer', which may only change status, corrected_kg,
review_note and reviewed_at (see db.ROLES). The worker archives the photo in
Immich on its next round once a reading is accepted or rejected.

Run: uv run review.py   (http://localhost:8080)
"""

import hmac
import logging
import os
import re
import uuid
from decimal import Decimal
from urllib.parse import urlsplit

from flask import Flask, Response, abort, redirect, render_template, request, url_for
from waitress import serve

import check
import db
import immich

PORT = int(os.environ.get("REVIEW_PORT", "8080"))
RECENT_DAYS = 14
# A corrected weight is typed like the scale shows it: 107.9 (a comma works too)
TYPED_WEIGHT = re.compile(r"\d{2,3}([.,]\d)?")

app = Flask(__name__)
log = logging.getLogger("review")

COLUMNS = """
    asset_id::text, taken_at, status, reason, weight_kg, corrected_kg,
    raw_answer, model, review_note, reviewed_at
"""


def connect():
    return db.connect(user="reviewer", password_env="REVIEW_DB_PASSWORD")


def as_dicts(cursor) -> list[dict]:
    names = [column.name for column in cursor.description]
    return [dict(zip(names, row)) for row in cursor.fetchall()]


# Only real asset ids get anywhere near the database or Immich
def valid_id(asset_id: str) -> str:
    try:
        return str(uuid.UUID(asset_id))
    except ValueError:
        abort(404)


@app.template_filter("local")
def local_time(value) -> str:
    return value.astimezone(immich.HOME_ZONE).strftime("%a %d.%m. %H:%M") if value else ""


@app.get("/")
def index():
    with connect() as conn:
        doubtful = as_dicts(conn.execute(
            f"select {COLUMNS} from readings where status = 'doubtful' order by taken_at desc"))
        recent = as_dicts(conn.execute(
            f"""select {COLUMNS} from readings
                where status in ('accepted', 'rejected')
                  and taken_at > now() - make_interval(days => %s)
                order by taken_at desc""",
            (RECENT_DAYS,)))
    return render_template("review.html", doubtful=doubtful, recent=recent,
                           recent_days=RECENT_DAYS, message=request.args.get("message"))


@app.get("/r/<asset_id>")
def one(asset_id: str):
    with connect() as conn:
        rows = as_dicts(conn.execute(
            f"select {COLUMNS} from readings where asset_id = %s", (valid_id(asset_id),)))
    if not rows:
        abort(404)
    return render_template("review.html", single=rows[0], message=request.args.get("message"))


@app.get("/photo/<asset_id>")
def photo(asset_id: str):
    image = immich.preview(valid_id(asset_id))
    # Photos never change, so the browser may keep them for a day
    return Response(image, mimetype="image/jpeg", headers={"Cache-Control": "private, max-age=86400"})


# Token for the phone notification buttons (Home Assistant calls /api/... with it).
# Not set: the API is off.
API_TOKEN = os.environ.get("REVIEW_API_TOKEN", "")


# A form on another website could make your browser post here while you're on the
# tailnet. Browsers say where a form came from (Origin), so only same-site posts count.
# The API is the exception: it proves itself with the token instead.
@app.before_request
def same_site_posts_only():
    if request.method == "POST" and not request.path.startswith("/api/"):
        origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
        if urlsplit(origin).netloc != request.host:
            abort(403)


class Refused(Exception):
    """The decision can't be applied; the message says why, for the person."""


# The one place a decision is checked and saved, for the form and the API alike.
# Returns a short description of what was done.
def apply_decision(asset_id: str, action: str, typed: str, note: str | None,
                   only_if_doubtful: bool = False) -> str:
    with connect() as conn:
        row = conn.execute(
            "select weight_kg, status from readings where asset_id = %s", (asset_id,)).fetchone()
        if row is None:
            abort(404)
        model_weight, current = row
        if only_if_doubtful and current != "doubtful":
            raise Refused(f"Already {current}, nothing changed")

        if action == "accept":
            if model_weight is None:
                raise Refused("Nothing to accept: the model couldn't read this photo. "
                              "Type the right weight and use Correct.")
            status, corrected = "accepted", None
        elif action == "correct":
            if not TYPED_WEIGHT.fullmatch(typed):
                raise Refused(f"Not a weight: {typed!r}. Type it like 107.9")
            corrected = Decimal(typed.replace(",", "."))
            if not check.MIN_KG <= corrected <= check.MAX_KG:
                raise Refused(f"{corrected} kg is outside {check.MIN_KG}-{check.MAX_KG} kg")
            status = "accepted"
        elif action == "reject":
            status, corrected = "rejected", None
        else:
            abort(400)

        conn.execute(
            """
            update readings
            set status = %s, corrected_kg = %s, review_note = %s, reviewed_at = now()
            where asset_id = %s
            """,
            (status, corrected, note, asset_id),
        )
        conn.commit()
    log.info("%s %s -> %s%s%s", asset_id, action, status,
             f", {corrected} kg" if corrected is not None else "", f", note: {note}" if note else "")
    return {"accept": "Accepted", "correct": f"Corrected to {corrected} kg",
            "reject": "Rejected"}[action]


@app.post("/r/<asset_id>")
def decide(asset_id: str):
    asset_id = valid_id(asset_id)
    try:
        done = apply_decision(
            asset_id,
            request.form.get("action", ""),
            (request.form.get("corrected_kg") or "").strip(),
            (request.form.get("note") or "").strip()[:500] or None,
        )
    except Refused as refused:
        return back(asset_id, str(refused))
    return back(asset_id, done)


# For the notification buttons: POST /api/readings/<id>  {"action": "accept" | "reject"}
# with "Authorization: Bearer <REVIEW_API_TOKEN>". Only changes readings that are still
# doubtful, so an old notification can't undo a decision made on the page.
@app.post("/api/readings/<asset_id>")
def api_decide(asset_id: str):
    given = request.headers.get("Authorization", "").removeprefix("Bearer ")
    if not API_TOKEN or not hmac.compare_digest(given.encode(), API_TOKEN.encode()):
        abort(401)
    body = request.get_json(silent=True) or {}
    action = body.get("action")
    if action not in ("accept", "reject"):
        abort(400)
    note = (str(body.get("note") or "").strip()[:500]) or None
    try:
        done = apply_decision(valid_id(asset_id), action, "", note, only_if_doubtful=True)
    except Refused as refused:
        return {"ok": False, "message": str(refused)}, 409
    return {"ok": True, "message": done}


def back(asset_id: str, message: str):
    if request.form.get("from") == "single":
        return redirect(url_for("one", asset_id=asset_id, message=message))
    return redirect(url_for("index", message=message))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    log.info("review page on http://0.0.0.0:%d", PORT)
    serve(app, host="0.0.0.0", port=PORT)
