"""The weight worker: runs steps 2-5 in a loop, forever.

    discover  new Immich photos -> 'pending' rows       (discover.py)
    read      pending photos -> weight, via gpu-host    (read.py)
    check     read photos -> 'accepted' / 'doubtful'    (check.py)
    archive   settled photos -> Immich archive          (archive.py)
    notify    doubtful readings -> phone, via HA        (notify.py)
              decided readings -> notification removed

Each round is safe to repeat and to interrupt: everything it has done is in the
database, so a restart carries on where it stopped.

Run: uv run worker.py            (loop)
     uv run worker.py --once     (one round, then exit)
"""

import logging
import os
import signal
import sys
import time

import psycopg
import requests

import archive
import check
import db
import discover
import notify
import read

# Minutes between rounds. A round with nothing to do takes about a second.
POLL_MINUTES = float(os.environ.get("POLL_MINUTES", "10"))

log = logging.getLogger("worker")


def one_round() -> None:
    # A fresh connection per round: survives a database restart between rounds
    with db.connect() as conn:
        new = discover.discover(conn)
        done = read.read_pending(conn)
        checked = check.check_read(conn)
        archived = archive.archive_settled(conn)
        notified = notify.notify_doubtful(conn)
        cleared = notify.clear_decided(conn)
        pending = conn.execute(
            "select count(*) from readings where status = 'pending'"
        ).fetchone()[0]
    if new or done or checked or archived or notified or cleared:
        log.info("new %d, read %d, checked %d, archived %d, notified %d, cleared %d,"
                 " still pending %d", len(new), done, checked, archived, notified, cleared, pending)


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    # Docker stops a container with SIGTERM. Python started as the container's
    # first process ignores it unless told otherwise, and Docker would then wait
    # 10 s and kill it hard. Exit cleanly instead.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))

    with db.connect() as conn:
        db.init_schema(conn)

    once = "--once" in sys.argv
    log.info("started, model %s at %s, every %g min", read.MODEL, read.OLLAMA_URL, POLL_MINUTES)
    while True:
        try:
            one_round()
        except (requests.RequestException, psycopg.OperationalError) as error:
            # Immich or the database is down (restart, backup, network). Not a
            # bug: log one line and try again next round.
            log.warning("round skipped: %s: %s", type(error).__name__, error)
        except Exception:
            # Anything else is a bug: log it in full, but keep the worker alive
            log.exception("round failed")
        if once:
            break
        time.sleep(POLL_MINUTES * 60)


if __name__ == "__main__":
    main()
