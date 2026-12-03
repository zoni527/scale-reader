"""Stage 1: check that gpu-host can talk to Immich with the API key.

Run: uv run check_immich.py
"""

import os
import sys

import requests
from dotenv import load_dotenv

load_dotenv()  # reads .env in the current folder into os.environ

IMMICH_URL = os.environ.get("IMMICH_URL", "").rstrip("/")
API_KEY = os.environ.get("IMMICH_API_KEY", "")

if not IMMICH_URL or not API_KEY:
    sys.exit("Set IMMICH_URL and IMMICH_API_KEY in .env first (see .env.example).")

# Every authenticated request sends the key in this header
session = requests.Session()
session.headers.update({"x-api-key": API_KEY, "Accept": "application/json"})


def get(path: str) -> dict:
    response = session.get(f"{IMMICH_URL}/api{path}", timeout=10)
    response.raise_for_status()
    return response.json()


# 1. Is the server reachable at all? (no key needed)
print("1. ping:", get("/server/ping"))

# 2. Which Immich version is running?
version = get("/server/version")
print(f"2. server version: v{version['major']}.{version['minor']}.{version['patch']}")

# 3. Does the key work and see photos? Ask for the newest assets.
response = session.post(
    f"{IMMICH_URL}/api/search/metadata",
    json={"size": 5, "order": "desc"},
    timeout=10,
)
if response.status_code in (401, 403):
    sys.exit(f"3. key rejected ({response.status_code}): {response.text}")
response.raise_for_status()
assets = response.json()["assets"]

print(f"3. key works, newest {len(assets['items'])} assets:")
for asset in assets["items"]:
    print(f"   {asset['localDateTime']}  {asset['originalFileName']}  id={asset['id']}")
