"""Sorting engine: OCR -> client lookup -> classification -> checks -> filing + register.

All paths and settings come from casorter.config via configure(); nothing is hard-coded to one
machine, so the same engine runs on Windows and macOS.
"""
from __future__ import annotations

import csv
import logging
import os
import re
import shutil
import sys
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# --------------------------------------------------------------------------- #
# Configuration
# --------------------------------------------------------------------------- #
FIRM_ROOT = Path.home() / "CA_Firm_Drive"
INTAKE_DIR = FIRM_ROOT / "01_Client_Intake"
RECORDS_DIR = FIRM_ROOT / "02_Client_Records"
REGISTER_CSV = FIRM_ROOT / "extracted_invoice_register.csv"
CLIENT_MASTER = FIRM_ROOT / "client_master.csv"  # optional: client_folder,gstins,aliases
FY_LABEL = "2026-27"
FINANCIAL_YEAR = "FY_2026-27"

CONFIDENCE_THRESHOLD = 0.85
CLASSIFY_CHARS = 1500
MIN_NATIVE_TEXT = 40
PDF_PAGES = 2
OCR_DPI = 200

SUPPORTED_EXT = {".pdf", ".jpg", ".jpeg", ".png", ".webp", ".tiff", ".tif", ".bmp"}
IMAGE_EXT = SUPPORTED_EXT - {".pdf"}
REVIEW_FOLDER = "Needs_Review"

# Category label -> (folder name, description given to the model)
CATEGORIES = {
    "Bank Statement": (
        "Bank_Statement",
        "bank account statement or passbook listing dated debit/credit transactions and running balance",
    ),
    "Form 26AS / AIS / TIS": (
        "Form_26AS_AIS_TIS",
        "Income-tax Form 26AS, Annual Information Statement (AIS) or Taxpayer Information Summary (TIS) showing TDS/TCS credits",
    ),
    "GST Return (GSTR-1 / 2B / 3B)": (
        "GST_Return",
        "GST return or statement such as GSTR-1, GSTR-2B, GSTR-3B filed or generated on the GST portal",
    ),
    "Purchase or Expense Invoice": (
        "Purchase_Expense_Invoice",
        "tax invoice or bill issued BY a supplier TO our client, i.e. a purchase or expense of our client",
    ),
    "Sales Invoice": (
        "Sales_Invoice",
        "tax invoice issued BY our client TO its customer, i.e. a sale made by our client",
    ),
    "Salary Slip / Form 16": (
        "Salary_Slip_Form16",
        "employee salary slip / payslip, or Form 16 TDS certificate on salary issued by an employer",
    ),
    "PAN / Aadhaar / KYC Document": (
        "KYC_PAN_Aadhaar",
        "identity or KYC document such as PAN card, Aadhaar card, passport, or address proof",
    ),
    "Tax or GST Notice": (
        "Tax_GST_Notice",
        "notice, intimation, order or demand from the Income Tax Department or GST department",
    ),
}
INVOICE_CATEGORIES = {"Purchase or Expense Invoice", "Sales Invoice"}

CSV_HEADER = [
    "timestamp", "client", "filename", "category", "confidence",
    "gstins_found", "invoice_date", "total_amount", "saved_path", "validation",
]

GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}\b")

log = logging.getLogger("casorter")


