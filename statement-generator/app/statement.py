"""Build statement data for a period and render it to PDF."""
import base64
from datetime import datetime
from pathlib import Path

from jinja2 import Environment, FileSystemLoader, select_autoescape

from . import db
from .config import BASE_DIR, bank_config, is_uat
from .money import dmy, fmt, fmt_abs, fmt_bal, fmt_plain, parse_date

FIRST_PAGE_ROWS = 24
OTHER_PAGE_ROWS = 34

env = Environment(loader=FileSystemLoader(Path(__file__).parent / "templates"),
                  autoescape=select_autoescape(["html"]))
env.filters.update(fmt=fmt, fmt_abs=fmt_abs, fmt_bal=fmt_bal, fmt_plain=fmt_plain, dmy=dmy)


def _stamp(t: datetime) -> str:
    """Statement date like the bank's: 11/12/26 5:43 PM (no leading zero on the hour)."""
    return f"{t:%d/%m/%y} {t.hour % 12 or 12}:{t:%M %p}"


def build(account_id: int, date_from: str, date_to: str) -> dict:
    d_from, d_to = parse_date(date_from), parse_date(date_to)
    if d_from > d_to:
        raise ValueError("Start date is after end date.")
    with db.connect() as con:
        acct = con.execute("SELECT * FROM accounts WHERE id=?", (account_id,)).fetchone()
        if not acct:
            raise ValueError("Account not found.")
        cust = con.execute("SELECT * FROM customers WHERE id=?", (acct["customer_ref"],)).fetchone()
        before = con.execute(
            "SELECT COALESCE(SUM(deposit - withdrawal), 0) FROM transactions "
            "WHERE account_id=? AND txn_date < ?", (account_id, d_from.isoformat())).fetchone()[0]
        txns = con.execute(
            "SELECT * FROM transactions WHERE account_id=? AND txn_date BETWEEN ? AND ? "
            "ORDER BY txn_date, id", (account_id, d_from.isoformat(), d_to.isoformat())).fetchall()

    opening = acct["opening_balance"] + before
    bal = opening
    rows = []
    for t in txns:
        bal += t["deposit"] - t["withdrawal"]
        rows.append({"date": dmy(t["txn_date"]), "branch": t["branch_code"] or "",
                     "particulars": t["particulars"], "withdrawal": t["withdrawal"],
                     "deposit": t["deposit"], "balance": bal})

    # Split into pages with page totals and running grand totals.
    pages, i, gw, gd = [], 0, 0, 0
    while True:
        size = FIRST_PAGE_ROWS if not pages else OTHER_PAGE_ROWS
        chunk = rows[i:i + size]
        pw = sum(r["withdrawal"] for r in chunk)
        pd = sum(r["deposit"] for r in chunk)
        gw, gd = gw + pw, gd + pd
        last_bal = chunk[-1]["balance"] if chunk else (pages[-1]["balance"] if pages else opening)
        pages.append({"rows": chunk, "withdrawal": pw, "deposit": pd,
                      "grand_withdrawal": gw, "grand_deposit": gd, "balance": last_bal})
        i += size
        if i >= len(rows):
            break

    return {"bank": bank_config(), "customer": dict(cust), "account": dict(acct),
            "period_from": dmy(d_from), "period_to": dmy(d_to),
            "generated": _stamp(datetime.now()),
            "opening": opening, "closing": bal, "pages": pages, "uat": is_uat()}


def _logo_data_uri(bank: dict):
    p = bank.get("logo_path")
    if not p:
        return None
    path = Path(p) if Path(p).is_absolute() else BASE_DIR / p
    if not path.exists():
        return None
    mime = {".png": "image/png", ".svg": "image/svg+xml"}.get(path.suffix.lower(), "image/jpeg")
    return f"data:{mime};base64,{base64.b64encode(path.read_bytes()).decode()}"


def render_html(data: dict) -> str:
    return env.get_template("statement.html").render(logo=_logo_data_uri(data["bank"]), **data)


class PdfEngineMissing(RuntimeError):
    """WeasyPrint is installed but its system libraries (Pango/GTK) are not."""


def render_pdf(account_id: int, date_from: str, date_to: str, username: str | None = None) -> tuple[bytes, dict]:
    try:
        from weasyprint import HTML
    except OSError as e:  # GTK/Pango libraries missing (common on Windows)
        raise PdfEngineMissing(str(e)) from e
    data = build(account_id, date_from, date_to)
    pdf = HTML(string=render_html(data), base_url=str(BASE_DIR)).write_pdf()
    with db.connect() as con:
        db.audit(con, "statement_generated", {"account": data["account"]["account_number"],
                                              "from": data["period_from"], "to": data["period_to"],
                                              "uat": data["uat"]}, username)
    return pdf, data
