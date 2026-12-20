"""Web portal: logins, customers, accounts, ledger with maker-checker, PDF statements."""
import json
from datetime import datetime
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, File, Form, HTTPException, Request, UploadFile
from fastapi.responses import HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from . import auth, db, importers, statement
from .config import COOKIE_SECURE, MODE, bank_config, data_entry_allowed, is_uat
from .money import dmy, fmt, fmt_bal, parse_date, to_paise

@asynccontextmanager
async def lifespan(_app):
    db.init_db()
    yield


app = FastAPI(title="Statement Generator", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
templates = Jinja2Templates(directory=Path(__file__).parent / "templates")
templates.env.filters.update(fmt=fmt, fmt_bal=fmt_bal, dmy=dmy)
templates.env.globals.update(MODE=MODE, UAT=is_uat(), ENTRY=data_entry_allowed(), can=auth.can,
                             BANK=bank_config(), LOGO=statement._logo_data_uri(bank_config()), IDLE_MINUTES=auth.IDLE_MINUTES,
                             today=lambda: datetime.now().strftime("%d-%m-%Y"))

PUBLIC_PATHS = {"/login"}
# Menu-driven navigation: every screen has a menu code, as in core banking.
# (code, title, url, permission, group)
MENUS = [
    ("CUSTINQ", "Customer inquiry", "/customers", "view", "Customer"),
    ("CUSTADD", "Customer creation", "/customers?add=1", "edit_master", "Customer"),
    ("HACLINQ", "Ledger inquiry", "/ledger", "view", "Accounts"),
    ("ACSTMT", "Account statement generation", "/statement", "statement", "Statements"),
    ("APPRQ", "Verification queue (maker-checker)", "/changes", "view", "Verification"),
    ("AUDIT", "Audit log inquiry", "/audit", "audit", "Administration"),
    ("USRMNT", "User maintenance", "/users", "users", "Administration"),
    ("PWDCHG", "Change password", "/password", "view", "My profile"),
]
MENU_BY_CODE = {m[0]: m for m in MENUS}


def menus_for(user):
    groups = {}
    for code, title, url, perm, group in MENUS:
        if auth.can(user, perm):
            groups.setdefault(group, []).append({"code": code, "title": title, "url": url})
    return groups


templates.env.globals.update(menus_for=menus_for)
PROD_LOCK_MSG = "Disabled in production: ledger data comes from core banking (CBS) only."


@app.middleware("http")
async def session_middleware(request: Request, call_next):
    request.state.user = auth.user_from_token(request.cookies.get(auth.COOKIE))
    path = request.url.path
    if path not in PUBLIC_PATHS:
        if not request.state.user:
            return RedirectResponse("/login", status_code=303)
        if request.state.user["must_change_password"] and path not in ("/password", "/logout"):
            return RedirectResponse("/password", status_code=303)
    response = await call_next(request)
    response.headers["X-Frame-Options"] = "DENY"
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Cache-Control"] = "no-store"
    return response


@app.exception_handler(HTTPException)
async def http_error(request: Request, exc: HTTPException):
    if exc.status_code in (403, 404):
        msg = exc.detail if exc.status_code == 403 else "Not found."
        return templates.TemplateResponse(request, "error.html", {"message": msg, "back_url": "/",
                                          "user": request.state.user}, status_code=exc.status_code)
    return Response(str(exc.detail), status_code=exc.status_code)


def page(request, name, **ctx):
    return templates.TemplateResponse(request, name, {"user": request.state.user, **ctx})


def back(url):
    return RedirectResponse(url, status_code=303)


def error(request, msg, back_url="/"):
    return page(request, "error.html", message=msg, back_url=back_url)


def uname(request):
    return request.state.user["username"] if request.state.user else None


def require_entry(request, perm):
    user = auth.require(request, perm)
    if not data_entry_allowed():
        raise HTTPException(403, PROD_LOCK_MSG)
    return user


# ---------- login ----------

@app.get("/login", response_class=HTMLResponse)
def login_form(request: Request):
    return page(request, "login.html", message=None)


@app.post("/login")
def login_submit(request: Request, username: str = Form(...), password: str = Form(...)):
    try:
        token = auth.login(username, password)
    except ValueError as e:
        return page(request, "login.html", message=str(e))
    r = back("/")
    r.set_cookie(auth.COOKIE, token, httponly=True, samesite="strict", secure=COOKIE_SECURE,
                 max_age=auth.MAX_HOURS * 3600)
    return r


@app.post("/logout")
def logout(request: Request):
    auth.logout(request.cookies.get(auth.COOKIE))
    r = back("/login")
    r.delete_cookie(auth.COOKIE)
    return r


@app.get("/password", response_class=HTMLResponse)
def password_form(request: Request):
    return page(request, "password.html", message=None)


@app.post("/password")
def password_submit(request: Request, old: str = Form(...), new: str = Form(...), confirm: str = Form(...)):
    try:
        if new != confirm:
            raise ValueError("New passwords do not match.")
        auth.change_password(request.state.user["id"], old, new)
    except ValueError as e:
        return page(request, "password.html", message=str(e))
    r = back("/login")
    r.delete_cookie(auth.COOKIE)
    return r


# ---------- users (admin) ----------

@app.get("/users", response_class=HTMLResponse)
def users(request: Request):
    auth.require(request, "users")
    with db.connect() as con:
        rows = con.execute("SELECT * FROM users ORDER BY username").fetchall()
    return page(request, "users.html", users=rows, roles=auth.ROLES)


@app.post("/users")
def add_user(request: Request, username: str = Form(...), full_name: str = Form(""),
             role: str = Form(...), password: str = Form(...)):
    auth.require(request, "users")
    try:
        auth.create_user(username, password, role, full_name)
    except Exception as e:
        return error(request, f"Could not add user: {e}", "/users")
    return back("/users")


@app.post("/users/{uid}/update")
def update_user(request: Request, uid: int, role: str = Form(...), active: str = Form("0"),
                reset_password: str = Form("")):
    admin = auth.require(request, "users")
    if role not in auth.ROLES:
        return error(request, "Invalid role.", "/users")
    if uid == admin["id"] and (role != "admin" or active != "1"):
        return error(request, "You cannot remove your own admin access.", "/users")
    with db.connect() as con:
        u = con.execute("SELECT * FROM users WHERE id=?", (uid,)).fetchone()
        if not u:
            raise HTTPException(404)
        con.execute("UPDATE users SET role=?, active=?, failed_attempts=0, locked_until=NULL WHERE id=?",
                    (role, 1 if active == "1" else 0, uid))
        if reset_password:
            try:
                auth.check_password_policy(reset_password)
            except ValueError as e:
                return error(request, str(e), "/users")
            con.execute("UPDATE users SET password_hash=?, must_change_password=1 WHERE id=?",
                        (auth.hash_password(reset_password), uid))
        if active != "1" or reset_password:
            con.execute("DELETE FROM sessions WHERE user_id=?", (uid,))
        db.audit(con, "user_updated", {"user": u["username"], "role": role, "active": active == "1",
                                       "password_reset": bool(reset_password)}, admin["username"])
    return back("/users")


# ---------- customers ----------

@app.get("/", response_class=HTMLResponse)
def home(request: Request):
    return page(request, "home.html")


@app.get("/menu")
def open_menu(request: Request, code: str = ""):
    m = MENU_BY_CODE.get(code.strip().upper())
    if not m:
        return error(request, f"Invalid menu option: {code.strip().upper() or '(blank)'}.", "/")
    if not auth.can(request.state.user, m[3]):
        return error(request, f"You are not authorised for menu {m[0]}.", "/")
    return back(m[2])


@app.get("/customers", response_class=HTMLResponse)
def index(request: Request, q: str = "", add: int = 0):
    with db.connect() as con:
        like = f"%{q}%"
        customers = con.execute(
            "SELECT c.*, (SELECT COUNT(*) FROM accounts a WHERE a.customer_ref=c.id) AS n_acc "
            "FROM customers c WHERE c.name LIKE ? OR c.customer_id LIKE ? OR EXISTS "
            "(SELECT 1 FROM accounts a WHERE a.customer_ref=c.id AND a.account_number LIKE ?) "
            "ORDER BY c.name", (like, like, like)).fetchall()
        n_pending = con.execute("SELECT COUNT(*) FROM pending_changes WHERE status='pending'").fetchone()[0]
        stats = {"customers": con.execute("SELECT COUNT(*) FROM customers").fetchone()[0],
                 "accounts": con.execute("SELECT COUNT(*) FROM accounts").fetchone()[0],
                 "txns": con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0]}
    return page(request, "index.html", customers=customers, q=q, n_pending=n_pending, stats=stats, add=add)


