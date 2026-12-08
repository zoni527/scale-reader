"""Database connection and schema.

Run directly to create the tables and check the connection: uv run db.py
"""

import os
import sys
from pathlib import Path

import psycopg
from dotenv import load_dotenv

load_dotenv()  # reads .env in the current folder into os.environ

SCHEMA = Path(__file__).parent / "schema.sql"


# One connection URL from the pieces in .env. Defaults fit compose.yml on the same machine.
def database_url() -> str:
    password = os.environ.get("POSTGRES_PASSWORD")
    if not password:
        sys.exit("Set POSTGRES_PASSWORD in .env first (see .env.example).")
    host = os.environ.get("POSTGRES_HOST", "localhost")
    port = os.environ.get("POSTGRES_PORT", "5432")
    return f"postgresql://weight:{password}@{host}:{port}/weight"


def connect() -> psycopg.Connection:
    return psycopg.connect(database_url())


# Runs schema.sql. Everything in it is "if not exists", so this is safe on every start.
def init_schema(conn: psycopg.Connection) -> None:
    with conn.transaction():  # all of it or none of it
        conn.execute(SCHEMA.read_text())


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
