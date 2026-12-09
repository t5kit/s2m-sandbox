"""Database access with the standard-library sqlite3 module (REQ-023)."""

import sqlite3

import click
from flask import current_app, g
from flask.cli import with_appcontext


def get_db():
    """Return the request's database connection, opening it if needed."""
    if "db" not in g:
        g.db = sqlite3.connect(current_app.config["DATABASE"])
        g.db.row_factory = sqlite3.Row
        g.db.execute("PRAGMA foreign_keys = ON")
    return g.db


def close_db(exc=None):
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


def init_db():
    """Create any missing tables and columns. Safe to run more than once.

    Later units add their tables to schema.sql using CREATE TABLE IF NOT EXISTS.
    """
    conn = get_db()
    with current_app.open_resource("schema.sql") as f:
        conn.executescript(f.read().decode("utf-8"))
    add_missing_columns(conn)
    conn.commit()
    allow_null_deposit_member(conn)
    allow_all_tool_categories(conn)


# Columns added to existing tables after the table was first created.
# CREATE TABLE IF NOT EXISTS does not change a table that already exists,
# so these are added with ALTER TABLE when missing. Each definition must
# match the column in schema.sql.
ADDED_COLUMNS = {
    "members": {
        "address_verified": "INTEGER NOT NULL DEFAULT 0",  # REQ-004
        "address_verified_on": "TEXT",  # REQ-004
    },
    "volunteers": {
        "is_coordinator": "INTEGER NOT NULL DEFAULT 0",
        "active": "INTEGER NOT NULL DEFAULT 1",
    },
    "reservations": {
        "deposit_due": "INTEGER NOT NULL DEFAULT 0",  # REQ-014
    },
}


def add_missing_columns(conn):
    for table, columns in ADDED_COLUMNS.items():
        existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
        for name, definition in columns.items():
            if name not in existing:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")


def allow_null_deposit_member(conn):
    """Let `deposits.member_id` be NULL in databases created while it was
    NOT NULL, so deleting an account keeps its deposits (REQ-003, DEC-009).

    SQLite cannot drop NOT NULL from a column, so the table is rebuilt with
    the definition from schema.sql, keeping every row and id.
    """
    columns = {row[1]: row for row in conn.execute("PRAGMA table_info(deposits)")}
    if not columns["member_id"][3]:  # notnull flag
        return
    rebuild_table(conn, "deposits")


def allow_all_tool_categories(conn):
    """Let `tools.category` take every value in CATEGORIES in databases
    created before a category was added, such as Cleaning (REQ-005).

    SQLite cannot change a CHECK constraint in place, so the table is rebuilt
    with the definition from schema.sql, keeping every row and id.
    """
    from .tools import CATEGORIES

    (sql,) = conn.execute(
        "SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'tools'"
    ).fetchone()
    if all(f"'{category}'" in sql for category in CATEGORIES):
        return
    rebuild_table(conn, "tools")


def rebuild_table(conn, table):
    """Recreate `table` with its definition from schema.sql, copying every
    row (with its id) from the old table."""
    columns = [row[1] for row in conn.execute(f"PRAGMA table_info({table})")]
    with current_app.open_resource("schema.sql") as f:
        schema = f.read().decode("utf-8")
    start = schema.index(f"CREATE TABLE IF NOT EXISTS {table} (")
    create = schema[start : schema.index(");", start) + 2]
    names = ", ".join(columns)
    conn.executescript(
        "PRAGMA foreign_keys = OFF;"
        "BEGIN;"
        + create.replace(f"IF NOT EXISTS {table}", f"{table}_rebuilt")
        + f"INSERT INTO {table}_rebuilt ({names}) SELECT {names} FROM {table};"
        f"DROP TABLE {table};"
        f"ALTER TABLE {table}_rebuilt RENAME TO {table};"
        "COMMIT;"
        "PRAGMA foreign_keys = ON;"
    )


@click.command("init-db")
@with_appcontext
def init_db_command():
    """Create the database tables."""
    init_db()
    click.echo("Initialized the database.")


def init_app(app):
    app.teardown_appcontext(close_db)
    app.cli.add_command(init_db_command)