# --------------------------------------------------------------------------- #
# Text extraction (native PDF text + OCR)
# --------------------------------------------------------------------------- #
class OCREngine:
    """PaddleOCR when available, otherwise Tesseract. Both auto-rotate pages."""

    def __init__(self) -> None:
        self.name = None
        self._paddle = None
        self._paddle_v3 = False
        self.errors: Dict[str, str] = {}
        force = os.environ.get("CA_OCR_ENGINE", "").lower()
        if force != "tesseract":
            self._try_paddle()
        if self.name is None:
            self._try_tesseract()
        if self.name is None:
            raise RuntimeError("No OCR engine available: " + "; ".join(f"{k}: {v}" for k, v in self.errors.items()))
        log.info("OCR engine: %s", self.name)

    @staticmethod
    def _local_font() -> None:
        """PaddleX downloads a font (only used to draw preview images) from a server that can refuse
        connections; point it at a font every Mac/Windows PC already has instead."""
        if os.environ.get("PADDLE_PDX_LOCAL_FONT_FILE_PATH"):
            return
        windir = os.environ.get("WINDIR", r"C:\Windows")
        for f in ("/System/Library/Fonts/Supplemental/Arial Unicode.ttf", "/System/Library/Fonts/Supplemental/Arial.ttf",
                  "/Library/Fonts/Arial Unicode.ttf", os.path.join(windir, "Fonts", "arial.ttf"),
                  "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"):
            if os.path.isfile(f):
                os.environ["PADDLE_PDX_LOCAL_FONT_FILE_PATH"] = f
                return

    @staticmethod
    def _frozen_site_fix() -> None:
        """Paddle 3.0 (Intel Macs) builds a path from site.USER_SITE at import; inside the bundled
        app that is None and Paddle crashes ('sequence item 0: expected str ... NoneType')."""
        if getattr(sys, "frozen", False):
            import site

            if getattr(site, "USER_SITE", None) is None:
                site.USER_SITE = getattr(sys, "_MEIPASS", os.path.dirname(sys.executable))

    def _try_paddle(self) -> None:
        try:
            self._frozen_site_fix()
            self._local_font()
            os.environ.setdefault("DISABLE_MODEL_SOURCE_CHECK", "True")
            from paddleocr import PaddleOCR  # type: ignore
            import paddleocr  # type: ignore

            major = int(str(getattr(paddleocr, "__version__", "3")).split(".")[0])
            if major >= 3:
                import platform

                kwargs = {}
                if platform.machine().lower() in ("amd64", "x86_64", "x64"):
                    # oneDNN in Paddle 3.x can't run the current OCR models on CPU
                    # ("ConvertPirAttribute2RuntimeAttribute not support") - use the plain CPU path.
                    kwargs["enable_mkldnn"] = False
                opts = dict(lang="en", use_doc_orientation_classify=True,  # fixes 90/180/270 phone scans
                            use_doc_unwarping=False, use_textline_orientation=True)
                if str(getattr(paddleocr, "__version__", "")).startswith("3.0"):
                    # PaddleOCR 3.0 (Intel Macs): only models published on Hugging Face - the others
                    # come from a Baidu server that refuses downloads. PP-OCRv5 mobile reads English.
                    opts.pop("lang")
                    opts.update(text_detection_model_name="PP-OCRv5_mobile_det",
                                text_recognition_model_name="PP-OCRv5_mobile_rec",
                                use_textline_orientation=False)
                self._paddle = PaddleOCR(**opts, **kwargs)
                self._paddle_v3 = True
            else:
                self._paddle = PaddleOCR(lang="en", use_angle_cls=True, show_log=False)
            self.name = f"PaddleOCR {getattr(paddleocr, '__version__', '?')}"
        except Exception as exc:  # pragma: no cover - depends on platform wheels
            import traceback

            tb = " | ".join(l.strip() for l in traceback.format_exc().splitlines()[-12:])
            self.errors["paddleocr"] = f"{type(exc).__name__}: {exc} [trace: {tb[-1400:]}]"
            log.warning("PaddleOCR unavailable (%s); trying Tesseract.", exc)
            self._paddle = None

    def _try_tesseract(self) -> None:
        try:
            import pytesseract  # type: ignore

            pytesseract.get_tesseract_version()
            self.name = f"Tesseract {pytesseract.get_tesseract_version()}"
        except Exception as exc:
            self.errors["tesseract"] = f"{type(exc).__name__}: {exc}"
            log.error("Tesseract unavailable: %s", exc)

    def image_to_text(self, image) -> str:
        """`image` is an RGB numpy array."""
        if self._paddle is not None:
            return self._paddle_text(image)
        return self._tesseract_text(image)

    def _paddle_text(self, image) -> str:
        import cv2  # type: ignore

        bgr = cv2.cvtColor(image, cv2.COLOR_RGB2BGR)
        lines: List[str] = []
        if self._paddle_v3:
            for res in self._paddle.predict(bgr):
                texts = None
                try:
                    texts = res["rec_texts"]
                except Exception:
                    data = getattr(res, "json", None) or {}
                    texts = (data.get("res", data) or {}).get("rec_texts")
                lines.extend(texts or [])
        else:
            result = self._paddle.ocr(bgr, cls=True) or []
            for page in result:
                for item in page or []:
                    lines.append(item[1][0])
        return "\n".join(lines)

    @staticmethod
    def _tesseract_text(image) -> str:
        import pytesseract  # type: ignore
        from PIL import Image  # type: ignore

        pil = Image.fromarray(image)
        try:  # auto-orientation for rotated phone scans
            osd = pytesseract.image_to_osd(pil, output_type=pytesseract.Output.DICT)
            angle = int(osd.get("rotate", 0))
            if angle and float(osd.get("orientation_conf", 0)) >= 3.0:  # low-confidence OSD flips upright receipts
                pil = pil.rotate(-angle, expand=True)
        except Exception:
            pass  # OSD fails on very sparse pages; OCR as-is
        return pytesseract.image_to_string(pil, config="--psm 3")


def load_image(path: Path):
    """Load any supported image as an RGB numpy array, upright.

    Phone photos are often stored sideways/upside-down with an EXIF 'orientation' flag that
    viewers obey; honour it before OCR."""
    import numpy as np

    try:
        from PIL import Image, ImageOps  # type: ignore

        with Image.open(path) as im:
            return np.array(ImageOps.exif_transpose(im).convert("RGB"))
    except Exception:
        import cv2  # type: ignore

        data = np.fromfile(str(path), dtype=np.uint8)
        img = cv2.imdecode(data, cv2.IMREAD_COLOR)
        return cv2.cvtColor(img, cv2.COLOR_BGR2RGB)


def extract_text(path: Path, ocr: OCREngine) -> Tuple[str, str]:
    """Return (text, method)."""
    ext = path.suffix.lower()
    if ext == ".pdf":
        native = ""
        try:
            from pypdf import PdfReader

            reader = PdfReader(str(path))
            native = "\n".join(
                (reader.pages[i].extract_text() or "") for i in range(min(PDF_PAGES, len(reader.pages)))
            )
        except Exception as exc:
            log.warning("pypdf could not read %s: %s", path.name, exc)
        if len(native.strip()) >= MIN_NATIVE_TEXT:
            return native, "pdf-text"

        import pymupdf as fitz
        import numpy as np

        texts = []
        with fitz.open(str(path)) as doc:
            for i in range(min(PDF_PAGES, doc.page_count)):
                pix = doc[i].get_pixmap(dpi=OCR_DPI, colorspace=fitz.csRGB, alpha=False)
                arr = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3)
                texts.append(ocr.image_to_text(arr.copy()))
        return "\n".join(texts), "pdf-ocr"

    return ocr.image_to_text(load_image(path)), "image-ocr"


# --------------------------------------------------------------------------- #
# Classification = Laya-MLX (local GPU) + Indian CA document rules
# --------------------------------------------------------------------------- #
# Laya's 8-way choice alone was right on most samples but never confident
# (top probability 0.36-0.69), and its yes/no answers were unreliable on CA
# documents. So two independent signals are combined:
#   * rule evidence: anchor phrases only a given document type carries
#     ("Statement of Account", "Form GSTR-3B", "ASMT-10", "Payslip", ...)
#   * Laya's probability for that category
# confidence = 1 - (1 - rule_conf) * (1 - laya_prob)   ("noisy-OR")
# and a document is auto-filed only if confidence >= 0.85 AND the runner-up is
# at least MIN_MARGIN behind. Sales vs purchase is decided by whose name/GSTIN
# sits in the seller block vs the Bill-To block; if that can't be decided the
# invoice goes to Needs_Review.

