"""Step 9: phone notification for each doubtful reading, through Home Assistant.

The notification shows the photo, what was read and why it was flagged, with
buttons: Accept / Reject (handled by an HA automation that calls the review
page's API) and Review (opens the review page). Sent once per reading, and
removed from the phone once the reading is decided, wherever that happened.

Skipped entirely when HA_URL / HA_TOKEN aren't set.
Run directly to try it: uv run notify.py
"""

import logging
import os

import psycopg
import requests

import db
import immich

HA_URL = os.environ.get("HA_URL", "").rstrip("/")
HA_TOKEN = os.environ.get("HA_TOKEN", "")
# HA's notify service for the phone, e.g. mobile_app_pixel_8 (Developer tools → Actions)
HA_NOTIFY_SERVICE = os.environ.get("HA_NOTIFY_SERVICE", "")
# Where the phone opens the review page and loads the photo (it's on the tailnet).
# compose.yml sets it from PUBLIC_HOST.
REVIEW_PUBLIC_URL = os.environ.get("REVIEW_PUBLIC_URL", "").rstrip("/")

log = logging.getLogger("worker.notify")


def enabled() -> bool:
    return bool(HA_URL and HA_TOKEN and HA_NOTIFY_SERVICE and REVIEW_PUBLIC_URL)


# The notification for one reading. Action ids carry the decision and the photo:
# the HA automation splits WEIGHT_ACCEPT_<asset id> back into its parts.
def message(asset_id: str, taken_at, weight, reason: str | None) -> dict:
    local = taken_at.astimezone(immich.HOME_ZONE)
    read = f"{weight} kg" if weight is not None else "unreadable"
    actions = []
    if weight is not None:  # nothing to accept when the model couldn't read it
        actions.append({"action": f"WEIGHT_ACCEPT_{asset_id}", "title": f"Accept {weight}"})
    actions += [
        {"action": f"WEIGHT_REJECT_{asset_id}", "title": "Reject"},
        {"action": "URI", "title": "Review", "uri": f"{REVIEW_PUBLIC_URL}/r/{asset_id}"},
    ]
    return {
        "title": f"Weight {read} needs a look",
        "message": f"{local:%a %H:%M}: {reason or 'doubtful'}",
        "data": {
            "image": f"{REVIEW_PUBLIC_URL}/photo/{asset_id}",
            "clickAction": f"{REVIEW_PUBLIC_URL}/r/{asset_id}",  # tapping the notification itself
            "tag": f"weight-{asset_id}",  # lets the automation clear it after a button press
            "channel": "Weight",  # own channel: its sound/importance can be set on the phone
            "actions": actions,
        },
    }


def send(payload: dict) -> None:
    response = requests.post(
        f"{HA_URL}/api/services/notify/{HA_NOTIFY_SERVICE}",
        headers={"Authorization": f"Bearer {HA_TOKEN}"},
        json=payload,
        timeout=15,
    )
    response.raise_for_status()


# Notifies about every doubtful reading not notified yet. Returns how many were sent.
# A failure (HA down) leaves notified_at empty, so the next round tries again.
def notify_doubtful(conn: psycopg.Connection) -> int:
    if not enabled():
        return 0
    todo = conn.execute(
        """
        select asset_id::text, taken_at, weight_kg, reason from readings
        where status = 'doubtful' and notified_at is null
        order by taken_at
        """
    ).fetchall()
    sent = 0
    for asset_id, taken_at, weight, reason in todo:
        try:
            send(message(asset_id, taken_at, weight, reason))
        except requests.RequestException as error:
            log.warning("notification for %s failed, will retry: %s", asset_id, error)
            break  # HA is probably down: don't hammer it, try again next round
        conn.execute("update readings set notified_at = now() where asset_id = %s", (asset_id,))
        conn.commit()
        sent += 1
    return sent


# Removes the notification of every reading that was notified and is no longer
# doubtful: decided on the review page, or by a button (then HA has already cleared
# it, and clearing again does nothing). Returns how many were cleared.
def clear_decided(conn: psycopg.Connection) -> int:
    if not enabled():
        return 0
    todo = conn.execute(
        """
        select asset_id::text from readings
        where notified_at is not null and notification_cleared_at is null
          and status <> 'doubtful'
        """
    ).fetchall()
    cleared = 0
    for (asset_id,) in todo:
        try:
            # The tag matches the one the notification was sent with
            send({"message": "clear_notification", "data": {"tag": f"weight-{asset_id}"}})
        except requests.RequestException as error:
            log.warning("clearing notification for %s failed, will retry: %s", asset_id, error)
            break
        conn.execute(
            "update readings set notification_cleared_at = now() where asset_id = %s", (asset_id,))
        conn.commit()
        cleared += 1
    return cleared


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with db.connect() as conn:
        db.init_schema(conn)
        print(f"Sent {notify_doubtful(conn)} notifications via {HA_URL} ({HA_NOTIFY_SERVICE})")
        print(f"Cleared {clear_decided(conn)} notifications of decided readings")
