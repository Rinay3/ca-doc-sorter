"""Synthetic documents used by the self-test (fictional names and GSTINs)."""
from __future__ import annotations

from pathlib import Path


def sales_invoice_pdf(path: Path, seller: str = "SAMPLE CLIENT A TRADERS") -> Path:
    import pymupdf

    lines = [
        (seller, 18), ("Shop 12, Ring Road Textile Market, Surat, Gujarat 395002", 9),
        ("GSTIN: 24ABCDE1234F1Z5    State: Gujarat (24)", 9), ("TAX INVOICE", 16),
        ("Invoice No: INV/2026-27/0147", 10), ("Invoice Date: 15/11/2026", 10),
        ("Place of Supply: Maharashtra (27)", 10), ("Bill To:", 10),
        ("Shree Ganesh Garments Pvt Ltd, Bhiwandi, Maharashtra 421302", 10),
        ("Buyer GSTIN: 27PQRST6789K1Z3", 10),
        ("1   Printed Polyester Fabric    5407    400   250.00     1,00,000.00", 10),
        ("2   Cotton Saree (Unstitched)   5208    50    700.00     35,000.00", 10),
        ("Taxable Value:  1,35,000.00", 10), ("IGST @ 5%:  6,750.00", 10),
        ("Grand Total (Rs.):  1,41,750.00", 12),
    ]
    doc = pymupdf.open()
    page = doc.new_page(width=595, height=842)
    y = 50
    for text, size in lines:
        page.insert_text((50, y), text, fontsize=size)
        y += size + 10
    path.parent.mkdir(parents=True, exist_ok=True)
    doc.save(path)
    doc.close()
    return path


def text_image(text: str = "TAX INVOICE GRAND TOTAL 1,41,750"):
    """RGB numpy image with one line of text, for an OCR smoke test."""
    import numpy as np
    import pymupdf

    doc = pymupdf.open()
    page = doc.new_page(width=420, height=120)
    page.insert_text((20, 60), text, fontsize=16)
    pix = page.get_pixmap(dpi=200)
    doc.close()
    return np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)[:, :, :3].copy()
