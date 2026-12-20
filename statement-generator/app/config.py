"""Runtime settings. Mode comes from the environment only, never from the UI."""
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
MODE = os.environ.get("STATEMENT_MODE", "UAT").upper()
DB_PATH = Path(os.environ.get("STATEMENT_DB", BASE_DIR / f"data/statements_{MODE.lower()}.db"))
BANK_CONFIG_PATH = Path(os.environ.get("BANK_CONFIG", BASE_DIR / "config/bank.json"))


LOCAL_BANK_CONFIG_PATH = BANK_CONFIG_PATH.with_name("bank.local.json")


def bank_config() -> dict:
    """Placeholder branding from bank.json, overridden by the bank's own bank.local.json.

    bank.local.json and the logo file stay on the bank's machines and are never committed.
    """
    with open(BANK_CONFIG_PATH, encoding="utf-8") as f:
        cfg = json.load(f)
    if "BANK_CONFIG" not in os.environ and LOCAL_BANK_CONFIG_PATH.exists():
        with open(LOCAL_BANK_CONFIG_PATH, encoding="utf-8") as f:
            cfg.update(json.load(f))
    return cfg


def is_uat() -> bool:
    return MODE != "PROD"


def data_entry_allowed() -> bool:
    """Production lock: in PROD, ledger data may only come from core banking (CBS).

    Manual entry, edits, deletes and PDF/Excel/CSV imports are UAT-only.
    """
    return is_uat()


COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0" if is_uat() else "1") == "1"
