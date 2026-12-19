"""SQLite storage. Money is stored as integer paise to avoid rounding errors."""
import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime

from .config import DB_PATH

SCHEMA = """
CREATE TABLE IF NOT EXISTS customers (
    id INTEGER PRIMARY KEY,
    customer_id TEXT UNIQUE NOT NULL,
    name TEXT NOT NULL,
    address1 TEXT, address2 TEXT, city TEXT, state TEXT, country TEXT DEFAULT 'INDIA',
    mobile TEXT, email TEXT, joint_with TEXT
);
CREATE TABLE IF NOT EXISTS accounts (
    id INTEGER PRIMARY KEY,
    customer_ref INTEGER NOT NULL REFERENCES customers(id),
    account_number TEXT UNIQUE NOT NULL,
    account_type TEXT, open_date TEXT, status TEXT DEFAULT 'Active', od_limit TEXT DEFAULT 'NA',
    branch_name TEXT, branch_code TEXT, ifsc TEXT,
    opening_balance INTEGER NOT NULL DEFAULT 0      -- paise, balance before first ledger entry
);
CREATE TABLE IF NOT EXISTS transactions (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    txn_date TEXT NOT NULL,                          -- ISO yyyy-mm-dd
    branch_code TEXT,
    particulars TEXT NOT NULL,
    withdrawal INTEGER NOT NULL DEFAULT 0,           -- paise
    deposit INTEGER NOT NULL DEFAULT 0,              -- paise
    source TEXT DEFAULT 'manual',
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_txn_acct_date ON transactions(account_id, txn_date, id);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT,
    username TEXT
);
CREATE TABLE IF NOT EXISTS users (
    id INTEGER PRIMARY KEY,
    username TEXT UNIQUE NOT NULL,
    full_name TEXT,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('admin','maker','checker','viewer')),
    active INTEGER NOT NULL DEFAULT 1,
    failed_attempts INTEGER NOT NULL DEFAULT 0,
    locked_until TEXT,
    must_change_password INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS sessions (
    token_hash TEXT PRIMARY KEY,
    user_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    last_seen TEXT NOT NULL
);
-- Ledger changes wait here until a checker (not the maker) approves them.
CREATE TABLE IF NOT EXISTS pending_changes (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL REFERENCES accounts(id),
    kind TEXT NOT NULL CHECK (kind IN ('import','add_txn','delete_txn')),
    source TEXT,
    payload TEXT NOT NULL,
    maker_id INTEGER NOT NULL REFERENCES users(id),
    created_at TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending' CHECK (status IN ('pending','approved','rejected','cancelled')),
    checker_id INTEGER REFERENCES users(id),
    decided_at TEXT,
    note TEXT
);
-- The audit log cannot be edited or deleted through SQL.
CREATE TRIGGER IF NOT EXISTS audit_no_update BEFORE UPDATE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
CREATE TRIGGER IF NOT EXISTS audit_no_delete BEFORE DELETE ON audit_log
BEGIN SELECT RAISE(ABORT, 'audit log is append-only'); END;
"""


def now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@contextmanager
def connect():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA foreign_keys = ON")
    try:
        yield con
        con.commit()
    finally:
        con.close()


def init_db():
    with connect() as con:
        cols = [r[1] for r in con.execute("PRAGMA table_info(audit_log)")]
        if cols and "username" not in cols:  # older UAT databases
            con.execute("ALTER TABLE audit_log ADD COLUMN username TEXT")
        con.executescript(SCHEMA)


def audit(con, action: str, detail: dict, username: str | None = None):
    con.execute("INSERT INTO audit_log(ts, action, detail, username) VALUES (?,?,?,?)",
                (now(), action, json.dumps(detail, default=str), username))
