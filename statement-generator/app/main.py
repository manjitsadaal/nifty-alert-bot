"""Web portal: customers, accounts, ledger entry, imports with review, PDF statements."""
import json
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from . import db, importers, statement
from .config import MODE, is_uat
from .money import dmy, fmt, fmt_bal, parse_date, to_paise

app = FastAPI(title="Statement Generator")
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters.update(fmt=fmt, fmt_bal=fmt_bal, dmy=dmy)
templates.env.globals.update(MODE=MODE, UAT=is_uat())


@app.on_event("startup")
def _startup():
    db.init_db()


def page(request, name, **ctx):
    return templates.TemplateResponse(request, name, ctx)


def back(url):
    return RedirectResponse(url, status_code=303)


def error(request, msg, back_url="/"):
    return page(request, "error.html", message=msg, back_url=back_url)


# ---------- customers ----------

@app.get("/", response_class=HTMLResponse)
def index(request: Request, q: str = ""):
    with db.connect() as con:
        like = f"%{q}%"
        customers = con.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM accounts a WHERE a.customer_ref=c.id) AS n_acc "
            "FROM customers c WHERE c.name LIKE ? OR c.customer_id LIKE ? OR EXISTS "
            "(SELECT 1 FROM accounts a WHERE a.customer_ref=c.id AND a.account_number LIKE ?) "
            "ORDER BY c.name", (like, like, like)).fetchall()
    return page(request, "index.html", customers=customers, q=q)


CUSTOMER_FIELDS = ["customer_id", "name", "address1", "address2", "city", "state",
                   "country", "mobile", "email", "joint_with"]


@app.post("/customers")
async def add_customer(request: Request):
    form = await request.form()
    vals = {f: (form.get(f) or "").strip() for f in CUSTOMER_FIELDS}
    if not vals["customer_id"] or not vals["name"]:
        return error(request, "Customer Id and Name are required.")
    try:
        with db.connect() as con:
            cur = con.execute(f"INSERT INTO customers({','.join(vals)}) VALUES ({','.join('?' * len(vals))})",
                              list(vals.values()))
            db.audit(con, "customer_added", {"customer_id": vals["customer_id"]})
    except Exception as e:
        return error(request, f"Could not add customer: {e}")
    return back(f"/customers/{cur.lastrowid}")


@app.get("/customers/{cid}", response_class=HTMLResponse)
def customer(request: Request, cid: int):
    with db.connect() as con:
        c = con.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
        if not c:
            raise HTTPException(404)
        accts = con.execute("SELECT * FROM accounts WHERE customer_ref=? ORDER BY account_number", (cid,)).fetchall()
    return page(request, "customer.html", c=c, accounts=accts)


@app.post("/customers/{cid}/edit")
async def edit_customer(request: Request, cid: int):
    form = await request.form()
    vals = {f: (form.get(f) or "").strip() for f in CUSTOMER_FIELDS if f != "customer_id"}
    with db.connect() as con:
        con.execute(f"UPDATE customers SET {','.join(k + '=?' for k in vals)} WHERE id=?",
                    [*vals.values(), cid])
        db.audit(con, "customer_edited", {"id": cid})
    return back(f"/customers/{cid}")


# ---------- accounts ----------

ACCOUNT_FIELDS = ["account_number", "account_type", "open_date", "status", "od_limit",
                  "branch_name", "branch_code", "ifsc"]


@app.post("/customers/{cid}/accounts")
async def add_account(request: Request, cid: int):
    form = await request.form()
    vals = {f: (form.get(f) or "").strip() for f in ACCOUNT_FIELDS}
    if not vals["account_number"]:
        return error(request, "Account number is required.", f"/customers/{cid}")
    try:
        if vals["open_date"]:
            vals["open_date"] = parse_date(vals["open_date"]).isoformat()
        vals["opening_balance"] = to_paise(form.get("opening_balance"))
        vals["customer_ref"] = cid
        with db.connect() as con:
            cur = con.execute(f"INSERT INTO accounts({','.join(vals)}) VALUES ({','.join('?' * len(vals))})",
                              list(vals.values()))
            db.audit(con, "account_added", {"account": vals["account_number"]})
    except Exception as e:
        return error(request, f"Could not add account: {e}", f"/customers/{cid}")
    return back(f"/accounts/{cur.lastrowid}")


