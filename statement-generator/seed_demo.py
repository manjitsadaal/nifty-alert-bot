"""Load a fictional demo customer for UAT. No real customer data."""
from app import db
from app.config import is_uat

if not is_uat():
    raise SystemExit("Demo data can only be loaded in UAT mode.")
from app.importers import from_csv
from app.money import to_paise

db.init_db()
with db.connect() as con:
    if con.execute("SELECT 1 FROM customers WHERE customer_id='DEMO0001'").fetchone():
        print("Demo data already loaded.")
        raise SystemExit
    cid = con.execute(
        "INSERT INTO customers(customer_id,name,address1,address2,city,state,country,mobile,email,joint_with) "
        "VALUES ('DEMO0001','MR. TEST CUSTOMER','HOUSE NO 1, DEMO STREET','DEMO VILLAGE','DEMO CITY-000000',"
        "'PUNJAB','INDIA','XXXXXX0000','TXXXXX@EXAMPLE.TEST',',')").lastrowid
    aid = con.execute(
        "INSERT INTO accounts(customer_ref,account_number,account_type,open_date,status,od_limit,branch_name,"
        "branch_code,ifsc,opening_balance) VALUES (?,?,?,?,?,?,?,?,?,?)",
        (cid, "999900000000001", "SB A/C", "2020-01-15", "Active", "NA", "DEMO BRANCH", "1001",
         "DEMO0000001", to_paise("25000.00"))).lastrowid
    for r in from_csv(open("sample_data/demo_ledger.csv", "rb").read())["rows"]:
        d, m, y = r["date"].split("-")
        con.execute("INSERT INTO transactions(account_id,txn_date,branch_code,particulars,withdrawal,deposit,source,created_at) "
                    "VALUES (?,?,?,?,?,?,?,?)", (aid, f"{y}-{m}-{d}", r["branch"], r["particulars"],
                                                 r["withdrawal"], r["deposit"], "seed", db.now()))
    db.audit(con, "demo_seeded", {"account": "999900000000001"})
print("Demo customer loaded.")
