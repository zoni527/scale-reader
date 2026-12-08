"""Step 2: find new scale photos in Immich and queue them as 'pending' readings.

Safe to run any number of times: a photo already in the table is left alone.
Run directly to try it: uv run discover.py
"""

import os
from datetime import date, datetime

import psycopg

import db
import immich

# Optional cut-off, as a local date: photos taken before it are ignored.
# For starting real tracking without the spike's test photos.
_start = os.environ.get("TRACKING_START")
TRACKING_START = (
    datetime.combine(date.fromisoformat(_start), datetime.min.time(), immich.HOME_ZONE)
    if _start else None
)


# Is this photo of the scale? Now: yes, always, because the phone only backs up
# the Weight album. Later (when Immich backs up everything) this is the one place
# to change: check the album, or Immich's smart search (docs/development-log.md step 3).
def is_scale_photo(asset: dict) -> bool:
    return True


# Adds every new scale photo as a pending row. Returns the ids of the new ones.
def discover(conn: psycopg.Connection) -> list[str]:
    new = []
    for asset in immich.list_timeline_images():
        if not is_scale_photo(asset):
            continue
        taken = immich.taken_at_utc(asset)
        if TRACKING_START and taken < TRACKING_START:
            continue
        # "on conflict do nothing": already known photos are skipped by the
        # database itself, and "returning" only gives back rows that were added
        row = conn.execute(
            """
            insert into readings (asset_id, taken_at)
            values (%s, %s)
            on conflict (asset_id) do nothing
            returning asset_id
            """,
            (asset["id"], taken),
        ).fetchone()
        if row:
            new.append(asset["id"])
    conn.commit()
    return new


if __name__ == "__main__":
    with db.connect() as conn:
        db.init_schema(conn)
        new = discover(conn)
        print(f"Queued {len(new)} new photos"
              + (f" (taken since {TRACKING_START:%Y-%m-%d})" if TRACKING_START else ""))
        counts = conn.execute(
            "select status, count(*), min(taken_at), max(taken_at)"
            " from readings group by status order by status"
        ).fetchall()
        for status, count, first, last in counts:
            print(f"  {status:9} {count:3}  {first:%Y-%m-%d %H:%M} … {last:%Y-%m-%d %H:%M} UTC")
