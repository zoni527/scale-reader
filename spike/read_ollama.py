"""Stage 3: read every test photo with the vision models on gpu-host's Ollama.

    reads   data/truth.csv, data/upright/*.jpg   (from fetch_photos.py)
    writes  data/ollama_results.csv              one row per (model, photo)

Safe to rerun: (model, photo) pairs already in the results are skipped, so new
photos only cost new requests. --fresh starts over (e.g. after changing the prompt).
Run: uv run read_ollama.py [--fresh] [model ...]
"""

import base64
import csv
import io
import os
import re
import sys
import time
from pathlib import Path

import requests
from dotenv import load_dotenv
from PIL import Image

load_dotenv()

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://gpu-host:11434").rstrip("/")
DEFAULT_MODELS = ["gemma4:26b", "gemma4:31b", "qwen3.8:27b"]

DATA_DIR = Path(__file__).parent / "data"
TRUTH_CSV = DATA_DIR / "truth.csv"
RESULTS_CSV = DATA_DIR / "ollama_results.csv"

# Downscaled before sending: qwen's image tokens grow with size (4x slower at
# full size in the smoke test), gemma4 uses a fixed size anyway
MAX_SIDE = 1024

PROMPT = (
    "This is a photo of a digital bathroom scale. Read the weight shown on its display, in kg. "
    "The display always shows one decimal, like 78.4. "
    "Answer with the number only. If the display shows no number or you cannot read it, "
    "answer NONE."
)

# The scale always shows one decimal (d=100g). Anything else, like "1079" for
# 107.9, counts as unreadable instead of being guessed at
WEIGHT_SHAPE = re.compile(r"\d{2,3}\.\d")
NO_NUMBER = "???"  # truth for a photo whose display shows no number


# Step 1: shrink the upright photo and encode it the way Ollama wants (base64 JPEG)
def encode_image(path: Path) -> str:
    with Image.open(path) as image:
        image.thumbnail((MAX_SIDE, MAX_SIDE))  # keeps the aspect ratio, only shrinks
        buffer = io.BytesIO()
        image.convert("RGB").save(buffer, format="JPEG", quality=90)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


# Step 2: one request, one photo. Returns the model's raw answer and the seconds it took.
# Generous timeout: the first request also loads the model (13-35 s in the smoke test)
def ask(model: str, image_b64: str) -> tuple[str, float]:
    start = time.monotonic()
    response = requests.post(
        f"{OLLAMA_URL}/api/generate",
        json={
            "model": model,
            "prompt": PROMPT,
            "images": [image_b64],
            "stream": False,
            # Thinking off: gemma4:26b once "thought" for 298 s on a blurry photo and
            # answered nothing; with think off it read it right (108.0) in seconds
            "think": False,
            # temperature 0: same photo, same answer. num_predict: an answer is ~6
            # tokens, so a model stuck in a loop is cut off instead of running for minutes
            "options": {"temperature": 0, "num_predict": 16},
            "keep_alive": "5m",
        },
        timeout=300,
    )
    response.raise_for_status()
    return response.json()["response"].strip(), time.monotonic() - start


# After a model's last photo: unload it, so the next model gets the whole GPU.
# (Two big models loaded at once made gemma4:31b spill to the CPU, 5x slower)
def unload(model: str) -> None:
    requests.post(f"{OLLAMA_URL}/api/generate", json={"model": model, "keep_alive": 0}, timeout=60)


# Step 3: turn the raw answer into a reading: "107.9", or "" for unreadable
def parse(raw: str) -> str:
    if raw.strip().upper().startswith("NONE"):
        return ""
    match = WEIGHT_SHAPE.fullmatch(raw.strip().removesuffix("kg").strip())
    return match.group() if match else ""


# Step 4: score a reading against the truth.
#   correct     right number, or unreadable for a ??? photo
#   wrong       a number, but not the right one (the dangerous case)
#   unreadable  no number for a photo that has one (safe: it waits for a fallback)
def verdict(reading: str, truth: str) -> str:
    if truth == NO_NUMBER:
        return "correct" if reading == "" else "wrong"
    if reading == "":
        return "unreadable"
    return "correct" if float(reading) == float(truth) else "wrong"


def load_results() -> list[dict]:
    if not RESULTS_CSV.exists():
        return []
    with RESULTS_CSV.open(newline="") as file:
        return list(csv.DictReader(file))


def save_results(rows: list[dict]) -> None:
    partial = RESULTS_CSV.with_name(RESULTS_CSV.name + ".part")
    with partial.open("w", newline="") as file:
        writer = csv.DictWriter(file, fieldnames=list(rows[0]))
        writer.writeheader()
        writer.writerows(rows)
    partial.rename(RESULTS_CSV)


args = sys.argv[1:]
fresh = "--fresh" in args
models = [arg for arg in args if arg != "--fresh"] or DEFAULT_MODELS

try:
    requests.get(f"{OLLAMA_URL}/api/version", timeout=5).raise_for_status()
except requests.RequestException as error:
    sys.exit(f"Ollama not reachable at {OLLAMA_URL}: {error}")

with TRUTH_CSV.open(newline="") as file:
    photos = [row for row in csv.DictReader(file) if row["true_weight"]]  # blank = flagged

results = [] if fresh else load_results()
done = {(row["model"], row["asset_id"]) for row in results}

# Model by model, so each model loads once instead of swapping on every photo
for model in models:
    todo = [photo for photo in photos if (model, photo["asset_id"]) not in done]
    print(f"\n{model}: {len(todo)} photos to read ({len(photos) - len(todo)} already done)")
    for photo in todo:
        raw, seconds = ask(model, encode_image(DATA_DIR / photo["upright"]))
        reading = parse(raw)
        result = verdict(reading, photo["true_weight"])
        results.append({
            "model": model,
            "asset_id": photo["asset_id"],
            "file_name": photo["file_name"],
            "true_weight": photo["true_weight"],
            "reading": reading,
            "verdict": result,
            "seconds": f"{seconds:.1f}",
            "raw": raw[:200],
        })
        save_results(results)  # after every photo, so an interrupted run loses nothing
        mark = "" if result == "correct" else f"  <-- {result.upper()}, raw {raw[:40]!r}"
        print(f"  {photo['file_name']:28} {photo['true_weight']:>6} -> {reading or '-':>6}"
              f"  {seconds:5.1f}s{mark}")
    if todo:
        unload(model)


# Summary over everything in the results file, not just this run
print(f"\n{'model':14} {'correct':>8} {'wrong':>6} {'unread':>7} {'median s':>9}")
for model in sorted({row["model"] for row in results}):
    rows = [row for row in results if row["model"] == model]
    counts = {name: sum(row["verdict"] == name for row in rows)
              for name in ("correct", "wrong", "unreadable")}
    # The first request includes loading the model, so it's left out of the timing
    times = sorted(float(row["seconds"]) for row in rows[1:]) or [0.0]
    print(f"{model:14} {counts['correct']:>5}/{len(rows):<2} {counts['wrong']:>6}"
          f" {counts['unreadable']:>7} {times[len(times) // 2]:>9.1f}")
