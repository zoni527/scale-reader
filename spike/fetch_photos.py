"""Stage 2: build the test set (photos + true weights) in data/.

    data/originals/<asset_id>.jpg  exact file from Immich
    data/upright/<asset_id>.jpg    rotated the right way up, for the backends
    data/truth.csv                 asset id, UTC time and true weight per photo

Safe to rerun: only new photos are downloaded, truth.csv is rewritten each time.
Run: uv run fetch_photos.py
"""

import csv
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import requests
from dotenv import load_dotenv
from PIL import Image, ImageOps

load_dotenv()  # reads .env in the current folder into os.environ

IMMICH_URL = os.environ.get("IMMICH_URL", "").rstrip("/")
API_KEY = os.environ.get("IMMICH_API_KEY", "")

if not IMMICH_URL or not API_KEY:
    sys.exit("Set IMMICH_URL and IMMICH_API_KEY in .env first (see .env.example).")

session = requests.Session()
session.headers.update({"x-api-key": API_KEY, "Accept": "application/json"})

DATA_DIR = Path(__file__).parent / "data"  # git-ignored: health data
ORIGINALS_DIR = DATA_DIR / "originals"
UPRIGHT_DIR = DATA_DIR / "upright"
TRUTH_CSV = DATA_DIR / "truth.csv"

# Where the scale is. Used for photos whose EXIF has no timezone (all of them,
# with Open Camera on the phone)
HOME_ZONE = ZoneInfo("Europe/Helsinki")


# Step 1: list every image asset, with EXIF (that's where the description lives).
# Immich returns search results in pages; nextPage is None on the last one.
def list_assets() -> list[dict]:
    assets = []
    page = 1
    while page:
        response = session.post(
            f"{IMMICH_URL}/api/search/metadata",
            json={"type": "IMAGE", "withExif": True, "size": 100, "page": page},
            timeout=10,
        )
        response.raise_for_status()
        result = response.json()["assets"]
        assets.extend(result["items"])
        page = result["nextPage"]  # a string like "2", or None
    return assets


# A description of "???" marks a photo whose display shows no number (blank,
# off, unreadable) on purpose: the right answer for a backend is "unreadable"
NO_NUMBER = "???"


# Step 2: the true weight is typed into each photo's description in Immich.
# Returns (weight, None) on success, (NO_NUMBER, None) for a "???" photo,
# or (None, reason) so the photo can be flagged.
def parse_weight(description: str | None) -> tuple[float | str | None, str | None]:
    text = (description or "").strip()
    if not text:
        return None, "no description"
    if text == NO_NUMBER:
        return NO_NUMBER, None
    text = text.removesuffix("kg").strip().replace(",", ".")  # "107,9 kg" -> "107.9"
    try:
        weight = float(text)
    except ValueError:
        return None, f"not a number: {description!r}"
    if not 20 <= weight <= 300:  # catches typos like "1069"
        return None, f"out of range: {weight}"
    return weight, None


# Step 3: download the original file, exactly as the phone uploaded it.
# Named by asset id (unique and stable), keeping the original extension.
# Returns the file's path, and True if it downloaded / False if it was already there.
def download_original(asset: dict) -> tuple[Path, bool]:
    suffix = Path(asset["originalFileName"]).suffix.lower()  # ".jpg"
    target = ORIGINALS_DIR / f"{asset['id']}{suffix}"
    if target.exists():
        return target, False

    # Write to a .part file first and rename at the end, so an interrupted
    # download never leaves a half file that a rerun would wrongly skip.
    partial = target.with_name(target.name + ".part")
    with session.get(
        f"{IMMICH_URL}/api/assets/{asset['id']}/original", stream=True, timeout=30
    ) as response:
        response.raise_for_status()
        with partial.open("wb") as file:
            for chunk in response.iter_content(chunk_size=1 << 20):  # 1 MiB at a time
                file.write(chunk)
    partial.rename(target)
    return target, True


