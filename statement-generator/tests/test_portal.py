"""Logins, roles, maker-checker and the production lock, through the web app."""
import importlib
import os
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
PW = "Passw0rd-123"


def make_app(mode):
    os.environ["STATEMENT_MODE"] = mode
    os.environ["COOKIE_SECURE"] = "0"  # test client uses plain http
    os.environ["STATEMENT_DB"] = str(Path(tempfile.mkdtemp()) / "p.db")
    import app.config, app.db, app.auth, app.statement, app.main
    for m in (app.config, app.db, app.auth, app.statement, app.main):
        importlib.reload(m)
    app.db.init_db()
    for name, role in [("admin", "admin"), ("maker", "maker"), ("checker", "checker"), ("viewer", "viewer")]:
        app.auth.create_user(name, PW, role, must_change=False)
    return app


def client(app_pkg, user):
    c = TestClient(app_pkg.main.app)
    r = c.post("/login", data={"username": user, "password": PW}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/"
    return c


@pytest.fixture
def uat():
    return make_app("UAT")


def setup_account(c):
    c.post("/customers", data={"customer_id": "C1", "name": "TEST"})
    c.post("/customers/1/accounts", data={"account_number": "111", "branch_code": "1001",
                                          "opening_balance": "25000"})


def test_login_required_and_bad_password(uat):
    c = TestClient(uat.main.app)
    assert c.get("/", follow_redirects=False).headers["location"] == "/login"
    r = c.post("/login", data={"username": "maker", "password": "wrong-pass-1"})
    assert "Invalid username or password" in r.text


def test_lockout_after_five_failures(uat):
    c = TestClient(uat.main.app)
    for _ in range(5):
        c.post("/login", data={"username": "viewer", "password": "nope-nope-1"})
    r = c.post("/login", data={"username": "viewer", "password": PW})
    assert "locked" in r.text


def test_must_change_password(uat):
    uat.auth.create_user("newbie", PW, "viewer")
    c = TestClient(uat.main.app)
    c.post("/login", data={"username": "newbie", "password": PW})
    assert c.get("/", follow_redirects=False).headers["location"] == "/password"


def test_maker_checker_flow(uat):
    m, k, v = client(uat, "maker"), client(uat, "checker"), client(uat, "viewer")
    setup_account(m)
    # viewer cannot propose, checker cannot create customers
    assert v.post("/accounts/1/transactions", data={"txn_date": "01-09-2026", "particulars": "X",
                                                    "deposit": "10"}).status_code == 403
    assert k.post("/customers", data={"customer_id": "C2", "name": "Y"}).status_code == 403
    # maker imports; nothing in ledger until approved
    with open(ROOT / "sample_data/demo_ledger.csv", "rb") as f:
        r = m.post("/accounts/1/import", files={"file": ("demo.csv", f, "text/csv")}, follow_redirects=False)
    chid = int(r.headers["location"].rsplit("/", 1)[1])
    with uat.db.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 0
    # maker cannot approve own change
    assert "cannot approve your own" in m.post(f"/changes/{chid}/approve").text or \
        m.post(f"/changes/{chid}/approve").status_code == 403
    assert k.post(f"/changes/{chid}/approve", follow_redirects=False).status_code == 303
    with uat.db.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 10
        actions = [r[0] for r in con.execute("SELECT action FROM audit_log")]
        assert "proposed_import" in actions and "approved_import" in actions
        # audit log is append-only
        with pytest.raises(Exception):
            con.execute("DELETE FROM audit_log")
    # viewer can still get a statement
    r = v.get("/accounts/1/statement?date_from=01-09-2026&date_to=31-10-2026")
    assert r.status_code == 200 and r.content[:4] == b"%PDF"


def test_reject_and_delete_flow(uat):
    m, k = client(uat, "maker"), client(uat, "checker")
    setup_account(m)
    m.post("/accounts/1/transactions", data={"txn_date": "01-09-2026", "particulars": "BY CASH", "deposit": "500"})
    k.post("/changes/1/approve")
    m.post("/transactions/1/delete")
    k.post("/changes/2/reject", data={"note": "keep it"})
    with uat.db.connect() as con:
        assert con.execute("SELECT COUNT(*) FROM transactions").fetchone()[0] == 1
        assert con.execute("SELECT status FROM pending_changes WHERE id=2").fetchone()[0] == "rejected"


def test_only_admin_manages_users(uat):
    assert client(uat, "checker").get("/users").status_code == 403
    a = client(uat, "admin")
    assert a.post("/users", data={"username": "x1", "role": "viewer", "password": PW},
                  follow_redirects=False).status_code == 303


def test_production_lock():
    prod = make_app("PROD")
    a = client(prod, "admin")
    assert a.post("/customers", data={"customer_id": "C1", "name": "T"}).status_code == 403
    with prod.db.connect() as con:  # simulate data loaded from CBS
        con.execute("INSERT INTO customers(customer_id,name) VALUES ('C1','T')")
        con.execute("INSERT INTO accounts(customer_ref,account_number) VALUES (1,'111')")
    for url, kw in [("/accounts/1/transactions", {"data": {"txn_date": "01-09-2026", "particulars": "X", "deposit": "1"}}),
                    ("/accounts/1/import", {"files": {"file": ("a.csv", b"date,particulars,deposit\n", "text/csv")}}),
                    ("/customers/1/edit", {"data": {"name": "Z"}})]:
        r = a.post(url, **kw)
        assert r.status_code == 403 and "core banking" in r.text
    assert "Manual entry and file imports are disabled" in a.get("/accounts/1").text
    r = a.get("/accounts/1/statement?date_from=01-09-2026&date_to=31-10-2026")
    assert r.content[:4] == b"%PDF"


def test_all_pages_render_for_each_role(uat):
    m, k = client(uat, "maker"), client(uat, "checker")
    setup_account(m)
    m.post("/accounts/1/transactions", data={"txn_date": "01-09-2026", "particulars": "BY CASH", "deposit": "500"})
    with open(ROOT / "sample_data/demo_ledger.csv", "rb") as f:
        m.post("/accounts/1/import", files={"file": ("demo.csv", f, "text/csv")})
    for role in ("admin", "maker", "checker", "viewer"):
        c = client(uat, role)
        for url in ("/", "/customers", "/customers?q=TEST", "/ledger?acct=111", "/statement",
                    "/statement?acct=111&date_from=01-09-2026&date_to=30-09-2026", "/customers/1", "/accounts/1", "/changes", "/changes/1", "/changes/2",
                    "/changes?status=approved", "/password"):
            r = c.get(url)
            assert r.status_code == 200, (role, url, r.text[:300])
    assert "Approve" in k.get("/changes/2").text
    assert "Approve" not in m.get("/changes/2").text
    assert "Transaction entry" in m.get("/accounts/1").text
    assert "Transaction entry" not in client(uat, "viewer").get("/accounts/1").text


def test_menu_codes(uat):
    v = client(uat, "viewer")
    assert v.get("/menu?code=haclinq", follow_redirects=False).headers["location"] == "/ledger"
    assert v.get("/menu?code=ACSTMT", follow_redirects=False).headers["location"] == "/statement"
    assert "Invalid menu option" in v.get("/menu?code=NOPE").text
    assert "not authorised" in v.get("/menu?code=USRMNT").text
    home = v.get("/").text
    assert "ACSTMT" in home and "USRMNT" not in home
    assert "USRMNT" in client(uat, "admin").get("/").text