CUSTOMER_FIELDS = ["customer_id", "name", "address1", "address2", "city", "state",
                   "country", "mobile", "email", "joint_with"]


@app.post("/customers")
async def add_customer(request: Request):
    require_entry(request, "edit_master")
    form = await request.form()
    vals = {f: (form.get(f) or "").strip() for f in CUSTOMER_FIELDS}
    if not vals["customer_id"] or not vals["name"]:
        return error(request, "Customer Id and Name are required.")
    try:
        with db.connect() as con:
            cur = con.execute(f"INSERT INTO customers({','.join(vals)}) VALUES ({','.join('?' * len(vals))})",
                              list(vals.values()))
            db.audit(con, "customer_added", {"customer_id": vals["customer_id"]}, uname(request))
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
    require_entry(request, "edit_master")
    form = await request.form()
    vals = {f: (form.get(f) or "").strip() for f in CUSTOMER_FIELDS if f != "customer_id"}
    with db.connect() as con:
        old = con.execute("SELECT * FROM customers WHERE id=?", (cid,)).fetchone()
        if not old:
            raise HTTPException(404)
        con.execute(f"UPDATE customers SET {','.join(k + '=?' for k in vals)} WHERE id=?",
                    [*vals.values(), cid])
        changed = {k: [old[k], v] for k, v in vals.items() if (old[k] or "") != v}
        db.audit(con, "customer_edited", {"customer_id": old["customer_id"], "changes": changed}, uname(request))
    return back(f"/customers/{cid}")


