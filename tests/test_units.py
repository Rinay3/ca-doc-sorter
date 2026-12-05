import csv
from pathlib import Path

import pytest

from conftest import FIXTURES


def test_gstin_checksum():
    from casorter.engine import gstin_checksum_ok

    for real in ("27AAPFU0939F1ZV", "29AAGCB7383J1Z4", "07AAGFF2194N1Z1"):
        assert gstin_checksum_ok(real)
    assert not gstin_checksum_ok("27AAPFU0939F1ZW")
    assert not gstin_checksum_ok("24ABCDE1234F1Z5")  # made-up test GSTIN


def test_bank_account_is_not_a_total():
    from casorter.engine import extract_total_amount

    text = "GRAND TOTAL (INR)\nA/c 50200011223344\n33,512.00"
    assert extract_total_amount(text) == "33512.00"


def test_tax_cross_check_with_freight_and_lost_cgst():
    from casorter.engine import tax_cross_check

    ok, msg = tax_cross_check("Taxable Value 44,350.00\nCGST 3,376.75\nSGST 3,376.75\nFreight / Packing 450.00\n"
                              "Round Off +0.50\nGRAND TOTAL 51,554.00", 51554.0)
    assert ok and "other charges" in msg
    ok, _ = tax_cross_check("Taxable Value 5,440.00\ncast 489.60\nsGsT 489.60\nRound Off -0.20", 6419.0)
    assert ok  # OCR read CGST as 'cast'; CGST == SGST pairing fixes it
    ok, _ = tax_cross_check("Taxable Value 100.00\nIGST 18.00", 150.0)
    assert not ok


def test_direction_votes(firm):
    from casorter.engine import invoice_direction

    c = "CL004_XYZ_Industrial_and_Trading_Co"
    sales = "XYZ Industrial & Trading Co.\nGSTIN: 27AAACX9876M1Z3\nTAX INVOICE\nBILL TO: Sahyadri Auto\nGRAND TOTAL 1,000.00"
    purchase = "Apex Steels & Alloys Pvt Ltd\nTAX INVOICE\nBILL TO:\nXYZ Industrial & Trading Co.\nGSTIN: 27AAACX9876M1Z3"
    scrambled = "| GSTIN: 27AAACX9876M1Z3\nApex Steels & Alloys Pvt Ltd\nBILL TO:\nXYZ Industrial & Trading Co."
    assert invoice_direction(sales, c)[0] == "Sales Invoice"
    assert invoice_direction(purchase, c)[0] == "Purchase or Expense Invoice"
    assert invoice_direction(scrambled, c)[0] == "Purchase or Expense Invoice"  # name + issuer beat GSTIN position


def test_client_from_gstin_when_misfiled(firm):
    from casorter.engine import resolve_client

    owner, note, review = resolve_client("Apex Steels\nBILL TO XYZ\nGSTIN 27AAACX9876M1Z3", "CL003_ABC_Enterprises_Pvt_Ltd")
    assert owner == "CL004_XYZ_Industrial_and_Trading_Co" and not review and "GSTIN" in note


def test_einvoice_qr():
    from casorter.engine import read_einvoice_qr

    q = read_einvoice_qr(FIXTURES / "bills" / "einvoice_test.pdf")
    assert q and q["SellerGstin"] == "27AAACX9876M1Z3" and float(q["TotInvVal"]) == 59000.0


def test_register_upgrade_keeps_rows(firm):
    from casorter import engine as cs

    old = ["timestamp", "client", "filename", "category", "confidence", "gstins_found", "invoice_date",
           "total_amount", "saved_path"]
    with open(cs.REGISTER_CSV, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f)
        w.writerow(old)
        w.writerow(["2026-12-01T10:00:00", "CL003", "a.pdf", "Sales Invoice", "0.97", "", "", "10.00", "/x/a.pdf"])
    cs.ensure_register()
    rows = list(csv.DictReader(open(cs.REGISTER_CSV, encoding="utf-8")))
    assert rows[0]["filename"] == "a.pdf" and "validation" in rows[0]
    assert list(Path(cs.FIRM_ROOT).glob("extracted_invoice_register.before_*.csv"))


def test_settings_api_validation(firm, tmp_path, monkeypatch):
    from casorter import config
    from casorter.runtime import Engine
    from casorter.server import create_app

    monkeypatch.setenv("CA_FIRM_ROOT", str(firm))
    client = create_app(Engine()).test_client()
    assert client.post("/api/settings", json={"financial_year": "2026-28"}).status_code == 400
    assert client.post("/api/settings", json={"confidence_threshold": 2}).status_code == 400
    r = client.post("/api/settings", json={"firm_root": str(tmp_path / "Other"), "financial_year": "2027-28"})
    assert r.status_code == 200
    assert config.load()["financial_year"] == "2027-28" and (tmp_path / "Other" / "01_Client_Intake").exists()


def test_path_traversal_blocked(firm, monkeypatch):
    from casorter.runtime import Engine
    from casorter.server import create_app

    monkeypatch.setenv("CA_FIRM_ROOT", str(firm))
    client = create_app(Engine()).test_client()
    assert client.get("/api/file?path=/etc/passwd").status_code == 403
    assert client.get(f"/api/file?path={firm}/../../etc/passwd").status_code == 403


def test_instance_lock(tmp_path, monkeypatch):
    import subprocess
    import sys

    from casorter import config, runtime

    monkeypatch.setattr(config, "app_dir", lambda: tmp_path)
    assert runtime.acquire_instance_lock()
    code = ("import sys; sys.path.insert(0, %r); from casorter import config, runtime; "
            "config.app_dir = lambda: __import__('pathlib').Path(%r); print(runtime.acquire_instance_lock())"
            % (str(Path(__file__).resolve().parent.parent), str(tmp_path)))
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip()
    assert out == "False"


@pytest.mark.parametrize("fy,start", [("2026-27", 2026), ("2030-31", 2030)])
def test_configure_financial_year(tmp_path, fy, start):
    from casorter import engine as cs

    cs.configure(tmp_path, fy)
    assert cs.FINANCIAL_YEAR == f"FY_{fy}" and cs.FY_START.year == start and cs.FY_END.year == start + 1