MIN_MARGIN = 0.15
# (regex, weight). weight 3 = anchor (identifies the type by itself), 1 = supporting.
RULES = {
    "INVOICE": [
        (r"\btax\s*invoice\b", 3), (r"\bbill\s*of\s*supply\b", 3), (r"\b(credit|debit)\s*note\b", 3),
        (r"\bexport\s*invoice\b", 3), (r"\binvoice\s*(no|number|#)\b", 2),
        (r"\b(grand\s*total|invoice\s*total|net\s*payable|total\s*amount\s*payable)\b", 1),
        (r"\b(hsn|sac)\b", 1), (r"\b(cgst|sgst|igst|utgst)\b", 1), (r"\bplace\s*of\s*supply\b", 1),
        (r"\b(bill(ed)?\s*to|buyer|consignee)\b", 1),
    ],
    "Bank Statement": [
        (r"\bstatement\s*of\s*account\b", 3), (r"\baccount\s*statement\b", 3), (r"\bpass\s*book\b", 2),
        (r"\b(closing|opening)\s*balance\b", 1), (r"\b(withdrawals?|deposits?)\b", 1),
        (r"\b(narration|particulars|chq|cheque)\b", 1), (r"\bifsc\b", 1),
    ],
    "Form 26AS / AIS / TIS": [
        (r"\bform\s*26\s*as\b", 3), (r"\bannual\s*(tax\s*)?(information|credit)\s*statement\b", 3),
        (r"\btaxpayer\s*information\s*summary\b", 3), (r"\b(tds|tcs)\b", 1), (r"\btan\s*of\s*deductor\b", 1),
        (r"\bassessment\s*year\b", 1),
    ],
    "GST Return (GSTR-1 / 2B / 3B)": [
        (r"\bform\s*gstr\s*-?\s*(1|2a|2b|3b|9|9c)\b", 3), (r"\bgstr\s*-?\s*(1|2a|2b|3b)\b", 2),
        (r"\b(return\s*filed|arn|acknowledgement\s*reference)\b", 1),
        (r"\b(outward|inward)\s*supplies\b", 1), (r"\b(itc|input\s*tax\s*credit)\b", 1),
    ],
    "Salary Slip / Form 16": [
        (r"\b(pay\s*slip|payslip|salary\s*slip)\b", 3), (r"\bform\s*(no\.?\s*)?16\b", 3),
        (r"\bnet\s*(pay|salary)\b", 2), (r"\b(basic|hra|gross\s*(salary|earnings)?)\b", 1),
        (r"\b(professional\s*tax|provident\s*fund|pf|esic?)\b", 1), (r"\b(earnings|deductions)\b", 1),
    ],
    "PAN / Aadhaar / KYC Document": [
        (r"\bpermanent\s*account\s*number\b", 3), (r"\baadhaa?r\b", 3),
        (r"\bunique\s*identification\s*authority\b", 3), (r"\b(date\s*of\s*birth|dob)\b", 1),
        (r"\b(passport|voter\s*id|driving\s*licen[cs]e)\b", 2),
    ],
    "Tax or GST Notice": [
        (r"\b(show\s*cause\s*)?notice\b", 2), (r"\b(asmt|drc|reg|adt)\s*-?\s*\d{2}\b", 3),
        (r"\b(intimation|order)\s*u/?s\b", 3), (r"\bsection\s*\d{2,3}[a-z]?\b", 1),
        (r"\b(demand|scrutiny|discrepanc(y|ies)|penalty)\b", 1), (r"\bwithin\s*\d+\s*days\b", 1),
    ],
}
_RULES_RX = {k: [(re.compile(rx, re.I), w) for rx, w in v] for k, v in RULES.items()}
SELLER_SPLIT = re.compile(
    r"\b(bill(ed)?\s*to|buyer|consignee|ship(ped)?\s*to|customer\s*(name|details)?|details\s*of\s*(receiver|recipient)|(?<!for\s)recipient)\b",
    re.I,
)


INVOICE_STRUCTURE = [
    re.compile(r"\b(invoice|bill|note|voucher)\s*(no|number|#)\b", re.I),
    re.compile(r"\b(bill(ed)?\s*to|buyer|recipient|consignee|customer)\b", re.I),
    re.compile(r"\b(grand\s*total|invoice\s*total|net\s*payable|amount\s*payable|total\s*amount)\b", re.I),
]


def rule_scores(text: str) -> Dict[str, Tuple[float, List[str]]]:
    """Category -> (rule confidence 0..0.95, matched phrases)."""
    out = {}
    for cat, rules in _RULES_RX.items():
        score, hits, anchor = 0, [], False
        for rx, w in rules:
            m = rx.search(text)
            if m:
                score += w
                hits.append(m.group(0))
                anchor |= w >= 3
        if cat == "INVOICE" and all(rx.search(text) for rx in INVOICE_STRUCTURE):
            anchor = True  # number + bill-to + total: the shape of an invoice / bill / note
            hits.append("invoice structure")
        if anchor and score >= 5:
            conf = 0.95
        elif anchor:
            conf = 0.85
        elif score >= 3:
            conf = 0.6
        else:
            conf = 0.15 * score
        out[cat] = (conf, hits)
    return out


