"""Database connection and schema.

Run directly to create the tables and check the connection: uv run db.py
"""

import os
import sys
from pathlib import Path

import psycopg
from psycopg import sql
from dotenv import load_dotenv

load_dotenv()  # reads .env in the current folder into os.environ

SCHEMA = Path(__file__).parent / "schema.sql"


# Connects as the worker's own user by default. The review page passes its
# narrower user instead (see ROLES below). Defaults fit compose.yml on the same machine.
def connect(user: str = "weight", password_env: str = "POSTGRES_PASSWORD") -> psycopg.Connection:
    password = os.environ.get(password_env)
    if not password:
        sys.exit(f"Set {password_env} in .env first (see .env.example).")
    return psycopg.connect(
        host=os.environ.get("POSTGRES_HOST", "localhost"),
        port=os.environ.get("POSTGRES_PORT", "5432"),
        dbname="weight",
        user=user,
        password=password,
    )


# Runs schema.sql. Everything in it is "if not exists", so this is safe on every start.
def init_schema(conn: psycopg.Connection) -> None:
    with conn.transaction():  # all of it or none of it
        conn.execute(SCHEMA.read_text())
        for role, (password_env, grants) in ROLES.items():
            ensure_role(conn, role, os.environ.get(password_env), grants)


# Other database users, each allowed only what it needs. Created by the worker
# on start; a role whose password isn't in .env is skipped.
ROLES = {
    # Grafana only reads. A dashboard query can then never change or delete
    # readings, whatever is typed into it.
    "grafana": ("GRAFANA_DB_PASSWORD", [
        "grant select on readings to grafana",
    ]),
    # The review page reads, and may change only the columns a human decides on.
    # It can't touch what the model read, when the photo was taken, or delete rows.
    "reviewer": ("REVIEW_DB_PASSWORD", [
        "grant select on readings to reviewer",
        "grant update (status, corrected_kg, review_note, reviewed_at) on readings to reviewer",
    ]),
}


def ensure_role(conn: psycopg.Connection, role: str, password: str | None, grants: list[str]) -> None:
    if not password:
        return
    name = sql.Identifier(role)
    exists = conn.execute("select 1 from pg_roles where rolname = %s", (role,)).fetchone()
    if not exists:
        conn.execute(sql.SQL("create role {} login").format(name))
    # Set on every start, so changing it in .env and restarting is enough.
    # A password can't be a normal query parameter here, so it's quoted safely instead
    conn.execute(sql.SQL("alter role {} with login password {}").format(name, sql.Literal(password)))
    for grant in grants:
        conn.execute(grant)


if __name__ == "__main__":
    with connect() as conn:
        version = conn.execute("show server_version").fetchone()[0]
        print(f"Connected to Postgres {version}")
        init_schema(conn)
        columns = conn.execute(
            """
            select column_name, data_type
            from information_schema.columns
            where table_name = 'readings'
            order by ordinal_position
            """
        ).fetchall()
        rows = conn.execute("select count(*) from readings").fetchone()[0]
        print(f"Table readings ready ({rows} rows):")
        for name, data_type in columns:
            print(f"  {name:14} {data_type}")
