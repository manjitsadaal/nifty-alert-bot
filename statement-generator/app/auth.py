"""Users, password hashing, sessions and role checks."""
import hashlib
import hmac
import os
import secrets
from datetime import datetime, timedelta

from fastapi import HTTPException, Request

from . import db

ROLES = ("admin", "maker", "checker", "viewer")
COOKIE = "sg_session"
IDLE_MINUTES = int(os.environ.get("SESSION_IDLE_MINUTES", "15"))
MAX_HOURS = int(os.environ.get("SESSION_MAX_HOURS", "8"))
MAX_FAILED = 5
LOCK_MINUTES = 15
MIN_PASSWORD = 10

# What each role may do.
PERMS = {
    "view": {"admin", "maker", "checker", "viewer"},
    "statement": {"admin", "maker", "checker", "viewer"},
    "edit_master": {"admin", "maker"},        # customers and accounts
    "propose": {"admin", "maker"},            # ledger changes, imports
    "approve": {"admin", "checker"},
    "users": {"admin"},
    "audit": {"admin", "checker"},
}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    h = hashlib.scrypt(password.encode(), salt=salt, n=2 ** 14, r=8, p=1, dklen=32)
    return f"scrypt${salt.hex()}${h.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, salt_hex, h_hex = stored.split("$")
    except ValueError:
        return False
    if algo != "scrypt":
        return False
    h = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt_hex), n=2 ** 14, r=8, p=1, dklen=32)
    return hmac.compare_digest(h.hex(), h_hex)


def check_password_policy(password: str):
    if len(password) < MIN_PASSWORD:
        raise ValueError(f"Password must be at least {MIN_PASSWORD} characters.")
    if password.isalpha() or password.isdigit():
        raise ValueError("Password must mix letters with numbers or symbols.")


def create_user(username: str, password: str, role: str, full_name: str = "", must_change=True):
    if role not in ROLES:
        raise ValueError(f"Role must be one of {ROLES}.")
    check_password_policy(password)
    with db.connect() as con:
        con.execute("INSERT INTO users(username, full_name, password_hash, role, must_change_password, created_at) "
                    "VALUES (?,?,?,?,?,?)", (username.strip().lower(), full_name, hash_password(password),
                                             role, 1 if must_change else 0, db.now()))
        db.audit(con, "user_created", {"username": username, "role": role})


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def login(username: str, password: str) -> str:
    """Return a new session token, or raise ValueError with a generic message.

    Failures are written (counter, lockout, audit) before raising, so they persist.
    """
    failure = None
    with db.connect() as con:
        u = con.execute("SELECT * FROM users WHERE username=?", (username.strip().lower(),)).fetchone()
        if not u or not u["active"]:
            verify_password(password, hash_password("x" * MIN_PASSWORD))  # even out timing
            db.audit(con, "login_failed", {"username": username})
            failure = "Invalid username or password."
        elif u["locked_until"] and u["locked_until"] > db.now():
            db.audit(con, "login_locked", {}, u["username"])
            failure = "Account locked after repeated failures. Try later or ask an admin."
        elif not verify_password(password, u["password_hash"]):
            n = u["failed_attempts"] + 1
            locked = (datetime.now() + timedelta(minutes=LOCK_MINUTES)).isoformat(timespec="seconds") \
                if n >= MAX_FAILED else None
            con.execute("UPDATE users SET failed_attempts=?, locked_until=? WHERE id=?",
                        (0 if locked else n, locked, u["id"]))
            db.audit(con, "login_failed", {"attempt": n, "locked": bool(locked)}, u["username"])
            failure = "Invalid username or password."
        else:
            con.execute("UPDATE users SET failed_attempts=0, locked_until=NULL WHERE id=?", (u["id"],))
            token = secrets.token_urlsafe(32)
            con.execute("INSERT INTO sessions(token_hash, user_id, created_at, last_seen) VALUES (?,?,?,?)",
                        (_token_hash(token), u["id"], db.now(), db.now()))
            db.audit(con, "login", {}, u["username"])
    if failure:
        raise ValueError(failure)
    return token


def logout(token: str | None):
    if token:
        with db.connect() as con:
            con.execute("DELETE FROM sessions WHERE token_hash=?", (_token_hash(token),))


def user_from_token(token: str | None):
    if not token:
        return None
    th = _token_hash(token)
    with db.connect() as con:
        s = con.execute("SELECT * FROM sessions WHERE token_hash=?", (th,)).fetchone()
        if not s:
            return None
        now = datetime.now()
        if (now - datetime.fromisoformat(s["last_seen"]) > timedelta(minutes=IDLE_MINUTES) or
                now - datetime.fromisoformat(s["created_at"]) > timedelta(hours=MAX_HOURS)):
            con.execute("DELETE FROM sessions WHERE token_hash=?", (th,))
            return None
        u = con.execute("SELECT * FROM users WHERE id=? AND active=1", (s["user_id"],)).fetchone()
        if not u:
            con.execute("DELETE FROM sessions WHERE token_hash=?", (th,))
            return None
        con.execute("UPDATE sessions SET last_seen=? WHERE token_hash=?", (db.now(), th))
        return dict(u)


def change_password(user_id: int, old: str, new: str):
    check_password_policy(new)
    with db.connect() as con:
        u = con.execute("SELECT * FROM users WHERE id=?", (user_id,)).fetchone()
        if not verify_password(old, u["password_hash"]):
            raise ValueError("Current password is wrong.")
        if verify_password(new, u["password_hash"]):
            raise ValueError("New password must differ from the current one.")
        con.execute("UPDATE users SET password_hash=?, must_change_password=0 WHERE id=?",
                    (hash_password(new), user_id))
        # end other sessions of this user
        con.execute("DELETE FROM sessions WHERE user_id=?", (user_id,))
        db.audit(con, "password_changed", {}, u["username"])


def can(user, perm: str) -> bool:
    return bool(user) and user["role"] in PERMS[perm]


def require(request: Request, perm: str):
    user = request.state.user
    if not can(user, perm):
        raise HTTPException(403, "You do not have permission for this action.")
    return user
