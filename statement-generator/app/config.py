"""Runtime settings. Mode comes from the environment only, never from the UI."""
import json
import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent
MODE = os.environ.get("STATEMENT_MODE", "UAT").upper()
DB_PATH = Path(os.environ.get("STATEMENT_DB", BASE_DIR / f"data/statements_{MODE.lower()}.db"))
BANK_CONFIG_PATH = Path(os.environ.get("BANK_CONFIG", BASE_DIR / "config/bank.json"))


def bank_config() -> dict:
    with open(BANK_CONFIG_PATH, encoding="utf-8") as f:
        return json.load(f)


def is_uat() -> bool:
    return MODE != "PROD"


def data_entry_allowed() -> bool:
    """Production lock: in PROD, ledger data may only come from core banking (CBS).

    Manual entry, edits, deletes and PDF/Excel/CSV imports are UAT-only.
    """
    return is_uat()


COOKIE_SECURE = os.environ.get("COOKIE_SECURE", "0" if is_uat() else "1") == "1"