# Step 4: make an upright copy for the backends.
# The phone stores the pixels sideways and adds an EXIF "orientation" tag that
# tells viewers how to rotate them. Vision models and ssocr read the raw pixels
# and ignore the tag, so here the rotation is done for real.
# Returns True if it made a copy, False if the copy was already there.
def make_upright(original: Path) -> bool:
    target = UPRIGHT_DIR / f"{original.stem}.jpg"
    if target.exists():
        return False

    with Image.open(original) as image:
        # Rotates/flips the pixels as the tag says, and drops the tag from the
        # result, so nothing can rotate the copy a second time
        upright = ImageOps.exif_transpose(image)
        # Same .part trick as the download; format must be given because
        # Pillow can't guess it from the ".part" extension
        partial = target.with_name(target.name + ".part")
        upright.save(partial, format="JPEG", quality=95)
    partial.rename(target)
    return True


# Step 5: when was the photo taken, in real UTC?
# Immich's localDateTime is the wall-clock time on the phone, but ends in a
# misleading "Z". Drop the Z, say which zone that wall-clock time was in, and
# let zoneinfo convert (it knows when summer time starts and ends).
def taken_at_utc(asset: dict) -> datetime:
    wall_clock = datetime.fromisoformat(asset["localDateTime"].removesuffix("Z"))
    exif_zone = (asset.get("exifInfo") or {}).get("timeZone")
    zone = ZoneInfo(exif_zone) if exif_zone else HOME_ZONE
    return wall_clock.replace(tzinfo=zone).astimezone(UTC)


# Check for step 5: fileModifiedAt is the file's time on the phone, in real UTC.
# It is only trustworthy while files are never edited, which is why it isn't
# the main source, but for these test photos the two should agree.
def seconds_off(asset: dict, taken: datetime) -> float:
    modified = datetime.fromisoformat(asset["fileModifiedAt"])  # ends in Z = real UTC here
    return (taken - modified).total_seconds()


# Step 6: write the answer key that stages 3-6 read instead of asking Immich.
# Rewritten whole on every run: Immich (the descriptions) is the source of
# truth, so fixing a description there and rerunning updates the CSV.
def write_truth(rows: list[dict]) -> None:
    rows = sorted(rows, key=lambda row: row["taken_at_utc"])  # oldest first
    partial = TRUTH_CSV.with_name(TRUTH_CSV.name + ".part")
    with partial.open("w", newline="") as file:  # newline="": the csv module handles line endings
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    partial.rename(TRUTH_CSV)


ORIGINALS_DIR.mkdir(parents=True, exist_ok=True)
UPRIGHT_DIR.mkdir(parents=True, exist_ok=True)

assets = list_assets()
print(f"Found {len(assets)} image assets")

rows = []
flagged = []
downloaded = 0
uprighted = 0
for asset in assets:
    exif = asset.get("exifInfo") or {}
    weight, problem = parse_weight(exif.get("description"))
    if problem:
        flagged.append((asset["originalFileName"], problem))
    original, was_downloaded = download_original(asset)
    downloaded += was_downloaded  # True counts as 1, False as 0
    uprighted += make_upright(original)
    taken = taken_at_utc(asset)
    rows.append({
        "asset_id": asset["id"],
        "file_name": asset["originalFileName"],
        "taken_at_utc": taken.strftime("%Y-%m-%dT%H:%M:%SZ"),  # sorts correctly as text
        # blank = flagged, not scored; "???" = no number, backend should say unreadable
        "true_weight": "" if weight is None else weight,
        "upright": UPRIGHT_DIR.joinpath(f"{original.stem}.jpg").relative_to(DATA_DIR),
    })
    off = seconds_off(asset, taken)
    print(
        f"  {asset['originalFileName']:28}  {weight if weight is not None else '-':>6}"
        f"  local {asset['localDateTime'][:19]}  utc {taken:%Y-%m-%d %H:%M:%S}"
        f"  check {off:+.1f}s  {problem or ''}"
    )

print(f"\nDownloaded {downloaded} new originals to {ORIGINALS_DIR}")
print(f"Made {uprighted} new upright copies in {UPRIGHT_DIR}")
if rows:
    write_truth(rows)
    print(f"Wrote {len(rows)} rows to {TRUTH_CSV}")
no_number = sum(row["true_weight"] == NO_NUMBER for row in rows)
print(
    f"{len(assets) - len(flagged) - no_number} with a true weight,"
    f" {no_number} with no number ({NO_NUMBER}), {len(flagged)} flagged"
)
for name, problem in flagged:
    print(f"  FIX IN IMMICH: {name}: {problem}")