def ledger(con, aid):
    a = con.execute("SELECT * FROM accounts WHERE id=?", (aid,)).fetchone()
    if not a:
        raise HTTPException(404)
    txns = con.execute("SELECT * FROM transactions WHERE account_id=? ORDER BY txn_date, id", (aid,)).fetchall()
    bal, rows = a["opening_balance"], []
    for t in txns:
        bal += t["deposit"] - t["withdrawal"]
        rows.append({**dict(t), "balance": bal})
    return a, rows, bal


@app.get("/accounts/{aid}", response_class=HTMLResponse)
def account(request: Request, aid: int):
    with db.connect() as con:
        a, rows, bal = ledger(con, aid)
        c = con.execute("SELECT * FROM customers WHERE id=?", (a["customer_ref"],)).fetchone()
    first = rows[0]["txn_date"] if rows else None
    last = rows[-1]["txn_date"] if rows else None
    return page(request, "account.html", a=a, c=c, rows=rows, closing=bal, first=first, last=last)


@app.post("/accounts/{aid}/transactions")
def add_txn(request: Request, aid: int, txn_date: str = Form(...), particulars: str = Form(...),
            branch_code: str = Form(""), withdrawal: str = Form("0"), deposit: str = Form("0")):
    try:
        d = parse_date(txn_date).isoformat()
        w, dep = to_paise(withdrawal), to_paise(deposit)
        if w < 0 or dep < 0 or (w and dep) or not (w or dep):
            raise ValueError("Enter either a withdrawal or a deposit (positive amount), not both.")
    except ValueError as e:
        return error(request, str(e), f"/accounts/{aid}")
    with db.connect() as con:
        con.execute("INSERT INTO transactions(account_id, txn_date, branch_code, particulars, withdrawal, deposit, source, created_at) "
                    "VALUES (?,?,?,?,?,?,?,?)", (aid, d, branch_code.strip(), particulars.strip(), w, dep, "manual", db.now()))
        db.audit(con, "txn_added", {"account_id": aid, "date": d, "w": w, "d": dep})
    return back(f"/accounts/{aid}")


@app.post("/transactions/{tid}/delete")
def delete_txn(tid: int):
    with db.connect() as con:
        t = con.execute("SELECT * FROM transactions WHERE id=?", (tid,)).fetchone()
        if not t:
            raise HTTPException(404)
        con.execute("DELETE FROM transactions WHERE id=?", (tid,))
        db.audit(con, "txn_deleted", dict(t))
    return back(f"/accounts/{t['account_id']}")


# ---------- imports (always reviewed before saving) ----------

@app.post("/accounts/{aid}/import")
async def import_file(request: Request, aid: int, file: UploadFile = File(...)):
    data = await file.read()
    try:
        parsed, source = importers.parse_upload(file.filename or "", data)
    except Exception as e:
        return error(request, f"Import failed: {e}", f"/accounts/{aid}")
    with db.connect() as con:
        cur = con.execute("INSERT INTO pending_imports(account_id, source, payload, created_at) VALUES (?,?,?,?)",
                          (aid, f"{source}:{file.filename}", json.dumps(parsed), db.now()))
    return back(f"/imports/{cur.lastrowid}")


def _ledger_balance_before(con, aid, iso_date):
    a = con.execute("SELECT opening_balance FROM accounts WHERE id=?", (aid,)).fetchone()
    s = con.execute("SELECT COALESCE(SUM(deposit-withdrawal),0) FROM transactions WHERE account_id=? AND txn_date < ?",
                    (aid, iso_date)).fetchone()[0]
    return a["opening_balance"] + s


