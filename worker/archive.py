"""Step 5a: archive photos in Immich once their reading is settled.

Accepted and rejected photos are archived. Doubtful ones stay on the timeline on
purpose: the timeline is then the list of photos that need a look. Once a doubtful
reading is accepted, corrected or rejected, the next run archives it.

Run directly to try it: uv run archive.py
"""

import psycopg

import db
import immich


# Returns how many photos were archived
def archive_settled(conn: psycopg.Connection) -> int:
    ids = [
        asset_id for (asset_id,) in conn.execute(
            """
            select asset_id::text from readings
            where status in ('accepted', 'rejected') and archived_at is null
            order by taken_at
            """
        ).fetchall()
    ]
    if not ids:
        return 0
    # One request for all of them; if Immich refuses, nothing is marked and the
    # next run simply tries again
    immich.archive(ids)
    conn.execute(
        "update readings set archived_at = now() where asset_id = any(%s::uuid[])",
        (ids,),
    )
    conn.commit()
    return len(ids)


if __name__ == "__main__":
    with db.connect() as conn:
        db.init_schema(conn)
        print(f"Archived {archive_settled(conn)} photos in Immich")
