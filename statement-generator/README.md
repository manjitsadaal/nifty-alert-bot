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
- **Logins and roles** – admin, maker, checker, viewer. Passwords hashed with scrypt, minimum
  10 characters, forced change at first login and after an admin reset. 5 failed logins lock the
  user for 15 minutes. Sessions end after 15 minutes idle or 8 hours (`SESSION_IDLE_MINUTES`,
  `SESSION_MAX_HOURS`). Cookies are HttpOnly, SameSite=Strict, and Secure in PROD.
- **Maker-checker** – every ledger change (manual entry, delete, file import) waits in
  *Approvals* until a checker approves it. Nobody can approve their own change.
- **Production lock** – with `STATEMENT_MODE=PROD`, adding or editing customers, accounts and
  ledger entries, and all PDF/Excel/CSV imports, are disabled. Ledger data must come from core
  banking (CBS). Demo data cannot be loaded in PROD.
- **Audit log** – every login, change, approval and generated statement, with username.
  The table is append-only (database triggers block edits and deletes).

| Role    | View & statements | Customers/accounts | Propose ledger changes | Approve | Users | Audit log |
|---------|:-:|:-:|:-:|:-:|:-:|:-:|
| viewer  | yes | | | | | |
| maker   | yes | yes | yes | | | |
| checker | yes | | | yes | | yes |
| admin   | yes | yes | yes | yes | yes | yes |

## Run
```bash
pip install -r requirements.txt
python manage.py create-user admin --role admin   # first admin (asks for password)
python seed_demo.py      # optional, UAT only: load a fictional demo customer
python run.py            # open http://127.0.0.1:8000
```
Tests: `python -m pytest -q tests`

## Windows: PDF engine setup

WeasyPrint needs the Pango libraries, which Windows doesn't have. Without them, PDF download fails (HTML preview still works).

1. Install MSYS2 from https://www.msys2.org (default folder `C:\msys64`).
2. Open the "MSYS2 MINGW64" shell and run: `pacman -S mingw-w64-x86_64-pango`
3. In PowerShell, before `python run.py`:
   `$env:WEASYPRINT_DLL_DIRECTORIES = "C:\msys64\mingw64\bin"`
   (or set it permanently under System Properties > Environment Variables).
4. Check with: `python -m weasyprint --info`

## Import formats
- **CSV / Excel** – header row with: `date, particulars, withdrawal, deposit` (optional `branch, balance`).
  Dates `dd-mm-yyyy`, `dd/mm/yyyy` or `yyyy-mm-dd`. Balance may end in `Cr`/`Dr`.
- **PDF** – text-based statements in the supported layout
  (`DATE BRANCH PARTICULARS WITHDRAWALS DEPOSITS BALANCE`). Scanned PDFs are rejected for now.

## Branding
**Bank logo and name:** save the logo as `config/logo.png` or `config/logo.jpg` (PNG, JPG or SVG; a wide logo works best),
then create `config/bank.local.json` with the bank's own values, for example
`{"bank_name": "...", "logo_path": "config/logo.jpg"}`, and restart. Values there override `config/bank.json`.
`bank.local.json` and `config/logo.*` are git-ignored, so real branding never goes into the repository. The logo then appears in the
portal's top bar, on the sign-in page and in the statement PDF header.

`config/bank.json` holds bank name, contact lines, header colour and optional logo path.
It ships with neutral placeholder values. Real branding should only be configured by the bank's
authorised deployment.

## Data rules for UAT
Use fictional or masked data only. Do not load real customer records into UAT.