@app.get("/imports/{iid}", response_class=HTMLResponse)
def review_import(request: Request, iid: int):
    with db.connect() as con:
        imp = con.execute("SELECT * FROM pending_imports WHERE id=?", (iid,)).fetchone()
        if not imp:
            raise HTTPException(404)
        a, existing, _ = ledger(con, imp["account_id"])
        parsed = json.loads(imp["payload"])
        rows = parsed["rows"]
        first_iso = parse_date(rows[0]["date"]).isoformat()
        ledger_open = _ledger_balance_before(con, imp["account_id"], first_iso)
        overlap = con.execute("SELECT COUNT(*) FROM transactions WHERE account_id=? AND txn_date >= ?",
                              (imp["account_id"], first_iso)).fetchone()[0]
    file_open = parsed.get("opening_balance")
    issues = importers.check_balances(file_open if file_open is not None else ledger_open, rows)
    hdr_acct = (parsed.get("header") or {}).get("account_number")
    return page(request, "review.html", imp=imp, a=a, rows=rows, issues=issues, file_open=file_open,
                ledger_open=ledger_open, overlap=overlap, existing_count=len(existing),
                acct_mismatch=bool(hdr_acct and hdr_acct != a["account_number"]), hdr_acct=hdr_acct)


@app.post("/imports/{iid}/confirm")
def confirm_import(request: Request, iid: int, set_opening: str = Form("")):
    with db.connect() as con:
        imp = con.execute("SELECT * FROM pending_imports WHERE id=?", (iid,)).fetchone()
        if not imp:
            raise HTTPException(404)
        parsed = json.loads(imp["payload"])
        aid = imp["account_id"]
        if set_opening == "1" and parsed.get("opening_balance") is not None:
            n = con.execute("SELECT COUNT(*) FROM transactions WHERE account_id=?", (aid,)).fetchone()[0]
            if n == 0:
                con.execute("UPDATE accounts SET opening_balance=? WHERE id=?", (parsed["opening_balance"], aid))
        for r in parsed["rows"]:
            con.execute("INSERT INTO transactions(account_id, txn_date, branch_code, particulars, withdrawal, deposit, source, created_at) "
                        "VALUES (?,?,?,?,?,?,?,?)",
                        (aid, parse_date(r["date"]).isoformat(), r["branch"], r["particulars"],
                         r["withdrawal"], r["deposit"], imp["source"], db.now()))
        con.execute("DELETE FROM pending_imports WHERE id=?", (iid,))
        db.audit(con, "import_confirmed", {"account_id": aid, "source": imp["source"], "rows": len(parsed["rows"])})
    return back(f"/accounts/{aid}")


@app.post("/imports/{iid}/cancel")
def cancel_import(iid: int):
    with db.connect() as con:
        imp = con.execute("SELECT * FROM pending_imports WHERE id=?", (iid,)).fetchone()
        con.execute("DELETE FROM pending_imports WHERE id=?", (iid,))
    return back(f"/accounts/{imp['account_id']}" if imp else "/")


# ---------- statements ----------

@app.get("/accounts/{aid}/statement")
def statement_pdf(request: Request, aid: int, date_from: str, date_to: str, preview: int = 0):
    try:
        if preview:
            data = statement.build(aid, date_from, date_to)
            return HTMLResponse(statement.render_html(data))
        pdf, data = statement.render_pdf(aid, date_from, date_to)
    except ValueError as e:
        return error(request, str(e), f"/accounts/{aid}")
    name = f"{'UAT_' if data['uat'] else ''}Statement-{data['period_from']}-till-{data['period_to']}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{name}"'})


@app.get("/audit", response_class=HTMLResponse)
def audit_log(request: Request):
    with db.connect() as con:
        logs = con.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 300").fetchall()
    return page(request, "audit.html", logs=logs)
