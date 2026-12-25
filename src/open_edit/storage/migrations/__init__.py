"""Lightweight, safe SQLite migration runner for the edit-graph store.

Schema evolves via versioned SQL files in this package instead of ad-hoc
``CREATE TABLE IF NOT EXISTS`` scattered through the code. Each migration is a
``NNNN_name.sql`` file; its numeric prefix is its version id. The database's
``PRAGMA user_version`` tracks the highest applied migration.

Notes
-----
This is implemented as a *package* (``migrations/__init__.py``) rather than a
module named ``migrations.py`` on purpose: a ``migrations.py`` module and a
``migrations/`` package cannot coexist in the same directory (the package
shadows the module and the ``.py`` becomes unreachable). The import path
``open_edit.storage.migrations`` and the public API are identical either way.
"""
from __future__ import annotations

import re
import sqlite3
from pathlib import Path

CURRENT_VERSION: int = 10

MIGRATIONS_DIR = Path(__file__).parent
_MIGRATION_RE = re.compile(r"^(\d{4})_.*\.sql$")

__all__ = [
    "CURRENT_VERSION",
    "current_version",
    "ensure_schema",
    "run_migrations",
]


def current_version(conn: sqlite3.Connection) -> int:
    """Return the schema version recorded in ``PRAGMA user_version``."""
    return int(conn.execute("PRAGMA user_version").fetchone()[0])


def _migration_files() -> dict[int, Path]:
    """Map migration id -> SQL file path, discovered from this directory."""
    out: dict[int, Path] = {}
    for path in MIGRATIONS_DIR.glob("*.sql"):
        m = _MIGRATION_RE.match(path.name)
        if m:
            out[int(m.group(1))] = path
    return out


def run_migrations(conn: sqlite3.Connection) -> int:
    """Apply pending migrations up to ``CURRENT_VERSION``.

    Reads ``PRAGMA user_version`` and, for each migration id greater than the
    current version up to ``CURRENT_VERSION``, executes the corresponding SQL
    file and bumps ``user_version`` atomically. Idempotent: re-running when the
    database is already current is a no-op. Returns the final version.
    """
    version = current_version(conn)
    if version >= CURRENT_VERSION:
        return version

    # executescript() may commit beforehand and does not make its individual
    # statements atomic. In particular, a failed ALTER must not leave a
    # partially applied migration with its old user_version.
    files = _migration_files()
    nested = conn.in_transaction
    scope = "open_edit_migrations"
    if nested:
        conn.execute(f"SAVEPOINT {scope}")
    else:
        conn.execute("BEGIN IMMEDIATE")
    try:
        # Another process may have finished while BEGIN IMMEDIATE waited.
        version = current_version(conn)
        for mid in range(version + 1, CURRENT_VERSION + 1):
            path = files.get(mid)
            if path is None:
                raise FileNotFoundError(
                    f"Missing migration file for version {mid} in {MIGRATIONS_DIR}"
                )
            statement = ""
            for char in path.read_text(encoding="utf-8"):
                statement += char
                # complete_statement understands comments, literals, and triggers.
                if char == ";" and sqlite3.complete_statement(statement):
                    conn.execute(statement)
                    statement = ""
            if statement.strip():
                # sqlite accepts trailing whitespace/comments without a statement.
                # Missing final semicolon is also legal for a single statement.
                conn.execute(statement)
            conn.execute(f"PRAGMA user_version = {mid}")
            version = mid
        if nested:
            conn.execute(f"RELEASE SAVEPOINT {scope}")
        else:
            conn.commit()
    except BaseException:
        if nested:
            conn.execute(f"ROLLBACK TO SAVEPOINT {scope}")
            conn.execute(f"RELEASE SAVEPOINT {scope}")
        else:
            conn.rollback()
        raise
    return version


def ensure_schema(conn: sqlite3.Connection) -> int:
    """Ensure the full schema exists by applying all versioned migrations.

    Idempotent: databases already at ``CURRENT_VERSION`` are left untouched.
    Returns the current schema version.
    """
    run_migrations(conn)
    return current_version(conn)
