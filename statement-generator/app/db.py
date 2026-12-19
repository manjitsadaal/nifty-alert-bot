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
CREATE TABLE IF NOT EXISTS pending_imports (
    id INTEGER PRIMARY KEY,
    account_id INTEGER NOT NULL,
    source TEXT NOT NULL,
    payload TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS audit_log (
    id INTEGER PRIMARY KEY,
    ts TEXT NOT NULL,
    action TEXT NOT NULL,
    detail TEXT
);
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
        con.executescript(SCHEMA)


def audit(con, action: str, detail: dict):
    con.execute("INSERT INTO audit_log(ts, action, detail) VALUES (?,?,?)",
                (now(), action, json.dumps(detail, default=str)))
