"""The database: what the shops have said word for word, where each order is, and everything that happened to it."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

SCHEMA = """
CREATE TABLE IF NOT EXISTS messages (  -- exactly as received: everything else can be built again from them
    id INTEGER PRIMARY KEY, shop TEXT NOT NULL, identity TEXT NOT NULL, topic TEXT NOT NULL, received INTEGER NOT NULL,
    reference TEXT, body TEXT NOT NULL, UNIQUE (shop, identity)
);
CREATE INDEX IF NOT EXISTS messages_order ON messages (reference);
CREATE TABLE IF NOT EXISTS orders (
    reference TEXT PRIMARY KEY, shop TEXT NOT NULL,
    content TEXT,                     -- its latest version in the shop
    sent TEXT,                        -- the version that has left for the software. No number yet: did it arrive? Ask first
    customer TEXT NOT NULL, total INTEGER NOT NULL, bought INTEGER NOT NULL,
    state TEXT NOT NULL,              -- waiting, arrived, stopped (needs a person) or aside (nothing to send)
    reason TEXT, details TEXT,        -- why it is stopped or aside
    settled TEXT,                     -- what a person has already dealt with, not to be asked again
    attempts INTEGER NOT NULL DEFAULT 0, next_try INTEGER NOT NULL DEFAULT 0,
    number TEXT, arrived INTEGER      -- in the management software
);
CREATE INDEX IF NOT EXISTS orders_waiting ON orders (state, next_try);
CREATE INDEX IF NOT EXISTS orders_bought ON orders (bought);
CREATE TABLE IF NOT EXISTS steps (
  id INTEGER PRIMARY KEY, reference TEXT NOT NULL, at INTEGER NOT NULL, what TEXT NOT NULL, details TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS steps_order ON steps (reference);
CREATE TABLE IF NOT EXISTS codes (sku TEXT PRIMARY KEY, code TEXT NOT NULL);  -- of the products that have another name in the shop
CREATE TABLE IF NOT EXISTS silences (id INTEGER PRIMARY KEY, started INTEGER NOT NULL, ended INTEGER, reason TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS facts (name TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


def connect(path: str | Path, shared: bool = False) -> sqlite3.Connection:
    conn = sqlite3.connect(path, timeout=10, check_same_thread=not shared, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.executescript("PRAGMA journal_mode = WAL;" + SCHEMA)
    return conn


class saving:
    """All of it or nothing: a power cut in the middle leaves the database as it was."""

    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn

    def __enter__(self) -> sqlite3.Connection:
        self.conn.execute("BEGIN IMMEDIATE")
        return self.conn

    def __exit__(self, kind, *error) -> None:
        self.conn.execute("ROLLBACK" if kind else "COMMIT")


def fact(conn: sqlite3.Connection, name: str, default: Any = None) -> Any:
    row = conn.execute("SELECT value FROM facts WHERE name = ?", (name,)).fetchone()
    return json.loads(row[0]) if row else default


def learn(conn: sqlite3.Connection, **facts: Any) -> None:
    conn.executemany("INSERT OR REPLACE INTO facts VALUES (?, ?)", [(name, json.dumps(value)) for name, value in facts.items()])


def step(conn: sqlite3.Connection, reference: str, at: int, what: str, **details: Any) -> None:
    conn.execute(
        "INSERT INTO steps (reference, at, what, details) VALUES (?, ?, ?, ?)", (reference, at, what, json.dumps(details))
    )


def order(conn: sqlite3.Connection, reference: str) -> sqlite3.Row | None:
    return conn.execute("SELECT * FROM orders WHERE reference = ?", (reference,)).fetchone()


# In these two, the names of the columns are written in our own code, never given by a visitor.


def add(conn: sqlite3.Connection, **values: Any) -> None:
    conn.execute(f"INSERT INTO orders ({', '.join(values)}) VALUES ({', '.join('?' * len(values))})", [*values.values()])


def update(conn: sqlite3.Connection, reference: str, **values: Any) -> None:
    conn.execute(f"UPDATE orders SET {', '.join(name + ' = ?' for name in values)} WHERE reference = ?", [*values.values(), reference])
