"""Step 8: review page. Accept, reject or correct readings by hand.

    /              doubtful readings (with photos), then recent readings
    /r/<asset_id>  one reading, e.g. linked from Grafana's "Needs a look" table
    /photo/<id>    the photo, fetched from Immich (the browser never needs Immich's key)

Logs in to Postgres as 'reviewer', which may only change status, corrected_kg,
review_note and reviewed_at (see db.ROLES). The worker archives the photo in
Immich on its next round once a reading is accepted or rejected.

Run: uv run review.py   (http://localhost:8080)
"""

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


# A form on another website could make your browser post here while you're on the
# tailnet. Browsers say where a form came from (Origin), so only same-site posts count.
@app.before_request
def same_site_posts_only():
    if request.method == "POST":
        origin = request.headers.get("Origin") or request.headers.get("Referer") or ""
        if urlsplit(origin).netloc != request.host:
            abort(403)


@app.post("/r/<asset_id>")
def decide(asset_id: str):
    asset_id = valid_id(asset_id)
    action = request.form.get("action")
    note = (request.form.get("note") or "").strip()[:500] or None
    typed = (request.form.get("corrected_kg") or "").strip()

    with connect() as conn:
        row = conn.execute("select weight_kg from readings where asset_id = %s", (asset_id,)).fetchone()
        if row is None:
            abort(404)
        model_weight = row[0]

        if action == "accept":
            if model_weight is None:
                return back(asset_id, "Nothing to accept: the model couldn't read this photo. "
                                      "Type the right weight and use Correct.")
            status, corrected = "accepted", None
        elif action == "correct":
            if not TYPED_WEIGHT.fullmatch(typed):
                return back(asset_id, f"Not a weight: {typed!r}. Type it like 107.9")
            corrected = Decimal(typed.replace(",", "."))
            if not check.MIN_KG <= corrected <= check.MAX_KG:
                return back(asset_id, f"{corrected} kg is outside {check.MIN_KG}-{check.MAX_KG} kg")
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

    done = {"accept": "Accepted", "correct": f"Corrected to {corrected} kg",
            "reject": "Rejected"}[action]
    # Back to where the form was: the list, or the single reading
    if request.form.get("from") == "single":
        return redirect(url_for("one", asset_id=asset_id, message=done))
    return redirect(url_for("index", message=done))


def back(asset_id: str, message: str):
    if request.form.get("from") == "single":
        return redirect(url_for("one", asset_id=asset_id, message=message))
    return redirect(url_for("index", message=message))


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s",
                        datefmt="%Y-%m-%d %H:%M:%S")
    log.info("review page on http://0.0.0.0:%d", PORT)
    serve(app, host="0.0.0.0", port=PORT)
