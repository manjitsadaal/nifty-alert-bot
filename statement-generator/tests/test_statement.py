import os
import tempfile
from pathlib import Path

os.environ["STATEMENT_DB"] = str(Path(tempfile.mkdtemp()) / "test.db")

from app import db, statement  # noqa: E402
from app.importers import check_balances, from_csv, from_pdf  # noqa: E402
from app.money import fmt_bal, to_paise  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent


def seed(n_extra=0, key=None):
    key = n_extra if key is None else key
    db.init_db()
    with db.connect() as con:
        cid = con.execute("INSERT INTO customers(customer_id,name) VALUES (?,?)",
                          (f"T{key}", "TEST")).lastrowid
        aid = con.execute("INSERT INTO accounts(customer_ref,account_number,branch_code,opening_balance) "
                          "VALUES (?,?,?,?)", (cid, f"ACC{key}", "1001", to_paise("25000"))).lastrowid
        rows = from_csv((ROOT / "sample_data/demo_ledger.csv").read_bytes())["rows"]
        for i in range(n_extra):
            rows.append({"date": "15-11-2026", "branch": "1001", "particulars": f"UPI/TEST/{i}",
                         "withdrawal": 1000 + i, "deposit": 0})
        for r in rows:
            d, m, y = r["date"].split("-")
            con.execute("INSERT INTO transactions(account_id,txn_date,branch_code,particulars,withdrawal,deposit,created_at) "
                        "VALUES (?,?,?,?,?,?,?)", (aid, f"{y}-{m}-{d}", r["branch"], r["particulars"],
                                                    r["withdrawal"], r["deposit"], db.now()))
    return aid


def test_amounts():
    assert to_paise("1,234.56") == 123456
    assert fmt_bal(-5000) == "50.00 Dr"


def test_csv_balances_consistent():
    p = from_csv((ROOT / "sample_data/demo_ledger.csv").read_bytes())
    assert check_balances(to_paise("25000"), p["rows"]) == []


def test_period_opening_and_closing():
    aid = seed()
    d = statement.build(aid, "01-10-2026", "31-10-2026")
    assert d["opening"] == to_paise("57249.50")
    assert d["closing"] == to_paise("67321.50")


def test_pdf_round_trip_multi_page():
    aid = seed(60)
    pdf, d = statement.render_pdf(aid, "01-09-2026", "30-11-2026")
    assert len(d["pages"]) == 3
    parsed = from_pdf(pdf)
    assert len(parsed["rows"]) == 70
    assert parsed["opening_balance"] == to_paise("25000")
    assert check_balances(parsed["opening_balance"], parsed["rows"]) == []
    assert d["pages"][-1]["grand_withdrawal"] == sum(r["withdrawal"] for r in parsed["rows"])


def test_planned_pages_match_rendered_pages():
    import io

    import pdfplumber
    for extra in (14, 15, 48, 49, 200):
        aid = seed(extra, key=f"p{extra}")
        pdf, d = statement.render_pdf(aid, "01-09-2026", "30-11-2026")
        assert len(pdfplumber.open(io.BytesIO(pdf)).pages) == len(d["pages"]), extra