def _norm(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", s.lower()).strip()


def client_identity(client: str) -> Tuple[List[str], List[str]]:
    """(name aliases, GSTINs) for a client folder; client_master.csv overrides/extends."""
    base = re.sub(r"^CL\d+_", "", client).replace("_", " ")
    names, gstins = [base], []
    if CLIENT_MASTER.exists():
        with CLIENT_MASTER.open(newline="", encoding="utf-8") as f:
            for row in csv.DictReader(f):
                if (row.get("client_folder") or "").strip() == client:
                    gstins += [g.strip().upper() for g in (row.get("gstins") or "").split(";") if g.strip()]
                    names += [a.strip() for a in (row.get("aliases") or "").split(";") if a.strip()]
    return names, gstins


HEADER_SKIP = re.compile(
    r"^(tax\s*invoice|invoice|original|duplicate|triplicate|e-?invoice|bill\s*of\s*supply|credit\s*note|"
    r"debit\s*note|retail|gstin|pan|state|ph|page|supplier\s*details|invoice\s*metadata)\b",
    re.I,
)


def issuer_line(text: str) -> str:
    """The first line that reads like a business name - on Indian invoices, the issuer."""
    for line in text.splitlines():
        t = line.strip(" |:-\t")
        if len(re.findall(r"[A-Za-z]{2,}", t)) >= 2 and not HEADER_SKIP.match(t):
            return t
    return ""


def invoice_direction(text: str, client: str) -> Tuple[Optional[str], str]:
    """Sales vs purchase from three independent signals; disagreement -> None (human review).

    A: is the client the issuer (first business-name line)?
    B: does the client's NAME first appear before or after the Bill-To/Buyer block?
    C: same for the client's GSTIN (weakest: OCR of two-column layouts moves GSTIN lines).
    """
    names, gstins = client_identity(client)
    names = [n for n in names if len(_norm(n)) >= 4]
    m = SELLER_SPLIT.search(text)
    split = m.start() if m else None
    up = text.upper()

    def side(pos: Optional[int]) -> Optional[str]:
        if pos is None or split is None:
            return None
        return "S" if pos < split else "P"

    # A - issuer line
    head = _norm(issuer_line(text))
    a = None
    if head:
        a = "S" if any(_norm(n) in head for n in names) or any(g in issuer_line(text).upper() for g in gstins) else "P"
    # B - first position of the client's name (searched in normalised text, mapped back approximately)
    b_pos = None
    for n in names:
        rx = re.compile(r"\W+".join(map(re.escape, re.findall(r"[a-z0-9]+", n.lower()))), re.I)
        hit = rx.search(text)
        if hit and (b_pos is None or hit.start() < b_pos):
            b_pos = hit.start()
    b = side(b_pos)
    # C - first position of the client's GSTIN (exact, else OCR-damaged)
    c_pos = None
    for g in gstins:
        i = up.find(g)
        if i < 0:
            for t in GSTIN_LOOSE_RE.finditer(up):
                if _hamming(g, t.group(0)) <= 2:
                    i = t.start()
                    break
        if i >= 0 and (c_pos is None or i < c_pos):
            c_pos = i
    c = side(c_pos)

    word = {"S": "Sales Invoice", "P": "Purchase or Expense Invoice"}
    why = f"issuer={a or '-'} name={b or '-'} gstin={c or '-'}"
    if a and b:
        return (word[a], f"issuer + bill-to agree ({why})") if a == b else (None, f"signals disagree ({why})")
    one = a or b
    if one:
        if c and c != one:
            return None, f"signals disagree ({why})"
        return word[one], f"{'issuer line' if a else 'bill-to block'} ({why})"
    if c:
        return word[c], f"GSTIN position only ({why})"
    return None, "client not found as seller or buyer"


class LayaClassifier:
    """Wraps a Laya backend (MLX or MNN, see casorter.laya) with the CA category question."""

    def __init__(self, backend) -> None:
        self.backend = backend

    def probabilities(self, text: str, client: str) -> Dict[str, float]:
        client_name = re.sub(r"^CL\d+_", "", client).replace("_", " ")
        state = (
            f"Our client (the CA firm's client) is: {client_name}.\n"
            f"Text extracted from a document the client uploaded:\n{text[:CLASSIFY_CHARS]}"
        )
        questions = {
            "category": {
                "type": "choice",
                "instructions": "Which Indian CA document category is this document?",
                "criteria": {label: desc for label, (_, desc) in CATEGORIES.items()},
            }
        }
        ans = self.backend.predict(state, questions)["answers"]["category"]
        return {k: float(v) for k, v in (ans.get("probabilities") or {}).items()}


class HybridClassifier:
    def __init__(self, laya: Optional[LayaClassifier]) -> None:
        self.laya = laya  # None = rules + checks only

    def classify_detail(self, text: str, client: str) -> dict:
        probs: Dict[str, float] = {}
        if self.laya is not None:
            try:
                probs = self.laya.probabilities(text, client)
            except Exception as exc:  # never let the AI vote stop a document
                log.warning("Laya failed on this document (%s); using rules only", exc)
        rules = rule_scores(text[:4000])
        p_invoice = probs.get("Sales Invoice", 0) + probs.get("Purchase or Expense Invoice", 0)

        final = {}
        for cat in CATEGORIES:
            if cat in INVOICE_CATEGORIES:
                continue
            r = rules[cat][0]
            final[cat] = 1 - (1 - r) * (1 - probs.get(cat, 0.0))
        final["INVOICE"] = 1 - (1 - rules["INVOICE"][0]) * (1 - p_invoice)

        ranked = sorted(final.items(), key=lambda kv: kv[1], reverse=True)
        (top, conf), (second, conf2) = ranked[0], ranked[1]
        reason = f"rules={rules[top][1] if top in rules else []}"
        label = top
        if top == "INVOICE":
            label, why = invoice_direction(text, client)
            reason += f"; direction: {why}"
            if label is None:  # it's an invoice, but whose? -> human review
                label = max(INVOICE_CATEGORIES, key=lambda c: probs.get(c, 0))
                conf = min(conf, 0.5)
        if conf - conf2 < MIN_MARGIN:
            reason += f"; too close to {second} ({conf2:.2f})"
            conf = min(conf, CONFIDENCE_THRESHOLD - 0.01)
        return {
            "label": label, "confidence": round(conf, 4), "runner_up": (second, round(conf2, 4)),
            "laya_probs": probs, "rules": {k: (round(v[0], 2), v[1]) for k, v in rules.items()},
            "reason": reason,
        }

    def classify(self, text: str, client: str) -> Tuple[str, float]:
        d = self.classify_detail(text, client)
        log.info("  why: %s", d["reason"])
        return d["label"], float(d["confidence"])


# --------------------------------------------------------------------------- #
# Invoice field extraction
# --------------------------------------------------------------------------- #
MONTHS = r"(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Sept|Oct|Nov|Dec)[a-z]*"
DATE_PATTERNS = [
    (re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{4})\b"), ("%d", "%m", "%Y")),
    (re.compile(r"\b(\d{4})[./-](\d{1,2})[./-](\d{1,2})\b"), ("%Y", "%m", "%d")),
    (re.compile(r"\b(\d{1,2})[\s./-]*(" + MONTHS + r")[\s.,/-]*(\d{4})\b", re.I), ("%d", "%b", "%Y")),
    (re.compile(r"\b(\d{1,2})[./-](\d{1,2})[./-](\d{2})\b"), ("%d", "%m", "%y")),
]
DATE_LABEL = re.compile(r"(invoice\s*date|inv\.?\s*date|bill\s*date|dated|date\s*of\s*issue|date)", re.I)

AMOUNT_RE = re.compile(r"(?<![\w.])(?:₹|rs\.?|inr)?\s*(\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)(?![\w%])", re.I)
TOTAL_LABELS = [  # highest priority first
    r"grand\s*total", r"total\s*paid", r"amount\s*paid", r"net\s*(?:amount\s*)?payable", r"total\s*amount\s*payable",
    r"amount\s*payable", r"invoice\s*total", r"total\s*invoice\s*(?:value|amount)",
    r"net\s*total", r"total\s*amount", r"total",
]


def _parse_date(groups, fmt) -> Optional[str]:
    try:
        g = list(groups)
        if fmt[1] == "%b":
            g[1] = g[1][:3].title()
        d = datetime.strptime(" ".join(g), " ".join(fmt))
        if 2000 <= d.year <= 2100:
            return d.strftime("%d-%m-%Y")
    except ValueError:
        return None
    return None


def _dates_in(s: str) -> List[str]:
    found = []
    for rx, fmt in DATE_PATTERNS:
        for m in rx.finditer(s):
            d = _parse_date(m.groups(), fmt)
            if d:
                found.append((m.start(), d))
    return [d for _, d in sorted(found)]


def extract_invoice_date(text: str) -> str:
    lines = text.splitlines()
    for i, line in enumerate(lines):
        if DATE_LABEL.search(line) and not re.search(r"due\s*date", line, re.I):
            after = line[DATE_LABEL.search(line).end():]
            for cand in (after, line, lines[i + 1] if i + 1 < len(lines) else ""):
                ds = _dates_in(cand)
                if ds:
                    return ds[0]
    ds = _dates_in(text)
    return ds[0] if ds else ""


def _to_number(s: str) -> float:
    return float(s.replace(",", ""))


def extract_total_amount(text: str) -> str:
    lines = [l for l in text.splitlines() if l.strip()]
    for label in TOTAL_LABELS:
        rx = re.compile(label, re.I)
        for i, line in enumerate(lines):
            m = rx.search(line)
            if not m or re.search(r"sub\s*-?\s*total|total\s*tax|in\s*words|qty|quantity", line, re.I):
                continue
            for cand in [line[m.end():]] + lines[i + 1: i + 4]:
                nums = [n for n in AMOUNT_RE.findall(cand) if _plausible_amount(n)]
                if nums:
                    return f"{_to_number(nums[-1]):.2f}"
    return ""


def extract_gstins(text: str) -> List[str]:
    return list(dict.fromkeys(GSTIN_RE.findall(text.upper())))


# --------------------------------------------------------------------------- #
# Client resolution, validation and e-invoice QR
# --------------------------------------------------------------------------- #
# A bill can be dropped in the wrong client's folder (or arrive with no folder
# at all, e.g. from WhatsApp). The client is resolved from what is printed on
# the document, checked against client_master.csv:
#   exact GSTIN = 3, OCR-damaged GSTIN (<=2 chars off) = 2,
#   name you typed in the Clients tab = 2, name taken from the folder = 1.
# Extracted invoice fields are then validated before anything is auto-filed.

GSTIN_CHECK_MODE = "warn"  # "warn" | "strict"
FY_START = datetime(2026, 4, 1)
FY_END = datetime(2027, 3, 31, 23, 59)


def configure(firm_root, financial_year: str = "2026-27", threshold: float = 0.85, gstin_check: str = "warn") -> None:
    """Point the engine at a firm drive and financial year (e.g. '2026-27')."""
    global FIRM_ROOT, INTAKE_DIR, RECORDS_DIR, REGISTER_CSV, CLIENT_MASTER, FY_LABEL, FINANCIAL_YEAR
    global CONFIDENCE_THRESHOLD, GSTIN_CHECK_MODE, FY_START, FY_END
    FIRM_ROOT = Path(firm_root).expanduser()
    INTAKE_DIR = FIRM_ROOT / "01_Client_Intake"
    RECORDS_DIR = FIRM_ROOT / "02_Client_Records"
    REGISTER_CSV = FIRM_ROOT / "extracted_invoice_register.csv"
    CLIENT_MASTER = FIRM_ROOT / "client_master.csv"
    m = re.fullmatch(r"(\d{4})-(\d{2})", financial_year.strip())
    if not m:
        raise ValueError("financial year must look like 2026-27")
    start = int(m.group(1))
    FY_LABEL = financial_year
    FINANCIAL_YEAR = f"FY_{financial_year}"
    FY_START, FY_END = datetime(start, 4, 1), datetime(start + 1, 3, 31, 23, 59)
    CONFIDENCE_THRESHOLD = float(threshold)
    GSTIN_CHECK_MODE = gstin_check if gstin_check in ("warn", "strict") else "warn"
_GST_CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"
GSTIN_LOOSE_RE = re.compile(r"\b[0-9OIL]{2}[A-Z0-9]{13}\b")


def gstin_checksum_ok(g: str) -> bool:
    """GSTN's mod-36 check digit (15th character)."""
    g = g.upper()
    if len(g) != 15 or any(c not in _GST_CHARS for c in g):
        return False
    total = 0
    for i, ch in enumerate(g[:14]):
        v = _GST_CHARS.index(ch) * (2 if i % 2 else 1)
        total += v // 36 + v % 36
    return _GST_CHARS[(36 - total % 36) % 36] == g[14]


def known_clients() -> Dict[str, Tuple[List[str], List[str], List[str]]]:
    """client_folder -> (GSTINs, names you entered, name derived from the folder)."""
    out: Dict[str, Tuple[List[str], List[str], List[str]]] = {}
    folders = set()
    for base in (INTAKE_DIR, RECORDS_DIR):
        if base.exists():
            folders |= {d.name for d in base.iterdir() if d.is_dir() and re.match(r"^CL\d+_", d.name)}
    master = {}
    if CLIENT_MASTER.exists():
        with CLIENT_MASTER.open(newline="", encoding="utf-8") as f:
            master = {r["client_folder"]: r for r in csv.DictReader(f)}
    for c in folders | set(master):
        r = master.get(c, {})
        gst = [g.strip().upper() for g in (r.get("gstins") or "").split(";") if g.strip()]
        aliases = [a.strip() for a in (r.get("aliases") or "").split(";") if a.strip()]
        derived = [re.sub(r"^CL\d+_", "", c).replace("_", " ")]
        out[c] = (gst, aliases, derived)
    return out


def _hamming(a: str, b: str) -> int:
    return sum(x != y for x, y in zip(a, b)) if len(a) == len(b) else 99


def client_scores(text: str, extra_gstins: List[str] = ()) -> Dict[str, Tuple[int, str]]:
    up = text.upper()
    exact = set(GSTIN_RE.findall(up)) | set(extra_gstins)
    loose = set(GSTIN_LOOSE_RE.findall(up))
    norm = _norm(text)
    scores: Dict[str, Tuple[int, str]] = {}
    for c, (gst, aliases, derived) in known_clients().items():
        best = (0, "")
        for g in gst:
            if g in exact:
                best = max(best, (3, f"GSTIN {g}"))
            elif any(_hamming(g, t) <= 2 for t in loose):
                best = max(best, (2, f"GSTIN {g} (OCR-damaged)"))
        for a in aliases:
            k = _norm(a)
            if len(k) >= 5 and k in norm:
                best = max(best, (2, f"name '{a}'"))
        for d in derived:
            k = _norm(d)
            if len(k) >= 5 and k in norm:
                best = max(best, (1, f"folder name '{d}'"))
        if best[0]:
            scores[c] = best
    return scores


def resolve_client(text: str, folder_client: Optional[str], extra_gstins: List[str] = ()) -> Tuple[Optional[str], str, bool]:
    """(owner client, note, force_review)."""
    scores = client_scores(text, extra_gstins)
    if folder_client and folder_client in scores:
        return folder_client, "", False
    strong = {c: s for c, s in scores.items() if s[0] >= 2 and c != folder_client}
    if len(strong) == 1:
        c, (_, why) = next(iter(strong.items()))
        src = f"dropped in {folder_client}" if folder_client else "no client folder"
        return c, f"client from {why} ({src})", False
    if len(strong) > 1:
        names = ", ".join(sorted(strong))
        return folder_client, f"mentions several clients: {names}", True
    weak = [c for c, s in scores.items() if c != folder_client]
    if weak:
        return folder_client, f"possibly belongs to {', '.join(sorted(weak))} (name only)", True
    return folder_client, "", False


def _plausible_amount(s: str) -> bool:
    digits = s.replace(",", "").split(".")[0]
    if len(digits) > 10:
        return False
    if "," not in s and "." not in s and len(digits) >= 8:  # account / phone numbers
        return False
    return _to_number(s) > 0


def _amounts(s: str) -> List[float]:
    return [_to_number(n) for n in AMOUNT_RE.findall(s) if _plausible_amount(n)]


def _label_amount(lines: List[str], label_rx: str, skip_rx: str = "", look_ahead: int = 3) -> Optional[float]:
    rx = re.compile(label_rx, re.I)
    for i, line in enumerate(lines):
        m = rx.search(line)
        if not m or (skip_rx and re.search(skip_rx, line, re.I)):
            continue
        for cand in [line[m.end():]] + lines[i + 1: i + 1 + look_ahead]:
            nums = _amounts(cand)
            if nums:
                return nums[-1]
    return None


def tax_cross_check(text: str, total: float) -> Tuple[Optional[bool], str]:
    lines = [l for l in text.splitlines() if l.strip()]
    taxable = _label_amount(lines, r"taxable\s*(value|amount)|sub\s*-?\s*total|total\s*before\s*tax",
                            r"in\s*words", look_ahead=1)
    taxes: Dict[str, float] = {}
    tax_rx = re.compile(
        r"\b(cgst|sgst|utgst|igst|cess)\b\s*(?:@?\s*\(?\s*\d{1,2}(?:\.\d{1,2})?\s*%\s*\)?)?[^\d\n]{0,20}"
        r"(\d{1,3}(?:,\d{2,3})+\.\d{2}|\d+\.\d{2})",
        re.I,
    )
    for m in tax_rx.finditer(text):
        t, v = m.group(1).lower(), _to_number(m.group(2))
        if v > 0 and _plausible_amount(m.group(2)):
            taxes[t] = max(taxes.get(t, 0.0), v)
    if "cgst" in taxes and "sgst" not in taxes and "utgst" not in taxes:
        taxes["sgst"] = taxes["cgst"]  # CGST always equals SGST/UTGST; OCR often loses one
    elif "sgst" in taxes and "cgst" not in taxes:
        taxes["cgst"] = taxes["sgst"]
    rnd = 0.0
    m = re.search(r"round(ed)?\s*-?\s*off[^\d\-]*(-?\s*\d[\d,]*\.?\d*)", text, re.I)
    if m:
        try:
            rnd = float(m.group(2).replace(",", "").replace(" ", ""))
        except ValueError:
            pass
    if taxable is None:
        return None, "total not cross-checked (taxable value not found)"
    extras, extra_names = 0.0, []
    for lab, sign in ((r"freight|packing|forwarding|insurance|loading|transport(ation)?\s*charges|other\s*charges", 1),
                      (r"\btcs\b", 1), (r"\bdiscount\b", -1)):
        amt = _label_amount(lines, rf"\b({lab})\b", r"taxable|hsn|description|in\s*words|rate", look_ahead=0)
        if amt:
            extras += sign * amt
            extra_names.append(re.sub(r"\\b|\(.*", "", lab.split("|")[0]))
    gst = taxable + sum(taxes.values())
    parts = "+".join(k.upper() for k in taxes) or "no tax"
    for with_extra in (False, True):
        expected = gst + (extras if with_extra else 0.0)
        for candidate in (expected + rnd, expected - abs(rnd), expected):
            if abs(candidate - total) <= 1.01:
                msg = f"total = taxable + {parts}"
                if with_extra and extras:
                    msg += f" + other charges {extras:,.2f} (charged after GST - check if part of taxable value, s.15)"
                return True, msg
    return False, f"total {total:,.2f} ≠ taxable+GST {gst:,.2f}" + (f" (+charges {extras:,.2f})" if extras else "")


def infer_total(text: str) -> str:
    """Total label unreadable (e.g. OCR 'GRAI OTAL')? Accept a printed amount only if it equals
    taxable + GST (+charges/round-off) exactly."""
    amounts = sorted({_to_number(n) for n in AMOUNT_RE.findall(text) if _plausible_amount(n)}, reverse=True)
    for amt in amounts[:40]:
        ok, _ = tax_cross_check(text, amt)
        if ok:
            return f"{amt:.2f}"
    return ""


def validate_invoice(text: str, gstins: List[str], inv_date: str, total: str, client_gstins: List[str]) -> Tuple[List[str], bool]:
    """Return (flags, needs_review). Flags start with ok:/warn:/review:."""
    flags, review = [], False
    if re.search(r"\bcredit\s*note\b", text, re.I):
        flags.append("info: credit note (reduces value)")
    if re.search(r"\bdebit\s*note\b", text, re.I):
        flags.append("info: debit note")
    if re.search(r"reverse\s*charge[^\n]{0,15}\b(yes|applicable)\b|\brcm\b", text, re.I):
        flags.append("info: reverse charge (RCM)")
    if re.search(r"\b(export|lut|zero[\s-]*rated)\b", text, re.I):
        flags.append("info: export / zero-rated")
    bad = [g for g in gstins if not gstin_checksum_ok(g)]
    if gstins and not bad:
        flags.append("ok: GSTIN check digits valid")
    for g in bad:
        if GSTIN_CHECK_MODE == "strict" and g not in client_gstins:
            flags.append(f"review: GSTIN {g} fails check digit (OCR error?)")
            review = True
        else:
            flags.append(f"warn: GSTIN {g} fails check digit")
    if not total:
        flags.append("review: total amount not found")
        review = True
    else:
        ok, msg = tax_cross_check(text, float(total))
        flags.append(("ok: " if ok else "warn: ") + msg)
    if not inv_date:
        flags.append("warn: invoice date not found")
    else:
        d = datetime.strptime(inv_date, "%d-%m-%Y")
        if d > datetime.now():
            flags.append(f"warn: invoice date {inv_date} is in the future")
        elif not (FY_START <= d <= FY_END):
            flags.append(f"warn: invoice date {inv_date} is outside FY {FY_LABEL}")
    return flags, review


def read_einvoice_qr(path: Path) -> Optional[dict]:
    """Decode the signed IRN QR printed on GST e-invoices (payload only; signature not verified)."""
    import base64
    import json
    import cv2  # type: ignore
    import numpy as np

    images = []
    try:
        if path.suffix.lower() == ".pdf":
            import pymupdf as fitz

            with fitz.open(str(path)) as doc:
                for i in range(min(PDF_PAGES, doc.page_count)):
                    pix = doc[i].get_pixmap(dpi=OCR_DPI, colorspace=fitz.csRGB, alpha=False)
                    images.append(np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, 3).copy())
        else:
            images.append(load_image(path))
    except Exception:
        return None
    det = cv2.QRCodeDetector()
    for img in images:
        texts = []
        try:
            ok, decoded, _, _ = det.detectAndDecodeMulti(img)
            texts = list(decoded) if ok else []
        except Exception:
            pass
        if not any(texts):
            try:
                t, _, _ = det.detectAndDecode(img)
                texts = [t]
            except Exception:
                texts = []
        for t in texts:
            if not t or t.count(".") != 2:
                continue
            try:
                part = t.split(".")[1]
                payload = json.loads(base64.urlsafe_b64decode(part + "=" * (-len(part) % 4)))
                data = payload.get("data", payload)
                if isinstance(data, str):
                    data = json.loads(data)
                if "SellerGstin" in data:
                    return data
            except Exception:
                continue
    return None