# ---------- accounts ----------

ACCOUNT_FIELDS = ["account_number", "account_type", "open_date", "status", "od_limit",
                  "branch_name", "branch_code", "ifsc"]


@app.post("/customers/{cid}/accounts")
async def add_account(request: Request, cid: int):
    require_entry(request, "edit_master")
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
            db.audit(con, "account_added", {"account": vals["account_number"],
                                            "opening_balance": vals["opening_balance"]}, uname(request))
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
        pending = con.execute(
            "SELECT p.*, u.username AS maker FROM pending_changes p JOIN users u ON u.id=p.maker_id "
            "WHERE p.account_id=? AND p.status='pending' ORDER BY p.id", (aid,)).fetchall()
    pending_delete = {json.loads(p["payload"])["id"] for p in pending if p["kind"] == "delete_txn"}
    first = rows[0]["txn_date"] if rows else None
    last = rows[-1]["txn_date"] if rows else None
    return page(request, "account.html", a=a, c=c, rows=rows, closing=bal, first=first, last=last,
                pending=pending, pending_delete=pending_delete)


@app.get("/ledger", response_class=HTMLResponse)
def ledger_inquiry(request: Request, acct: str = "", date_from: str = "", date_to: str = "",
                   order: str = "latest", date_type: str = "tran"):
    """Ledger inquiry (HACLINQ): one account, a date range, newest or oldest first."""
    ctx = {"acct": acct.strip(), "date_from": date_from, "date_to": date_to, "order": order,
           "date_type": date_type, "a": None, "c": None, "data": None, "msg": None}
    if ctx["acct"]:
        with db.connect() as con:
            a = con.execute("SELECT * FROM accounts WHERE account_number=?", (ctx["acct"],)).fetchone()
            c = con.execute("SELECT * FROM customers WHERE id=?", (a["customer_ref"],)).fetchone() if a else None
            if a and not (date_from and date_to):
                first = con.execute("SELECT MIN(txn_date) FROM transactions WHERE account_id=?", (a["id"],)).fetchone()[0]
                ctx["date_from"] = date_from or (dmy(first) if first else datetime.now().strftime("%d-%m-%Y"))
                ctx["date_to"] = date_to or datetime.now().strftime("%d-%m-%Y")
        if not a:
            ctx["msg"] = f"Account {ctx['acct']} not found."
        else:
            ctx.update(a=a, c=c)
            try:
                data = statement.build(a["id"], ctx["date_from"], ctx["date_to"])
                rows = [r for pg in data["pages"] for r in pg["rows"]]
                data["rows"] = rows[::-1] if order == "latest" else rows
                data["tot_w"] = sum(r["withdrawal"] for r in rows)
                data["tot_d"] = sum(r["deposit"] for r in rows)
                ctx["data"] = data
            except ValueError as e:
                ctx["msg"] = str(e)
    return page(request, "ledger.html", **ctx)


