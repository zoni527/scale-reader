"""Step 3: read the weight in each pending photo with gemma4:26b on gpu-host.

Only fills in what the model said (weight_kg, model, raw_answer, read_at). The row
stays 'pending' until step 4 checks it: "pending + read_at set" = read, not checked.
If gpu-host is off, nothing happens and the photos simply wait for the next run.

Run directly to try it: uv run read.py
"""

import base64
import io
import logging
import os
import re

import psycopg
import requests
from PIL import Image, ImageOps

import db
import immich

OLLAMA_URL = os.environ.get("OLLAMA_URL", "http://gpu-host:11434").rstrip("/")
MODEL = os.environ.get("OLLAMA_MODEL", "gemma4:26b")

# After this many failed reads of the same photo, give up on it and let a human look
MAX_ATTEMPTS = 5

# Settings below are the ones the spike measured (docs/development-log.md, spike stage 3)
MAX_SIDE = 1024
PROMPT = (
    "This is a photo of a digital bathroom scale. Read the weight shown on its display, in kg. "
    "The display always shows one decimal, like 78.4. "
    "Answer with the number only. If the display shows no number or you cannot read it, "
    "answer NONE."
)
# The scale always shows one decimal (d=100g). Anything else is treated as unreadable
WEIGHT_SHAPE = re.compile(r"\d{2,3}\.\d")

log = logging.getLogger("worker.read")


class OllamaUnreachable(Exception):
    """gpu-host is off or Ollama isn't running: stop and try again next run."""


# Quick check before doing any work. Short timeout: when gpu-host is off, the
# answer is "no" within seconds instead of a long wait per photo.
def ollama_available() -> bool:
    try:
        requests.get(f"{OLLAMA_URL}/api/version", timeout=3).raise_for_status()
        return True
    except requests.RequestException:
        return False


# The phone's pixels are often stored sideways with an EXIF tag saying how to
# rotate them; the model ignores the tag, so rotate for real, then shrink.
def prepare_image(original: bytes) -> str:
    with Image.open(io.BytesIO(original)) as image:
        upright = ImageOps.exif_transpose(image)
        upright.thumbnail((MAX_SIDE, MAX_SIDE))  # keeps the aspect ratio, only shrinks
        buffer = io.BytesIO()
        upright.convert("RGB").save(buffer, format="JPEG", quality=90)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


# One photo, one request. Returns the model's answer as is.
def ask(image_b64: str) -> str:
    try:
        response = requests.post(
            f"{OLLAMA_URL}/api/generate",
            json={
                "model": MODEL,
                "prompt": PROMPT,
                "images": [image_b64],
                "stream": False,
                # Thinking off and a short answer limit: with thinking on, the
                # model once spent 298 s on a blurry photo and answered nothing
                "think": False,
                "options": {"temperature": 0, "num_predict": 16},
            },
            # Generous: the first request also loads the model (13-45 s in the spike)
            timeout=300,
        )
    except requests.ConnectionError as error:
        raise OllamaUnreachable(str(error)) from error
    response.raise_for_status()
    return response.json()["response"].strip()


# "107.9" -> 107.9; "NONE" or anything not shaped like a weight -> None (unreadable)
def parse(raw: str) -> float | None:
    text = raw.strip().removesuffix("kg").strip()
    return float(text) if WEIGHT_SHAPE.fullmatch(text) else None


# Reads every unread pending photo, oldest first. Returns how many were read.
def read_pending(conn: psycopg.Connection) -> int:
    todo = conn.execute(
        """
        select asset_id::text from readings
        where status = 'pending' and read_at is null
        order by taken_at
        """
    ).fetchall()
    if not todo:
        return 0  # nothing to read: don't bother gpu-host
    if not ollama_available():
        log.info("Ollama not reachable at %s, %d photos wait", OLLAMA_URL, len(todo))
        return 0

    done = 0
    for (asset_id,) in todo:
        try:
            raw = ask(prepare_image(immich.download_original(asset_id)))
        except OllamaUnreachable:
            # gpu-host went away mid-run (shut down, sleep): not this photo's fault,
            # so don't count it as an attempt. The rest waits for the next run.
            log.warning("Ollama went away, stopping; the rest stays pending")
            break
        except Exception as error:  # timeout, HTTP error, broken image, ...
            failed(conn, asset_id, error)
            continue
        conn.execute(
            """
            update readings
            set weight_kg = %s, model = %s, raw_answer = %s, read_at = now(), last_error = null
            where asset_id = %s
            """,
            (parse(raw), MODEL, raw, asset_id),
        )
        conn.commit()  # after every photo, so a crash loses at most one
        done += 1
    return done


# Counts a failed attempt. After MAX_ATTEMPTS the photo is marked doubtful, so one
# broken photo can't be retried forever.
def failed(conn: psycopg.Connection, asset_id: str, error: Exception) -> None:
    message = f"{type(error).__name__}: {error}"[:500]
    attempts = conn.execute(
        """
        update readings set attempts = attempts + 1, last_error = %s
        where asset_id = %s
        returning attempts
        """,
        (message, asset_id),
    ).fetchone()[0]
    if attempts >= MAX_ATTEMPTS:
        conn.execute(
            "update readings set status = 'doubtful', reason = %s where asset_id = %s",
            (f"could not be read after {attempts} attempts", asset_id),
        )
    conn.commit()
    log.warning("%s: attempt %d failed: %s", asset_id, attempts, message)


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    with db.connect() as conn:
        db.init_schema(conn)
        print(f"Read {read_pending(conn)} photos with {MODEL}")
        rows = conn.execute(
            """
            select taken_at, weight_kg, raw_answer from readings
            where read_at is not null order by taken_at
            """
        ).fetchall()
        for taken_at, weight, raw in rows:
            local = taken_at.astimezone(immich.HOME_ZONE)
            print(f"  {local:%Y-%m-%d %H:%M:%S}  {weight if weight is not None else '-':>6}"
                  f"  raw {raw!r}")
