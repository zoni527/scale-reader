"""Talking to Immich: list photos, and work out when each was taken."""

import os
import sys
from collections.abc import Iterator
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv

load_dotenv()

IMMICH_URL = os.environ.get("IMMICH_URL", "").rstrip("/")
API_KEY = os.environ.get("IMMICH_API_KEY", "")

if not IMMICH_URL or not API_KEY:
    sys.exit("Set IMMICH_URL and IMMICH_API_KEY in .env first (see .env.example).")

session = requests.Session()
session.headers.update({"x-api-key": API_KEY, "Accept": "application/json"})

# Where the scale is (HOME_TIMEZONE in .env; in the containers also TZ). Used for
# photos whose EXIF has no timezone (all of them, with Open Camera on the phone)
HOME_ZONE = ZoneInfo(os.environ.get("HOME_TIMEZONE") or os.environ.get("TZ") or "UTC")


# Every image still on the timeline, page by page.
# Archived photos are left out on purpose: the worker archives a photo once it's
# read (step 5), so the timeline only holds photos that still need something.
def list_timeline_images() -> Iterator[dict]:
    page = 1
    while page:
        response = session.post(
            f"{IMMICH_URL}/api/search/metadata",
            json={
                "type": "IMAGE",
                "visibility": "timeline",
                "withExif": True,
                "size": 100,
                "page": page,
            },
            timeout=30,
        )
        response.raise_for_status()
        result = response.json()["assets"]
        yield from result["items"]
        page = result["nextPage"]  # a string like "2", or None on the last page


# The photo exactly as the phone uploaded it (a few MB)
def download_original(asset_id: str) -> bytes:
    response = session.get(f"{IMMICH_URL}/api/assets/{asset_id}/original", timeout=60)
    response.raise_for_status()
    return response.content


# Immich's preview image (JPEG, ~1440 px, already turned the right way up), for the
# review page. Needs the asset.view permission on the API key.
def preview(asset_id: str) -> bytes:
    response = session.get(
        f"{IMMICH_URL}/api/assets/{asset_id}/thumbnail", params={"size": "preview"}, timeout=30
    )
    response.raise_for_status()
    return response.content


# Moves photos to Immich's archive: hidden from the timeline, still kept and
# searchable. Needs the asset.update permission on the API key.
def archive(asset_ids: list[str]) -> None:
    response = session.put(
        f"{IMMICH_URL}/api/assets",
        json={"ids": asset_ids, "visibility": "archive"},
        timeout=30,
    )
    response.raise_for_status()


# When the photo was taken, in real UTC (same as the spike, see docs/development-log.md step 4).
# Immich's localDateTime is the wall-clock time on the phone, but ends in a
# misleading "Z". Drop the Z, say which zone that wall-clock time was in, and
# let zoneinfo convert (it knows when summer time starts and ends).
def taken_at_utc(asset: dict) -> datetime:
    wall_clock = datetime.fromisoformat(asset["localDateTime"].removesuffix("Z"))
    exif_zone = (asset.get("exifInfo") or {}).get("timeZone")
    zone = ZoneInfo(exif_zone) if exif_zone else HOME_ZONE
    return wall_clock.replace(tzinfo=zone).astimezone(UTC)