# ---------- ledger changes: maker proposes, checker approves ----------

def propose(con, request, aid, kind, payload, source=None):
    cur = con.execute("INSERT INTO pending_changes(account_id, kind, source, payload, maker_id, created_at) "
                      "VALUES (?,?,?,?,?,?)", (aid, kind, source, json.dumps(payload),
                                               request.state.user["id"], db.now()))
    db.audit(con, f"proposed_{kind}", {"change_id": cur.lastrowid, "account_id": aid,
                                        "rows": len(payload.get("rows", [])) or 1}, uname(request))
    return cur.lastrowid


@app.post("/accounts/{aid}/transactions")
def add_txn(request: Request, aid: int, txn_date: str = Form(...), particulars: str = Form(...),
            branch_code: str = Form(""), withdrawal: str = Form("0"), deposit: str = Form("0")):
    require_entry(request, "propose")
    try:
        d = parse_date(txn_date).isoformat()
        w, dep = to_paise(withdrawal), to_paise(deposit)
        if w < 0 or dep < 0 or (w and dep) or not (w or dep):
            raise ValueError("Enter either a withdrawal or a deposit (positive amount), not both.")
        if not particulars.strip():
            raise ValueError("Particulars are required.")
    except ValueError as e:
        return error(request, str(e), f"/accounts/{aid}")
    with db.connect() as con:
        ledger(con, aid)
        propose(con, request, aid, "add_txn", {"date": dmy(d), "branch": branch_code.strip(),
                                               "particulars": particulars.strip(),
                                               "withdrawal": w, "deposit": dep}, "manual")
    return back(f"/accounts/{aid}")


@app.post("/transactions/{tid}/delete")
def delete_txn(request: Request, tid: int):
    require_entry(request, "propose")
    with db.connect() as con:
        t = con.execute("SELECT * FROM transactions WHERE id=?", (tid,)).fetchone()
        if not t:
            raise HTTPException(404)
        propose(con, request, t["account_id"], "delete_txn", dict(t))
    return back(f"/accounts/{t['account_id']}")


@app.post("/accounts/{aid}/import")
async def import_file(request: Request, aid: int, file: UploadFile = File(...)):
    require_entry(request, "propose")
    data = await file.read()
    try:
        parsed, source = importers.parse_upload(file.filename or "", data)
    except Exception as e:
        return error(request, f"Import failed: {e}", f"/accounts/{aid}")
    with db.connect() as con:
        ledger(con, aid)
        cid = propose(con, request, aid, "import", parsed, f"{source}:{file.filename}")
    return back(f"/changes/{cid}")


def _balance_before(con, aid, iso_date):
    a = con.execute("SELECT opening_balance FROM accounts WHERE id=?", (aid,)).fetchone()
    s = con.execute("SELECT COALESCE(SUM(deposit-withdrawal),0) FROM transactions WHERE account_id=? AND txn_date < ?",
                    (aid, iso_date)).fetchone()[0]
    return a["opening_balance"] + s


def _get_change(con, chid):
    ch = con.execute("SELECT p.*, u.username AS maker, k.username AS checker FROM pending_changes p "
                     "JOIN users u ON u.id=p.maker_id LEFT JOIN users k ON k.id=p.checker_id "
                     "WHERE p.id=?", (chid,)).fetchone()
    if not ch:
        raise HTTPException(404)
    return ch


