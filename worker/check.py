"""Step 4: plausibility check. Read photos become 'accepted' or 'doubtful'.

Rules from docs/development-log.md step 5. Each read photo is compared with the accepted readings
taken before it, so photos are checked strictly in the order they were taken.

Run directly to try it: uv run check.py
"""

import os
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from statistics import median

import psycopg

import db
import immich


# Tunable, in .env if needed (docs/development-log.md: tune after a month of real data).
# Decimal, not float: weights are stored as exact one-decimal numbers, and with
# floats 107.2 - 106.9 is 0.30000000000001, which would fail a "within 0.3" rule.
def setting(name: str, default: str) -> Decimal:
    return Decimal(os.environ.get(name, default))


MIN_KG = setting("CHECK_MIN_KG", "40")
MAX_KG = setting("CHECK_MAX_KG", "200")
A_KG = setting("CHECK_A_KG", "2.0")  # daily fluctuation: water, food, time of day
B_KG_PER_DAY = setting("CHECK_B_KG_PER_DAY", "0.25")  # real change, ~1.75 kg a week
CAP_KG = setting("CHECK_CAP_KG", "10")  # above this, always ask
WEIGH_IN_KG = setting("CHECK_WEIGH_IN_KG", "0.3")  # photos of one weigh-in must agree
WEIGH_IN = timedelta(minutes=10)
REFERENCE_WINDOW = timedelta(days=7)


@dataclass
class Accepted:
    taken_at: datetime
    weight: Decimal


def allowed_change(days: Decimal) -> Decimal:
    return min(A_KG + B_KG_PER_DAY * days, CAP_KG)


def days_between(earlier: datetime, later: datetime) -> Decimal:
    # Dividing one timedelta by another gives a plain number: here, days (with fractions)
    return Decimal((later - earlier) / timedelta(days=1))


# The decision for one reading. `history` = accepted readings taken before it,
# oldest first. Returns (status, reason); reason is None when accepted.
# No database here, so this is easy to test on its own.
def judge(weight: Decimal | None, taken_at: datetime, history: list[Accepted]) -> tuple[str, str | None]:
    if weight is None:
        return "doubtful", "unreadable"
    if not MIN_KG <= weight <= MAX_KG:
        return "doubtful", f"{weight} kg is outside {MIN_KG}-{MAX_KG} kg"
    if not history:
        return "accepted", None  # the very first reading: only the range applies

    problems = []

    # Same weigh-in: accepted photos from the 10 minutes before must agree
    same_weigh_in = [h for h in history if taken_at - h.taken_at <= WEIGH_IN]
    if same_weigh_in:
        furthest = max(same_weigh_in, key=lambda h: abs(weight - h.weight))
        if abs(weight - furthest.weight) > WEIGH_IN_KG:
            problems.append(
                f"{weight - furthest.weight:+} kg from {furthest.weight} a few minutes"
                f" earlier, allowed ±{WEIGH_IN_KG}"
            )

    # Change since the reference: median of the last 7 days, Δt from the newest of
    # them. Nothing in 7 days: the last accepted reading, Δt from it.
    recent = [h for h in history if taken_at - h.taken_at <= REFERENCE_WINDOW] or history[-1:]
    reference = Decimal(median(h.weight for h in recent))
    allowed = allowed_change(days_between(recent[-1].taken_at, taken_at))
    if abs(weight - reference) > allowed:
        problems.append(f"{weight - reference:+.1f} kg from reference {reference:.1f},"
                        f" allowed ±{allowed:.1f}")

    if problems:
        return "doubtful", "; ".join(problems)
    return "accepted", None


# Checks every read-but-unchecked photo, oldest first. Stops before the oldest
# photo that isn't read yet: a later photo can't be judged while an earlier one
# might still become part of its reference. Returns how many were checked.
def check_read(conn: psycopg.Connection) -> int:
    todo = conn.execute(
        """
        select asset_id, taken_at, weight_kg from readings
        where status = 'pending' and read_at is not null
          and taken_at < coalesce(
              (select min(taken_at) from readings where status = 'pending' and read_at is null),
              'infinity')
        order by taken_at
        """
    ).fetchall()

    for asset_id, taken_at, weight in todo:
        # Corrected values count over the model's, both in the reference and the graph
        history = [
            Accepted(t, w) for t, w in conn.execute(
                """
                select taken_at, coalesce(corrected_kg, weight_kg) from readings
                where status = 'accepted' and taken_at < %s
                order by taken_at
                """,
                (taken_at,),
            ).fetchall()
        ]
        status, reason = judge(weight, taken_at, history)
        conn.execute(
            "update readings set status = %s, reason = %s where asset_id = %s",
            (status, reason, asset_id),
        )
        conn.commit()
    return len(todo)


if __name__ == "__main__":
    with db.connect() as conn:
        db.init_schema(conn)
        print(f"Checked {check_read(conn)} photos")
        for taken_at, weight, status, reason in conn.execute(
            "select taken_at, weight_kg, status, reason from readings order by taken_at"
        ).fetchall():
            local = taken_at.astimezone(immich.HOME_ZONE)
            print(f"  {local:%m-%d %H:%M:%S}  {weight if weight is not None else '-':>6}"
                  f"  {status:9} {reason or ''}")