def qr_date(s: str) -> str:
    for fmt in ("%d/%m/%Y", "%Y-%m-%d", "%d-%m-%Y"):
        try:
            return datetime.strptime(s, fmt).strftime("%d-%m-%Y")
        except (ValueError, TypeError):
            continue
    return ""


# --------------------------------------------------------------------------- #
# Filing + register
# --------------------------------------------------------------------------- #
_csv_lock = threading.Lock()
_PIPELINE_LOCK = threading.Lock()


def ensure_register() -> None:
    if not REGISTER_CSV.exists() or REGISTER_CSV.stat().st_size == 0:
        REGISTER_CSV.parent.mkdir(parents=True, exist_ok=True)
        with REGISTER_CSV.open("w", newline="", encoding="utf-8") as f:
            csv.writer(f).writerow(CSV_HEADER)
        return
    with REGISTER_CSV.open(newline="", encoding="utf-8") as f:
        header = next(csv.reader(f), [])
    if header != CSV_HEADER:  # older register: add the new column(s), keep every row
        with REGISTER_CSV.open(newline="", encoding="utf-8") as f:
            rows = list(csv.DictReader(f))
        backup = REGISTER_CSV.with_name(REGISTER_CSV.stem + f".before_{datetime.now():%Y%m%d_%H%M%S}.csv")
        shutil.copy2(REGISTER_CSV, backup)
        tmp = REGISTER_CSV.with_suffix(".tmp")
        with tmp.open("w", newline="", encoding="utf-8") as f:
            w = csv.DictWriter(f, fieldnames=CSV_HEADER, extrasaction="ignore")
            w.writeheader()
            for r in rows:
                w.writerow({k: r.get(k) or "" for k in CSV_HEADER})
        os.replace(tmp, REGISTER_CSV)
        log.info("Register upgraded with new column(s); backup at %s", backup.name)


