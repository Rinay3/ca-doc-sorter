# CA Doc Sorter

Local, offline document sorter for Indian CA practices. Runs on **Windows** and **macOS** (Apple Silicon and Intel).
Client documents never leave the computer.

Drop a client's bills, statements and notices into `01_Client_Intake/<client>/` (or the dashboard) and the app:

1. **Reads** them — native PDF text, or PaddleOCR for scans and phone photos (auto-rotates sideways pages).
2. **Finds the client** from the GSTIN or name printed on the document, even if it was dropped in the wrong folder.
3. **Classifies** — Bank Statement, 26AS/AIS/TIS, GST Return, Purchase/Expense Invoice, Sales Invoice, Salary Slip/Form 16,
   PAN/Aadhaar/KYC, Tax/GST Notice. Sales vs purchase is decided by three signals that must agree
   (issuer line, Bill-To block, GSTIN position); disagreement goes to review instead of being guessed.
4. **Checks invoices** before filing: GSTIN check digit, total = taxable + GST (+ freight/round-off), invoice date in the FY,
   e-invoice QR (seller, buyer, invoice no., date, total straight from the signed IRN QR).
   Credit notes, RCM and export bills are tagged.
5. **Files** into `02_Client_Records/<client>/FY_<year>/<category>/` (never overwrites) and logs every document to
   `extracted_invoice_register.csv`. Anything uncertain goes to `Needs_Review` for a human.

A local dashboard (`http://127.0.0.1:8765`, reachable only from the same computer) shows what happened and lets you
review, re-file, upload, manage clients and change settings.

## Install (staff)

Download the installer for your computer from the repository's **Releases** (or the latest **Actions** run):

| Computer | File |
|---|---|
| Windows 10/11 (64-bit) | `CA-Doc-Sorter-<version>-Windows-Setup.exe` |
| Mac with Apple chip (M1–M4) | `CA-Doc-Sorter-<version>-macOS-arm64.dmg` |
| Mac with Intel chip | `CA-Doc-Sorter-<version>-macOS-x86_64.dmg` |

The installers are not yet code-signed, so the first launch shows a warning once:
* **Windows:** "Windows protected your PC" → **More info → Run anyway**.
* **Mac:** open the app once, then **System Settings → Privacy & Security → Open Anyway**.

On first launch the app downloads its OCR and Laya models once (internet needed, ~0.5 GB); after that it works offline.
It lives in the tray (Windows) / menu bar (Mac) and can start at login.

## AI engine per computer

| Computer | OCR | Laya (extra vote) |
|---|---|---|
| Mac, Apple Silicon | PaddleOCR | Laya-MLX on the GPU (falls back to MNN) |
| Mac, Intel | PaddleOCR 3.0 (last Paddle for Intel) | not available — MNN's Intel package ships the wrong CPU library; rules + checks only |
| Windows | PaddleOCR | Laya-MNN |

The rules + client lookup + checks do most of the work: the regression test runs with Laya switched **off** and
must still file every bill correctly.

## Settings

Dashboard → **Settings**: firm drive folder, financial year, auto-file threshold (default 0.85), GSTIN check
(`warn` while testing with made-up GSTINs, `strict` for real clients), Laya engine, start at login.
Stored in `%APPDATA%\CADocSorter\settings.json` (Windows) or `~/Library/Application Support/CADocSorter/` (Mac).
Optional `client_master.csv` in the firm drive (`client_folder,gstins,aliases`) — editable in the **Clients** tab.

## Develop

```bash
python -m venv .venv && . .venv/bin/activate        # Windows: .venv\Scripts\activate
pip install -r requirements-dev.txt
python -m casorter                                   # run from source
python -m casorter --selftest                        # OCR + Laya + one full sort
CA_OCR_ENGINE=tesseract python -m pytest tests       # regression: 31 test bills + unit tests
python packaging/build.py                            # desktop app via PyInstaller (on the target OS)
```

`tests/fixtures/bills/` holds 31 fictional test bills (made-up companies and GSTINs) with expected results in
`tests/fixtures/expected.csv`. Add a bill there whenever the sorter gets one wrong.

GitHub Actions (`.github/workflows/build.yml`) runs the tests, builds the app on Windows, Apple Silicon and Intel
Macs, **self-tests the built app on each** (OCR + Laya + a full sort), and produces the installers.
Push a tag like `v1.0.0` to publish them as a Release.

## Layout

```
casorter/engine.py     OCR, client lookup, classification, checks, filing, register
casorter/laya.py       Laya backend per machine (MLX / MNN / off)
casorter/runtime.py    watcher, single-instance lock, logging, OS helpers
casorter/server.py     dashboard API      casorter/static/  dashboard page + icons
casorter/app.py        tray / menu-bar app, --selftest, --once
casorter/config.py     settings + per-OS folders
packaging/             PyInstaller build, Inno Setup (Windows), DMG (macOS)
```
