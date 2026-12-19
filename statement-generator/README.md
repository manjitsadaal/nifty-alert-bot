# Statement Generator (UAT)

Web portal for keeping customer ledgers and generating account statements as PDF.

## Features
- Customers and accounts (customer details, account type, branch, IFSC, opening balance).
- Ledger entry by hand, or import from **PDF statement**, **Excel (.xlsx)** or **CSV**.
- Every import goes to a **review screen** first: running balance is recomputed and any row that
  does not match the file is highlighted; account-number mismatch and possible duplicates are flagged.
- Statement PDF for any date range: header, customer block, opening balance, transactions,
  closing balance, page total, grand total, "Page X of Y", multi-page with brought/carried forward.
- **UAT mode** (default): red banner and diagonal "UAT SPECIMEN – NOT VALID" watermark on every page,
  separate database (`data/statements_uat.db`). Mode is set only by the `STATEMENT_MODE`
  environment variable, never from the UI.
- Audit log of every add, delete, import and generated statement.

## Run
```bash
pip install -r requirements.txt
python seed_demo.py      # optional: load a fictional demo customer
python run.py            # open http://127.0.0.1:8000
```
Tests: `python -m pytest -q tests`

## Import formats
- **CSV / Excel** – header row with: `date, particulars, withdrawal, deposit` (optional `branch, balance`).
  Dates `dd-mm-yyyy`, `dd/mm/yyyy` or `yyyy-mm-dd`. Balance may end in `Cr`/`Dr`.
- **PDF** – text-based statements in the supported layout
  (`DATE BRANCH PARTICULARS WITHDRAWALS DEPOSITS BALANCE`). Scanned PDFs are rejected for now.

## Branding
`config/bank.json` holds bank name, contact lines, header colour and optional logo path.
It ships with neutral placeholder values. Real branding should only be configured by the bank's
authorised deployment.

## Data rules for UAT
Use fictional or masked data only. Do not load real customer records into UAT.
