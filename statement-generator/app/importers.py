"""Turn uploaded files into ledger rows for review.

Every importer returns a dict:
    {"opening_balance": paise or None, "rows": [row, ...], "header": {...}}
row = {"date": "dd-mm-yyyy", "branch": str, "particulars": str,
       "withdrawal": paise, "deposit": paise, "balance": paise or None}
Nothing is saved here; the review step decides.
"""
import csv
import io
import re

import pdfplumber

from .money import dmy, parse_date, to_paise

# ---------- CSV / Excel ----------

COLUMN_ALIASES = {
    "date": {"date", "txn date", "transaction date", "value date"},
    "branch": {"branch", "branch code", "br"},
    "particulars": {"particulars", "description", "narration", "details"},
    "withdrawal": {"withdrawal", "withdrawals", "debit", "dr", "withdrawal amt"},
    "deposit": {"deposit", "deposits", "credit", "cr", "deposit amt"},
    "balance": {"balance", "closing balance"},
}


def _map_header(header):
    mapping = {}
    for idx, name in enumerate(header):
        key = str(name or "").strip().lower()
        for field, aliases in COLUMN_ALIASES.items():
            if key in aliases and field not in mapping:
                mapping[field] = idx
    missing = {"date", "particulars"} - mapping.keys()
    if missing or not ({"withdrawal", "deposit"} & mapping.keys()):
        raise ValueError(
            "File needs columns: date, particulars, withdrawal and/or deposit "
            f"(optional: branch, balance). Found: {list(header)}")
    return mapping


def _balance_cell(v):
    if v is None or str(v).strip() == "":
        return None
    s = str(v).strip()
    neg = s.upper().endswith("DR")
    s = re.sub(r"\s*(CR|DR)$", "", s, flags=re.I)
    p = to_paise(s)
    return -p if neg else p


def _rows_from_table(table):
    table = [r for r in table if any(str(c or "").strip() for c in r)]
    if not table:
        raise ValueError("File is empty.")
    m = _map_header(table[0])
    rows = []
    for line_no, r in enumerate(table[1:], start=2):
        def get(f):
            i = m.get(f)
            return r[i] if i is not None and i < len(r) else None
        try:
            rows.append({
                "date": dmy(parse_date(get("date"))),
                "branch": str(get("branch") or "").strip(),
                "particulars": str(get("particulars") or "").strip(),
                "withdrawal": to_paise(get("withdrawal")),
                "deposit": to_paise(get("deposit")),
                "balance": _balance_cell(get("balance")),
            })
        except ValueError as e:
            raise ValueError(f"Row {line_no}: {e}")
    return {"opening_balance": None, "rows": rows, "header": {}}


def from_csv(data: bytes):
    text = data.decode("utf-8-sig")
    return _rows_from_table(list(csv.reader(io.StringIO(text))))


def from_excel(data: bytes):
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    ws = wb.worksheets[0]
    return _rows_from_table([list(r) for r in ws.iter_rows(values_only=True)])


# ---------- PDF (bank statement layout) ----------

AMT = r"-?[\d,]+\.\d{2}"
ROW_RE = re.compile(
    rf"^(\d{{2}}-\d{{2}}-\d{{4}})\s+(?:(\d+)\s+)?(.*?)\s+({AMT})\s+({AMT})\s+({AMT})\s*(Cr|Dr)?\s*$")
OPENING_RE = re.compile(rf"Opening Balance\s*:\s*({AMT}|-?[\d,]+(?:\.\d+)?)", re.I)
HEADER_RES = {
    "account_number": re.compile(r"A/C Number:\s*(\S+)"),
    "customer_id": re.compile(r"Customer Id:\s*(\S+)"),
    "period_from": re.compile(r"(\d{2}-\d{2}-\d{4})\s+(?:to\s+)?\d{2}-\d{2}-\d{4}"),
}


def from_pdf(data: bytes):
    """Read a text-based statement PDF in the bank's layout.

    Scanned PDFs have no text layer; they are rejected with a clear message
    (OCR can be added later, behind the same review step).
    """
    lines = []
    with pdfplumber.open(io.BytesIO(data)) as pdf:
        for page in pdf.pages:
            # Drop watermark text (rotated or very large) so it cannot mix into rows.
            page = page.filter(lambda o: o.get("object_type") != "char"
                               or (o.get("upright", True) and o.get("size", 0) < 18))
            lines.extend((page.extract_text() or "").splitlines())
    if not any(l.strip() for l in lines):
        raise ValueError("This PDF has no readable text (probably scanned). "
                         "Use a digital PDF or an Excel/CSV export.")
    text = "\n".join(lines)
    header = {k: (m.group(1) if (m := r.search(text)) else None) for k, r in HEADER_RES.items()}
    om = OPENING_RE.search(text)
    opening = to_paise(om.group(1)) if om else None

    rows = []
    for line in lines:
        m = ROW_RE.match(line.strip())
        if not m:
            continue
        d, br, part, wd, dep, bal, crdr = m.groups()
        b = to_paise(bal)
        rows.append({
            "date": d, "branch": br or "", "particulars": part.strip(),
            "withdrawal": to_paise(wd), "deposit": to_paise(dep),
            "balance": -b if crdr == "Dr" else b,
        })
    if not rows:
        raise ValueError("No transaction rows found. The PDF layout may differ from the "
                         "supported statement format.")
    return {"opening_balance": opening, "rows": rows, "header": header}


def parse_upload(filename: str, data: bytes):
    name = filename.lower()
    if name.endswith(".pdf"):
        return from_pdf(data), "pdf"
    if name.endswith((".xlsx", ".xlsm")):
        return from_excel(data), "excel"
    if name.endswith(".csv"):
        return from_csv(data), "csv"
    raise ValueError("Supported files: .pdf, .xlsx, .csv")


def check_balances(opening, rows):
    """Recompute running balance; flag rows where the file's balance disagrees."""
    issues = []
    bal = opening
    for i, r in enumerate(rows):
        if bal is not None:
            bal = bal - r["withdrawal"] + r["deposit"]
        r["computed_balance"] = bal
        r["ok"] = r.get("balance") is None or bal is None or r["balance"] == bal
        if not r["ok"]:
            issues.append(i)
        if bal is None and r.get("balance") is not None:
            bal = r["balance"]  # no opening known: chain from the file's first balance
            r["computed_balance"] = bal
    return issues