@app.get("/changes", response_class=HTMLResponse)
def changes(request: Request, status: str = "pending"):
    with db.connect() as con:
        rows = con.execute(
            "SELECT p.*, u.username AS maker, k.username AS checker, a.account_number FROM pending_changes p "
            "JOIN users u ON u.id=p.maker_id LEFT JOIN users k ON k.id=p.checker_id "
            "JOIN accounts a ON a.id=p.account_id WHERE p.status=? ORDER BY p.id DESC LIMIT 300",
            (status,)).fetchall()
    return page(request, "changes.html", changes=rows, status=status)


@app.get("/changes/{chid}", response_class=HTMLResponse)
def review_change(request: Request, chid: int):
    with db.connect() as con:
        ch = _get_change(con, chid)
        a, existing, _ = ledger(con, ch["account_id"])
        payload = json.loads(ch["payload"])
        ctx = {"ch": ch, "a": a, "payload": payload, "existing_count": len(existing)}
        if ch["kind"] in ("import", "add_txn"):
            rows = payload["rows"] if ch["kind"] == "import" else [payload]
            first_iso = parse_date(rows[0]["date"]).isoformat()
            ledger_open = _balance_before(con, ch["account_id"], first_iso)
            overlap = con.execute("SELECT COUNT(*) FROM transactions WHERE account_id=? AND txn_date >= ?",
                                  (ch["account_id"], first_iso)).fetchone()[0]
            file_open = payload.get("opening_balance") if ch["kind"] == "import" else None
            issues = importers.check_balances(file_open if file_open is not None else ledger_open, rows)
            hdr_acct = (payload.get("header") or {}).get("account_number")
            ctx.update(rows=rows, issues=issues, file_open=file_open, ledger_open=ledger_open,
                       overlap=overlap if ch["kind"] == "import" else 0,
                       acct_mismatch=bool(hdr_acct and hdr_acct != a["account_number"]), hdr_acct=hdr_acct)
    me = request.state.user
    ctx["can_decide"] = (ch["status"] == "pending" and auth.can(me, "approve") and ch["maker_id"] != me["id"]
                         and data_entry_allowed())
    ctx["can_cancel"] = ch["status"] == "pending" and ch["maker_id"] == me["id"]
    return page(request, "review.html", **ctx)


@app.post("/changes/{chid}/approve")
def approve_change(request: Request, chid: int, set_opening: str = Form("")):
    me = require_entry(request, "approve")
    with db.connect() as con:
        ch = _get_change(con, chid)
        if ch["status"] != "pending":
            return error(request, "This change was already decided.", f"/changes/{chid}")
        if ch["maker_id"] == me["id"]:
            return error(request, "You cannot approve your own change (maker-checker).", f"/changes/{chid}")
        payload = json.loads(ch["payload"])
        aid = ch["account_id"]
        if ch["kind"] == "delete_txn":
            cur = con.execute("DELETE FROM transactions WHERE id=? AND account_id=?", (payload["id"], aid))
            if cur.rowcount == 0:
                return error(request, "Entry no longer exists.", f"/changes/{chid}")
        else:
            rows = payload["rows"] if ch["kind"] == "import" else [payload]
            if (ch["kind"] == "import" and set_opening == "1" and payload.get("opening_balance") is not None
                    and con.execute("SELECT COUNT(*) FROM transactions WHERE account_id=?", (aid,)).fetchone()[0] == 0):
                con.execute("UPDATE accounts SET opening_balance=? WHERE id=?", (payload["opening_balance"], aid))
            for r in rows:
                con.execute("INSERT INTO transactions(account_id, txn_date, branch_code, particulars, withdrawal, "
                            "deposit, source, created_at) VALUES (?,?,?,?,?,?,?,?)",
                            (aid, parse_date(r["date"]).isoformat(), r.get("branch", ""), r["particulars"],
                             r["withdrawal"], r["deposit"], ch["source"] or "manual", db.now()))
        con.execute("UPDATE pending_changes SET status='approved', checker_id=?, decided_at=? WHERE id=?",
                    (me["id"], db.now(), chid))
        db.audit(con, f"approved_{ch['kind']}", {"change_id": chid, "account_id": aid,
                                                 "maker": ch["maker"]}, me["username"])
    return back(f"/accounts/{aid}")