def append_register(row: dict) -> None:
    with _csv_lock:
        ensure_register()
        with REGISTER_CSV.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, fieldnames=CSV_HEADER).writerow(row)


def safe_move(src: Path, dest_dir: Path) -> Path:
    """Move without ever overwriting; prefix YYYYMMDD_HHMMSS_ on collision."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    dest = dest_dir / src.name
    if dest.exists():
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        dest = dest_dir / f"{stamp}_{src.name}"
        n = 1
        while dest.exists():
            dest = dest_dir / f"{stamp}_{n}_{src.name}"
            n += 1
    shutil.move(str(src), str(dest))
    return dest


def client_for(path: Path) -> Optional[str]:
    """First folder under 01_Client_Intake, or None if dropped at the top level."""
    try:
        rel = path.resolve().relative_to(INTAKE_DIR.resolve())
    except ValueError:
        return None
    return rel.parts[0] if len(rel.parts) >= 2 else None


def is_candidate(path: Path) -> bool:
    name = path.name
    if name.startswith((".", "~$")) or name.endswith((".crdownload", ".part", ".download")):
        return False
    return path.suffix.lower() in SUPPORTED_EXT and path.is_file()


def wait_until_stable(path: Path, timeout: float = 60.0) -> bool:
    """Wait until the file size stops changing (copy/sync finished)."""
    last, start = -1, time.time()
    while time.time() - start < timeout:
        try:
            size = path.stat().st_size
        except FileNotFoundError:
            return False
        if size == last and size > 0:
            return True
        last = size
        time.sleep(1.0)
    return path.exists()


@dataclass
class Sorter:
    classifier: object
    ocr: OCREngine
    _inflight: set = field(default_factory=set)
    _lock: threading.Lock = field(default_factory=threading.Lock)

    def process(self, path: Path) -> Optional[dict]:
        path = Path(path)
        if not is_candidate(path):
            return None
        client = client_for(path)
        if client is None:
            log.info("Ignored (no client folder): %s", path.name)
            return None
        key = str(path.resolve())
        with self._lock:
            if key in self._inflight:
                return None
            self._inflight.add(key)
        try:
            if not wait_until_stable(path):
                return None
            # One document at a time: PaddleOCR/MLX are not safe to call from several threads at
            # once (bulk "Re-sort all" mixed one bill's text into another's).
            with _PIPELINE_LOCK:
                if not path.exists():
                    return None
                return self._process(path, client)
        except Exception as exc:
            log.exception("Failed on %s: %s", path, exc)
            return None
        finally:
            with self._lock:
                self._inflight.discard(key)

    def _process(self, path: Path, folder_client: str) -> dict:
        t0 = time.time()
        try:
            text, method = extract_text(path, self.ocr)
        except Exception as exc:
            log.warning("Unreadable %s: %s", path.name, exc)
            text, method = "", "unreadable"
        readable = len(text.strip()) >= 10

        # 1. e-invoice QR (government-signed data) when the page looks like an invoice
        qr = read_einvoice_qr(path) if readable and rule_scores(text[:4000])["INVOICE"][0] >= 0.6 else None
        qr_gst = [g for g in ((qr or {}).get("SellerGstin", ""), (qr or {}).get("BuyerGstin", "")) if g]

        # 2. whose document is it? (may differ from the folder it was dropped in)
        client, route_note, force_review = resolve_client(text, folder_client, qr_gst) if readable else (folder_client, "", False)
        client = client or folder_client
        notes = []
        if route_note:
            notes.append(("review: " if force_review else "info: ") + route_note)

        # 3. what is it?
        label, conf = (None, 0.0)
        if readable:
            label, conf = self.classifier.classify(text, client)
        client_gst = known_clients().get(client, ([], [], []))[0]
        if qr:
            seller, buyer = qr.get("SellerGstin", ""), qr.get("BuyerGstin", "")
            if seller in client_gst:
                label, conf = "Sales Invoice", max(conf, 0.99)
            elif buyer in client_gst:
                label, conf = "Purchase or Expense Invoice", max(conf, 0.99)
            notes.append(f"ok: e-invoice QR read (IRN {str(qr.get('Irn', ''))[:12]}…, signature not verified)")

        confident = label in CATEGORIES and conf >= CONFIDENCE_THRESHOLD and not force_review

        # 4. invoice fields + validation
        gstins, inv_date, total = [], "", ""
        if label in INVOICE_CATEGORIES and readable:
            if qr:
                gstins = list(dict.fromkeys(qr_gst + extract_gstins(text)))
                inv_date = qr_date(qr.get("DocDt", "")) or extract_invoice_date(text)
                printed = extract_total_amount(text)
                try:
                    total = f"{float(qr.get('TotInvVal')):.2f}"
                    if printed and abs(float(printed) - float(total)) > 1.01:
                        notes.append(f"warn: printed total {float(printed):,.2f} differs from e-invoice QR {float(total):,.2f}")
                except (TypeError, ValueError):
                    total = printed
            else:
                gstins = extract_gstins(text)
                inv_date = extract_invoice_date(text)
                total = extract_total_amount(text)
                if not total:
                    total = infer_total(text)
                    if total:
                        notes.append("warn: total label unreadable - total taken from taxable + GST arithmetic")
            flags, needs_review = validate_invoice(text, gstins, inv_date, total, client_gst)
            notes += flags
            if needs_review:
                confident = False

        folder = CATEGORIES[label][0] if confident else REVIEW_FOLDER
        if confident:
            category = label
        else:
            category = f"Needs_Review (guess: {label})" if label else "Needs_Review (unreadable)"

        dest_dir = RECORDS_DIR / client / FINANCIAL_YEAR / folder
        saved = safe_move(path, dest_dir)
        row = {
            "timestamp": datetime.now().isoformat(timespec="seconds"),
            "client": client,
            "filename": path.name,
            "category": category,
            "confidence": f"{conf:.4f}",
            "gstins_found": ";".join(gstins),
            "invoice_date": inv_date,
            "total_amount": total,
            "saved_path": str(saved),
            "validation": "; ".join(notes),
        }
        append_register(row)
        log.info(
            "%s | %s | %s (%.2f) via %s%s | GSTIN=%s date=%s total=%s -> %s [%.1fs]",
            client, path.name, category, conf, method, "+QR" if qr else "", row["gstins_found"] or "-",
            inv_date or "-", total or "-", saved, time.time() - t0,
        )
        if notes:
            log.info("  checks: %s", row["validation"])
        return row

    def scan_existing(self) -> List[dict]:
        rows = []
        for p in sorted(INTAKE_DIR.rglob("*")):
            r = self.process(p)
            if r:
                rows.append(r)
        return rows


def ensure_folders() -> None:
    INTAKE_DIR.mkdir(parents=True, exist_ok=True)
    RECORDS_DIR.mkdir(parents=True, exist_ok=True)
    ensure_register()
