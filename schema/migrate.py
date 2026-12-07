"""Bring the database in DATABASE_URL up to date.

An empty database (no ``poster`` table) receives schema.sql, and every migration
in migrations.txt is recorded as applied. An existing database receives each
migration in migrations.txt that is not yet recorded in ``schema_migrations``.

An existing database without migration history is refused unless ``--baseline``
is given, which records every listed migration as applied without running it.
Use it only for a database known to match schema.sql.

Usage: DATABASE_URL=postgresql://... python schema/migrate.py [--baseline]
"""

from __future__ import annotations

import argparse
import logging
import os
import re
import sys
from pathlib import Path

import psycopg

SCHEMA_DIR = Path(__file__).resolve().parent
# Arbitrary application-wide key so concurrent runs wait instead of racing.
LOCK_KEY = 7_307_756_115

logger = logging.getLogger("migrate")


def manifest() -> list[str]:
    names = []
    for line in (SCHEMA_DIR / "migrations.txt").read_text().splitlines():
        name = line.split("#", 1)[0].strip()
        if name:
            names.append(name)
    duplicates = sorted({name for name in names if names.count(name) > 1})
    if duplicates:
        raise SystemExit(f"Duplicate migrations in migrations.txt: {duplicates}")
    missing = [name for name in names if not (SCHEMA_DIR / name).is_file()]
    if missing:
        raise SystemExit(f"Migration files not found: {missing}")
    return names


def statements(text: str) -> list[str]:
    """Split a simple SQL file (no functions or DO blocks) into statements."""
    text = re.sub(r"--[^\n]*", "", text)
    return [part.strip() for part in text.split(";") if part.strip()]


def run(dsn: str, baseline: bool) -> None:
    names = manifest()
    with psycopg.connect(dsn, autocommit=True) as conn:
        conn.execute("SELECT pg_advisory_lock(%s)", (LOCK_KEY,))
        conn.execute(
            "CREATE TABLE IF NOT EXISTS schema_migrations ("
            " name TEXT PRIMARY KEY, applied TIMESTAMPTZ NOT NULL DEFAULT now())"
        )
        applied = {row[0] for row in conn.execute("SELECT name FROM schema_migrations")}
        empty = conn.execute("SELECT to_regclass('poster') IS NULL").fetchone()[0]

        if empty:
            logger.info("Empty database: loading schema.sql")
            with conn.transaction():
                conn.execute((SCHEMA_DIR / "schema.sql").read_text())
                record(conn, names)
            logger.info("Recorded %d migrations as applied", len(names))
            return

        if not applied:
            if not baseline:
                raise SystemExit(
                    "Existing database has no migration history. Apply any outstanding "
                    "migrations by hand, then rerun with --baseline."
                )
            record(conn, names)
            logger.info("Baselined %d migrations", len(names))
            return

        pending = [name for name in names if name not in applied]
        for name in pending:
            text = (SCHEMA_DIR / name).read_text()
            logger.info("Applying %s", name)
            if "CONCURRENTLY" in text.upper():
                for statement in statements(text):
                    conn.execute(statement)
                record(conn, [name])
            else:
                with conn.transaction():
                    conn.execute(text)
                    record(conn, [name])
        logger.info("%d migrations applied; database is current", len(pending))


def record(conn: psycopg.Connection, names: list[str]) -> None:
    with conn.cursor() as cursor:
        cursor.executemany(
            "INSERT INTO schema_migrations (name) VALUES (%s) ON CONFLICT DO NOTHING",
            [(name,) for name in names],
        )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--baseline", action="store_true", help="record all migrations without running them")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s", stream=sys.stdout)
    dsn = os.environ.get("DATABASE_URL")
    if not dsn:
        raise SystemExit("DATABASE_URL is required")
    run(dsn, args.baseline)


if __name__ == "__main__":
    main()