@app.post("/changes/{chid}/reject")
def reject_change(request: Request, chid: int, note: str = Form("")):
    me = auth.require(request, "approve")
    with db.connect() as con:
        ch = _get_change(con, chid)
        if ch["status"] != "pending" or ch["maker_id"] == me["id"]:
            return error(request, "This change cannot be rejected by you.", f"/changes/{chid}")
        con.execute("UPDATE pending_changes SET status='rejected', checker_id=?, decided_at=?, note=? WHERE id=?",
                    (me["id"], db.now(), note.strip(), chid))
        db.audit(con, f"rejected_{ch['kind']}", {"change_id": chid, "note": note.strip()}, me["username"])
    return back(f"/accounts/{ch['account_id']}")


@app.post("/changes/{chid}/cancel")
def cancel_change(request: Request, chid: int):
    me = request.state.user
    with db.connect() as con:
        ch = _get_change(con, chid)
        if ch["status"] != "pending" or ch["maker_id"] != me["id"]:
            return error(request, "Only the maker can cancel a pending change.", f"/changes/{chid}")
        con.execute("UPDATE pending_changes SET status='cancelled', decided_at=? WHERE id=?", (db.now(), chid))
        db.audit(con, f"cancelled_{ch['kind']}", {"change_id": chid}, me["username"])
    return back(f"/accounts/{ch['account_id']}")


# ---------- statements ----------

@app.get("/statement", response_class=HTMLResponse)
def statement_screen(request: Request, acct: str = "", date_from: str = "", date_to: str = ""):
    """Account statement generation (ACSTMT): validate the account, then generate."""
    auth.require(request, "statement")
    ctx = {"acct": acct.strip(), "date_from": date_from, "date_to": date_to, "a": None, "c": None, "msg": None}
    if ctx["acct"]:
        with db.connect() as con:
            a = con.execute("SELECT * FROM accounts WHERE account_number=?", (ctx["acct"],)).fetchone()
            c = con.execute("SELECT * FROM customers WHERE id=?", (a["customer_ref"],)).fetchone() if a else None
        if not a:
            ctx["msg"] = f"Account {ctx['acct']} not found."
        else:
            ctx.update(a=a, c=c)
            if date_from and date_to:
                try:
                    if parse_date(date_from) > parse_date(date_to):
                        ctx["msg"] = "Start date is after end date."
                except ValueError as e:
                    ctx["msg"] = str(e)
    return page(request, "statement_screen.html", **ctx)


@app.get("/accounts/{aid}/statement")
def statement_pdf(request: Request, aid: int, date_from: str, date_to: str, preview: int = 0):
    auth.require(request, "statement")
    try:
        if preview:
            data = statement.build(aid, date_from, date_to)
            return HTMLResponse(statement.render_html(data))
        pdf, data = statement.render_pdf(aid, date_from, date_to, username=uname(request))
    except ValueError as e:
        return error(request, str(e), f"/accounts/{aid}")
    except statement.PdfEngineMissing:
        return error(request, "The PDF engine (WeasyPrint) can't find the Pango/GTK libraries on this computer. "
                     "On Windows, install MSYS2, run 'pacman -S mingw-w64-x86_64-pango', and set "
                     "WEASYPRINT_DLL_DIRECTORIES=C:\\msys64\\mingw64\\bin. See the README. "
                     "Meanwhile, use Preview to see the statement on screen.", f"/accounts/{aid}")
    name = f"{'UAT_' if data['uat'] else ''}Statement-{data['period_from']}-till-{data['period_to']}.pdf"
    return Response(pdf, media_type="application/pdf",
                    headers={"Content-Disposition": f'inline; filename="{name}"'})


@app.get("/audit", response_class=HTMLResponse)
def audit_log(request: Request):
    auth.require(request, "audit")
    with db.connect() as con:
        logs = con.execute("SELECT * FROM audit_log ORDER BY id DESC LIMIT 500").fetchall()
    return page(request, "audit.html", logs=logs)
