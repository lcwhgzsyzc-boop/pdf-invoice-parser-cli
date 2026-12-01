#!/usr/bin/env python3
"""
invoice_parser.py - batch-extract invoice fields from English PDF invoices.

Scans a folder of PDF invoices or receipts, extracts the invoice number, date,
vendor, subtotal, tax, total, and currency with regular expressions, and writes
a normalized CSV plus a JSON summary.

Only third-party dependency: pypdf (``pip install pypdf``).

Python 3.10+.
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation, ROUND_HALF_UP
from pathlib import Path
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

VERSION = "1.0.0"
MONEY = Decimal("0.01")
CSV_NAME = "invoices.csv"
JSON_NAME = "summary.json"

# ISO codes we recognize when no explicit "Currency:" label exists.
CURRENCY_CODES = {
    "USD", "EUR", "GBP", "CAD", "AUD", "JPY", "CHF", "SEK", "NOK", "DKK",
    "INR", "NZD", "SGD", "HKD", "CNY", "BRL", "MXN", "ZAR", "PLN", "TRY",
}
CURRENCY_SYMBOLS = {
    "$": "USD",
    "€": "EUR",  # euro
    "£": "GBP",  # pound
    "¥": "JPY",  # yen
}

# Regex fragments for the built-in English invoice layout. They are fragments,
# not whole patterns, so the Pro edition can replace them from rules.json.
DEFAULT_LABELS: Dict[str, Tuple[str, ...]] = {
    "invoice_number": (
        r"\binvoice\s*(?:number|no\.?|num\.?|#)",
        r"\breceipt\s*(?:number|no\.?|#)",
        r"\bdocument\s*(?:number|no\.?|#)",
        r"\binvoice\s*id",
    ),
    "date": (
        r"\binvoice\s+date\b",
        r"\breceipt\s+date\b",
        r"\bissue\s+date\b",
        r"\bdate\s+of\s+issue\b",
        r"(?<!\bdue\s)\bdate\b",
    ),
    "vendor": (
        r"\bvendor\b",
        r"\bseller\b",
        r"\bmerchant\b",
        r"\bbilled\s+by\b",
        r"\bremit\s+to\b",
        r"\bfrom\b",
    ),
    "subtotal": (
        r"\bsub\s*-?\s*total\b",
        r"\bnet\s+amount\b",
        r"\bnet\s+total\b",
        r"\bamount\s+before\s+tax\b",
    ),
    "tax": (
        r"\bsales\s+tax\b",
        r"\bvat\b",
        r"\bgst\b",
        r"\bhst\b",
        r"\btax\b",
    ),
    "total": (
        r"\bgrand\s+total\b",
        r"\btotal\s+amount\b",
        r"\bamount\s+due\b",
        r"\bbalance\s+due\b",
        r"\btotal\s+due\b",
        r"\btotal\b",
    ),
    "currency": (r"\bcurrency\b",),
}

MONEY_VALUE = r"[$€£¥]?\s*(?:[A-Z]{3}\s*)?\(?\s*\d[\d.,]*\s*\)?(?!\s*%)"
DATE_VALUE = (
    r"(?:\d{4}-\d{1,2}-\d{1,2}"
    r"|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{4}"
    r"|\d{1,2}[/.-]\d{1,2}[/.-]\d{2,4}"
    r"|\d{4}/\d{1,2}/\d{1,2})"
)
INVOICE_VALUE = r"([A-Za-z0-9][A-Za-z0-9._/()-]{1,39})"

DATE_FORMATS = (
    "%Y-%m-%d",
    "%Y/%m/%d",
    "%B %d, %Y",
    "%b %d, %Y",
    "%B %d %Y",
    "%b %d %Y",
    "%m/%d/%Y",
    "%m/%d/%y",
    "%d/%m/%Y",
    "%d/%m/%y",
    "%m-%d-%Y",
    "%d-%m-%Y",
    "%d.%m.%Y",
    "%d.%m.%y",
)


class InvoiceError(Exception):
    """A user-facing input or parsing error."""


@dataclass
class InvoiceRecord:
    """One normalized invoice, regardless of its source layout."""

    source_file: str
    invoice_number: str = ""
    date: str = ""
    vendor: str = ""
    subtotal: Optional[Decimal] = None
    tax: Optional[Decimal] = None
    total: Optional[Decimal] = None
    currency: str = ""
    status: str = "ok"
    notes: List[str] = field(default_factory=list)
    extra: Dict[str, str] = field(default_factory=dict)

    def money(self, value: Optional[Decimal]) -> str:
        return "" if value is None else f"{value.quantize(MONEY, rounding=ROUND_HALF_UP):.2f}"

    def to_row(self, custom_fields: Sequence[str] = ()) -> Dict[str, Any]:
        row: Dict[str, Any] = {
            "source_file": self.source_file,
            "invoice_number": self.invoice_number,
            "date": self.date,
            "vendor": self.vendor,
            "subtotal": self.money(self.subtotal),
            "tax": self.money(self.tax),
            "total": self.money(self.total),
            "currency": self.currency,
            "status": self.status,
            "notes": "; ".join(self.notes),
        }
        for name in custom_fields:
            row[name] = self.extra.get(name, "")
        return row

    def to_dict(self) -> Dict[str, Any]:
        data: Dict[str, Any] = {
            "source_file": self.source_file,
            "invoice_number": self.invoice_number,
            "date": self.date,
            "vendor": self.vendor,
            "subtotal": self.money(self.subtotal),
            "tax": self.money(self.tax),
            "total": self.money(self.total),
            "currency": self.currency,
            "status": self.status,
            "notes": self.notes,
        }
        if self.extra:
            data["extra"] = self.extra
        return data


# ---------------------------------------------------------------------------
# Text and value normalization
# ---------------------------------------------------------------------------

def normalize_text(text: str) -> str:
    """Collapse PDF extraction artifacts without destroying line breaks."""

    text = text.replace("\u00a0", " ").replace("\u2007", " ").replace("\u202f", " ")
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t]+", " ", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def _clean_value(value: str) -> str:
    return re.sub(r"\s+", " ", value).strip(" :#\t")


def _strip_currency(token: str) -> str:
    token = token.strip()
    token = token.replace("$", "").replace("€", "").replace("£", "").replace("¥", "")
    token = re.sub(r"^[A-Z]{3}\s+", "", token.strip())
    return token.strip()


def parse_money(token: Optional[str]) -> Optional[Decimal]:
    """Parse ``$1,234.56``, ``USD 99.20``, ``(12.30)``, ``1.234,56``."""

    if token is None:
        return None
    raw = token.strip()
    if not raw:
        return None
    if raw.endswith("%"):
        return None

    negative = raw.startswith("(") and raw.endswith(")")
    raw = raw.strip("()")
    raw = _strip_currency(raw)
    raw = raw.replace(" ", "")
    raw = re.sub(r"[^0-9,.\-]", "", raw)
    raw = raw.strip(".,")
    if not re.search(r"\d", raw):
        return None

    if raw.count(",") and raw.count("."):
        # The last separator is the decimal separator.
        last_comma = raw.rfind(",")
        last_dot = raw.rfind(".")
        if last_comma > last_dot:
            raw = raw.replace(".", "").replace(",", ".")
        else:
            raw = raw.replace(",", "")
    elif raw.count(",") == 1 and raw.count(".") == 0:
        left, right = raw.split(",")
        raw = f"{left}.{right}" if len(right) == 2 else raw.replace(",", "")
    elif raw.count(",") > 1:
        raw = raw.replace(",", "")
    elif raw.count(".") > 1:
        last = raw.rfind(".")
        raw = raw[:last].replace(".", "") + "." + raw[last + 1:]

    try:
        value = Decimal(raw)
    except InvalidOperation:
        return None
    if negative and value > 0:
        value = -value
    return value.quantize(MONEY, rounding=ROUND_HALF_UP)


def parse_date(value: str) -> str:
    """Return an ISO ``YYYY-MM-DD`` date, or the original text if unknown."""

    clean = re.sub(r"\s+", " ", value.strip().rstrip(",."))
    # Try the obvious formats first. Slash dates default to month-first (US),
    # but flip when the first component cannot be a month.
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(clean, fmt).date().isoformat()
        except ValueError:
            continue

    match = re.fullmatch(r"(\d{1,2})/(\d{1,2})/(\d{2,4})", clean)
    if match:
        first, second, year = match.groups()
        if len(year) == 2:
            year = "20" + year
        if int(first) > 12 >= int(second):
            try:
                return datetime(int(year), int(second), int(first)).date().isoformat()
            except ValueError:
                pass
    return clean


def _value_after(text: str, label_re: re.Pattern[str], value_re: str,
                 limit: int = 120, skip_prefixes: Sequence[str] = ()) -> str:
    """Find the first label occurrence that is followed by a matching value."""

    for match in label_re.finditer(text):
        if skip_prefixes:
            prefix = text[max(0, match.start() - 8):match.start()].lower()
            if any(prefix.endswith(item) for item in skip_prefixes):
                continue
        tail = text[match.end(): match.end() + limit]
        value_match = re.match(r"\s*[:#]?\s*" + value_re, tail, re.IGNORECASE)
        if value_match:
            return _clean_value(value_match.group(1))
    return ""


# ---------------------------------------------------------------------------
# Field extraction
# ---------------------------------------------------------------------------

def _compile_labels(fragments: Sequence[str]) -> re.Pattern[str]:
    return re.compile(r"(?:" + "|".join(fragments) + r")", re.IGNORECASE)


def extract_fields(text: str,
                   labels: Optional[Dict[str, Sequence[str]]] = None,
                   custom_fields: Optional[Sequence[Dict[str, str]]] = None
                   ) -> Tuple[Dict[str, str], Dict[str, str]]:
    """Extract the seven standard fields plus any user-defined text fields."""

    label_map = dict(DEFAULT_LABELS)
    if labels:
        label_map.update({key: tuple(value) for key, value in labels.items()
                          if value})

    values: Dict[str, str] = {}

    values["invoice_number"] = _value_after(
        text, _compile_labels(label_map["invoice_number"]), INVOICE_VALUE, limit=80
    )

    date_label = _compile_labels(label_map["date"])
    values["date"] = _value_after(
        text, date_label, f"({DATE_VALUE})", limit=80,
        skip_prefixes=("due ",),
    )
    values["date"] = parse_date(values["date"]) if values["date"] else ""

    vendor_label = _compile_labels(label_map["vendor"])
    vendor = ""
    for match in vendor_label.finditer(text):
        tail = text[match.end(): match.end() + 160]
        value_match = re.match(r"\s*[:#]\s*([^\n]{2,80})", tail)
        if not value_match:
            continue
        candidate = _clean_value(value_match.group(1))
        # Stop if flattened text pulls the next label onto the same line.
        candidate = re.split(
            r"\s{2,}(?:invoice|receipt|date|bill\s+to|ship\s+to|subtotal|total|tax)\b",
            candidate, maxsplit=1, flags=re.IGNORECASE,
        )[0]
        candidate = re.split(
            r"\s+(?:Invoice|Receipt|Date|Bill\s+To)\s*(?:Number|No\.?|#|Date)?\s*[:#]",
            candidate, maxsplit=1, flags=re.IGNORECASE,
        )[0]
        if candidate and not re.fullmatch(r"[\d\W_]+", candidate):
            vendor = candidate.strip(" ,;-")
            break
    values["vendor"] = vendor

    subtotal_label = _compile_labels(label_map["subtotal"])
    values["subtotal"] = _value_after(text, subtotal_label, f"({MONEY_VALUE})", limit=80)

    # Allow a rate annotation such as "Sales Tax (8%):" before the amount.
    tax_label = re.compile(
        r"(?:" + "|".join(label_map["tax"]) + r")(?!\s*(?:id|no\.?|number|#))"
        r"(?:\s*\([^)]{0,20}\))?",
        re.IGNORECASE,
    )
    values["tax"] = _value_after(text, tax_label, f"({MONEY_VALUE})", limit=80)

    total_label = re.compile(
        r"(?:" + "|".join(label_map["total"]) + r")(?!\s*(?:tax|vat|gst)\b)",
        re.IGNORECASE,
    )
    values["total"] = _value_after(text, total_label, f"({MONEY_VALUE})", limit=80)

    # Explicit "Currency: XXX" beats any inference.
    currency = ""
    currency_label = _compile_labels(label_map["currency"])
    for match in currency_label.finditer(text):
        tail = text[match.end(): match.end() + 24]
        code_match = re.match(r"\s*[:#]?\s*([A-Z]{3})\b", tail, re.IGNORECASE)
        if code_match:
            currency = code_match.group(1).upper()
            break
    values["currency"] = currency

    extras: Dict[str, str] = {}
    for spec in custom_fields or ():
        name = (spec.get("name") or "").strip()
        label = (spec.get("label") or spec.get("labels") or "").strip()
        if not name or not label:
            continue
        fragments = [fragment.strip() for fragment in label.split("|") if fragment.strip()]
        if not fragments:
            continue
        pattern = re.compile(
            r"(?:" + "|".join(fragments) + r")\s*[:#]?\s*([^\n]{1,80})",
            re.IGNORECASE,
        )
        match = pattern.search(text)
        if match:
            extras[name] = _clean_value(match.group(1))

    return values, extras


def detect_currency(text: str, total_token: str, subtotal_token: str,
                    vendor: str = "") -> str:
    """Infer the currency from a label, amount prefix, or ISO code frequency."""

    explicit = re.search(
        r"\bcurrency\s*[:#]?\s*([A-Z]{3})\b", text, re.IGNORECASE
    )
    if explicit and explicit.group(1).upper() in CURRENCY_CODES:
        return explicit.group(1).upper()

    for token in (total_token, subtotal_token):
        if not token:
            continue
        token = token.strip()
        if token and token[0] in CURRENCY_SYMBOLS:
            return CURRENCY_SYMBOLS[token[0]]
        code_match = re.match(r"([A-Z]{3})\s", token)
        if code_match and code_match.group(1).upper() in CURRENCY_CODES:
            return code_match.group(1).upper()

    counts: Dict[str, int] = {}
    for match in re.finditer(r"\b([A-Z]{3})\b", text):
        code = match.group(1).upper()
        if code in CURRENCY_CODES:
            counts[code] = counts.get(code, 0) + 1
    if counts:
        return max(counts.items(), key=lambda item: item[1])[0]

    for symbol, code in CURRENCY_SYMBOLS.items():
        if symbol in text:
            return code
    return ""


def _fallback_vendor(text: str) -> str:
    """Use the first company-looking line when no explicit vendor label exists."""

    for line in text.splitlines():
        candidate = line.strip(" ,;.-")
        if not (2 <= len(candidate) <= 80):
            continue
        if not re.search(r"[A-Za-z]", candidate):
            continue
        if re.search(
            r"\b(?:invoice|receipt|statement|date|total|subtotal|tax|page)\b",
            candidate, re.IGNORECASE,
        ):
            continue
        if re.fullmatch(r"[\d\W_]+", candidate):
            continue
        return candidate
    return ""


def finalize(values: Dict[str, str], extras: Dict[str, str], source_file: str,
             currency: str) -> InvoiceRecord:
    """Convert raw strings into a validated, typed record."""

    record = InvoiceRecord(source_file=source_file)
    record.invoice_number = values.get("invoice_number", "").strip()
    record.date = values.get("date", "").strip()
    record.vendor = values.get("vendor", "").strip()
    record.currency = currency.strip().upper()
    record.extra = extras

    subtotal = parse_money(values.get("subtotal"))
    tax = parse_money(values.get("tax"))
    total = parse_money(values.get("total"))

    if total is None and subtotal is not None and tax is not None:
        total = (subtotal + tax).quantize(MONEY, rounding=ROUND_HALF_UP)
        record.notes.append("total derived from subtotal + tax")
    if subtotal is None and total is not None and tax is not None:
        candidate = (total - tax).quantize(MONEY, rounding=ROUND_HALF_UP)
        if candidate >= 0:
            subtotal = candidate
            record.notes.append("subtotal derived from total - tax")

    record.subtotal = subtotal
    record.tax = tax
    record.total = total

    missing = []
    if not record.invoice_number:
        missing.append("invoice_number")
    if not record.date:
        missing.append("date")
    if not record.vendor:
        missing.append("vendor")
    if record.total is None:
        missing.append("total")
    if not record.currency:
        missing.append("currency")
    if missing:
        record.notes.append("missing: " + ", ".join(missing))

    if record.invoice_number and record.total is not None:
        record.status = "partial" if missing else "ok"
    elif record.total is not None or record.invoice_number:
        record.status = "partial"
    else:
        record.status = "failed"
        if not record.notes:
            record.notes.append("no invoice fields recognized")
    return record


def extract_invoice(pdf_path: Path,
                    labels: Optional[Dict[str, Sequence[str]]] = None,
                    custom_fields: Optional[Sequence[Dict[str, str]]] = None
                    ) -> InvoiceRecord:
    """Read one PDF and return a normalized record. Never raises per-file."""

    source = pdf_path.name
    try:
        text = extract_text(pdf_path)
    except InvoiceError as exc:
        record = InvoiceRecord(source_file=source, status="failed")
        record.notes.append(str(exc))
        return record
    except Exception as exc:  # defensive: a malformed PDF must not stop a batch
        record = InvoiceRecord(source_file=source, status="failed")
        record.notes.append(f"unreadable PDF: {type(exc).__name__}")
        return record

    normalized = normalize_text(text)
    if not normalized:
        record = InvoiceRecord(source_file=source, status="failed")
        record.notes.append("no text layer (scanned PDF?)")
        return record

    values, extras = extract_fields(normalized, labels=labels,
                                    custom_fields=custom_fields)
    if not values.get("vendor"):
        values["vendor"] = _fallback_vendor(normalized)

    # Re-run currency detection with the raw amount tokens for symbol prefixes.
    currency = detect_currency(normalized, values.get("total", ""),
                               values.get("subtotal", ""), values.get("vendor", ""))
    if not currency:
        currency = detect_currency(normalized, "", "", "")

    return finalize(values, extras, source, currency)


# ---------------------------------------------------------------------------
# PDF reading and demo PDF generation
# ---------------------------------------------------------------------------

def extract_text(pdf_path: Path) -> str:
    """Extract the text layer from a PDF using pypdf."""

    try:
        from pypdf import PdfReader
    except ImportError as exc:  # pragma: no cover - depends on environment
        raise InvoiceError(
            "pypdf is not installed; run: pip install pypdf"
        ) from exc

    try:
        reader = PdfReader(str(pdf_path))
    except Exception as exc:
        raise InvoiceError(f"cannot open PDF: {type(exc).__name__}") from exc

    if reader.is_encrypted:
        try:
            if reader.decrypt("") == 0:
                raise InvoiceError("encrypted PDF")
        except Exception as exc:
            raise InvoiceError("encrypted PDF") from exc

    chunks: List[str] = []
    try:
        for page in reader.pages:
            chunks.append(page.extract_text() or "")
    except Exception as exc:
        raise InvoiceError(f"cannot extract text: {type(exc).__name__}") from exc
    return "\n".join(chunks)


def _pdf_escape(text: str) -> str:
    return text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def write_text_pdf(path: Path, lines: Sequence[str]) -> None:
    """Write a small, valid PDF with a real text layer.

    This is intentionally dependency-free: the demo must work with only pypdf
    installed. Each line is placed with an absolute text matrix, which pypdf
    reads back as a separate line.
    """

    path.parent.mkdir(parents=True, exist_ok=True)
    content_lines: List[str] = []
    y = 742
    for index, line in enumerate(lines):
        size = 16 if index == 0 else 10.5
        font = "F2" if index == 0 else "F1"
        content_lines.append(
            f"BT /{font} {size} Tf 1 0 0 1 72 {y} Tm ({_pdf_escape(line)}) Tj ET"
        )
        y -= 26 if index == 0 else 17
    content = "\n".join(content_lines).encode("latin-1", "replace")

    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
        b"/Resources << /Font << /F1 4 0 R /F2 5 0 R >> >> /Contents 6 0 R >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>",
        b"<< /Length " + str(len(content)).encode() + b" >>\nstream\n"
        + content + b"\nendstream",
    ]

    out = bytearray(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: List[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(out))
        out += f"{number} 0 obj\n".encode() + body + b"\nendobj\n"

    xref_offset = len(out)
    out += f"xref\n0 {len(objects) + 1}\n".encode()
    out += b"0000000000 65535 f \n"
    for offset in offsets:
        out += f"{offset:010d} 00000 n \n".encode()
    out += (
        f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\n"
        f"startxref\n{xref_offset}\n%%EOF\n"
    ).encode()
    path.write_bytes(bytes(out))


DEMO_INVOICES: Tuple[Dict[str, Any], ...] = (
    {
        "file": "northwind_invoice_NW-2026-0417.pdf",
        "vendor": "Northwind Trading Co.",
        "invoice_number": "NW-2026-0417",
        "date": "2026-11-03",
        "subtotal": "1240.00",
        "tax": "99.20",
        "total": "1339.20",
        "currency": "USD",
        "lines": (
            "NORTHWIND TRADING CO.",
            "1420 Harbor Avenue, Seattle, WA 98101",
            "support@northwind.example",
            "",
            "INVOICE",
            "Invoice Number: NW-2026-0417",
            "Invoice Date: November 3, 2026",
            "From: Northwind Trading Co.",
            "Bill To: Contoso Retail Group",
            "",
            "Description                    Amount",
            "Ergonomic desk lamps (24)      USD 1,240.00",
            "Subtotal: USD 1,240.00",
            "Sales Tax (8%): USD 99.20",
            "Total Amount: USD 1,339.20",
            "",
            "Payment due within 30 days. All amounts in USD.",
        ),
    },
    {
        "file": "brightline_invoice_BL-88213.pdf",
        "vendor": "Brightline Studio LLC",
        "invoice_number": "BL-88213",
        "date": "2026-11-18",
        "subtotal": "860.00",
        "tax": "172.00",
        "total": "1032.00",
        "currency": "EUR",
        "lines": (
            "BRIGHTLINE STUDIO LLC",
            "18 Rue des Artisans, 75011 Paris, France",
            "billing@brightline.example",
            "",
            "INVOICE",
            "Invoice #: BL-88213",
            "Date: 2026-11-18",
            "Vendor: Brightline Studio LLC",
            "Bill To: Meridian GmbH",
            "",
            "Description                    Amount",
            "Brand identity workshop         EUR 860.00",
            "Subtotal: EUR 860.00",
            "VAT (20%): EUR 172.00",
            "Amount Due: EUR 1,032.00",
            "",
            "Currency: EUR. Thank you for your business.",
        ),
    },
    {
        "file": "harbor_receipt_HP-55120.pdf",
        "vendor": "Harbor Print & Paper",
        "invoice_number": "HP-55120",
        "date": "2026-12-02",
        "subtotal": "48.50",
        "tax": "9.70",
        "total": "58.20",
        "currency": "GBP",
        "lines": (
            "HARBOR PRINT & PAPER",
            "7 Quay Street, Bristol BS1 4EX, United Kingdom",
            "hello@harborprint.example",
            "",
            "RECEIPT",
            "Receipt No: HP-55120",
            "Receipt Date: Dec 2, 2026",
            "Seller: Harbor Print & Paper",
            "",
            "Item                           Amount",
            "Archival paper pack             GBP 48.50",
            "Subtotal: GBP 48.50",
            "Tax: GBP 9.70",
            "Grand Total: GBP 58.20",
            "",
            "All amounts in GBP.",
        ),
    },
)


def generate_demo_pdfs(folder: Path,
                       extra_invoices: Iterable[Dict[str, Any]] = ()) -> List[Dict[str, Any]]:
    """Create the three demo invoices plus any caller-supplied extras."""

    folder.mkdir(parents=True, exist_ok=True)
    written: List[Dict[str, Any]] = []
    for spec in tuple(DEMO_INVOICES) + tuple(extra_invoices):
        write_text_pdf(folder / spec["file"], spec["lines"])
        written.append(dict(spec))
    return written


# ---------------------------------------------------------------------------
# Scanning, CSV/JSON output, and demo validation
# ---------------------------------------------------------------------------

def discover_pdfs(folder: Path, recursive: bool = True) -> List[Path]:
    if not folder.exists():
        raise InvoiceError(f"input folder does not exist: {folder}")
    if not folder.is_dir():
        raise InvoiceError(f"input path is not a folder: {folder}")
    pattern = "**/*.pdf" if recursive else "*.pdf"
    files = [path for path in folder.glob(pattern) if path.is_file()]
    return sorted(files, key=lambda path: str(path).lower())


def summarize(records: Sequence[InvoiceRecord], folder: Path,
              scanned: int) -> Dict[str, Any]:
    totals: Dict[str, Dict[str, Any]] = {}
    missing: Dict[str, int] = {}
    for record in records:
        for field_name in ("invoice_number", "date", "vendor", "subtotal",
                           "tax", "total", "currency"):
            value = getattr(record, field_name)
            if value in (None, ""):
                missing[field_name] = missing.get(field_name, 0) + 1
        currency = record.currency or "UNKNOWN"
        bucket = totals.setdefault(
            currency,
            {"documents": 0, "subtotal": Decimal("0"), "tax": Decimal("0"),
             "total": Decimal("0")},
        )
        bucket["documents"] += 1
        for key in ("subtotal", "tax", "total"):
            value = getattr(record, key)
            if value is not None:
                bucket[key] += value

    totals_out: Dict[str, Dict[str, Any]] = {}
    for currency, bucket in sorted(totals.items()):
        totals_out[currency] = {
            "documents": bucket["documents"],
            "subtotal": f"{bucket['subtotal']:.2f}",
            "tax": f"{bucket['tax']:.2f}",
            "total": f"{bucket['total']:.2f}",
        }

    status_counts = {"ok": 0, "partial": 0, "failed": 0}
    for record in records:
        status_counts[record.status] = status_counts.get(record.status, 0) + 1

    return {
        "tool": "pdf-invoice-parser-cli",
        "version": VERSION,
        "generated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "input_dir": str(folder.resolve()),
        "documents_scanned": scanned,
        "documents_extracted": len(records) - status_counts["failed"],
        "documents_failed": status_counts["failed"],
        "status_counts": status_counts,
        "totals_by_currency": totals_out,
        "missing_field_counts": dict(sorted(missing.items())),
        "documents": [record.to_dict() for record in records],
    }


def write_outputs(records: Sequence[InvoiceRecord], folder: Path, out_dir: Path,
                  custom_fields: Sequence[str] = ()) -> Tuple[Path, Path, Dict[str, Any]]:
    out_dir.mkdir(parents=True, exist_ok=True)
    csv_path = out_dir / CSV_NAME
    json_path = out_dir / JSON_NAME

    fieldnames = ["source_file", "invoice_number", "date", "vendor", "subtotal",
                  "tax", "total", "currency", "status", "notes", *custom_fields]
    with csv_path.open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        for record in records:
            writer.writerow(record.to_row(custom_fields))

    summary = summarize(records, folder, len(records))
    json_path.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n",
                         encoding="utf-8")
    return csv_path, json_path, summary


def print_summary(records: Sequence[InvoiceRecord], summary: Dict[str, Any],
                  csv_path: Path, json_path: Path) -> None:
    status = summary["status_counts"]
    print(f"Scanned {summary['documents_scanned']} PDF(s)")
    print(f"Extracted: ok={status.get('ok', 0)} | "
          f"partial={status.get('partial', 0)} | failed={status.get('failed', 0)}")
    for currency, bucket in summary["totals_by_currency"].items():
        print(f"{currency}: {bucket['documents']} invoice(s), "
              f"total {bucket['total']}")
    if summary["missing_field_counts"]:
        missing = ", ".join(f"{key}={value}" for key, value
                            in summary["missing_field_counts"].items())
        print(f"Missing fields: {missing}")
    failed = [record for record in records if record.status == "failed"]
    for record in failed[:5]:
        print(f"  ! {record.source_file}: {'; '.join(record.notes)}")
    if len(failed) > 5:
        print(f"  ! ... and {len(failed) - 5} more failed file(s)")
    print(f"CSV : {csv_path}")
    print(f"JSON: {json_path}")


def run_scan(folder: Path, out_dir: Path, recursive: bool = True,
             quiet: bool = False, labels: Optional[Dict[str, Sequence[str]]] = None,
             custom_field_specs: Optional[Sequence[Dict[str, str]]] = None
             ) -> Tuple[List[InvoiceRecord], Dict[str, Any], Path, Path]:
    files = discover_pdfs(folder, recursive=recursive)
    if not files:
        raise InvoiceError(f"no PDF files found in {folder}")
    records = [
        extract_invoice(path, labels=labels, custom_fields=custom_field_specs)
        for path in files
    ]
    custom_names = [spec["name"] for spec in (custom_field_specs or ())
                    if spec.get("name")]
    csv_path, json_path, summary = write_outputs(records, folder, out_dir,
                                                custom_fields=custom_names)
    if not quiet:
        print_summary(records, summary, csv_path, json_path)
    return records, summary, csv_path, json_path


def run_demo(out_dir: Path) -> int:
    input_dir = out_dir / "input"
    if out_dir.exists():
        # Demo output is disposable; keep unrelated files untouched.
        for path in input_dir.glob("*.pdf"):
            path.unlink()
    generate_demo_pdfs(input_dir)
    try:
        records, summary, csv_path, json_path = run_scan(
            input_dir, out_dir, recursive=False
        )
    except InvoiceError as exc:
        print(f"[FAIL] {exc}")
        return 1

    by_number = {record.invoice_number: record for record in records}
    failures: List[str] = []
    for spec in DEMO_INVOICES:
        record = by_number.get(spec["invoice_number"])
        if record is None:
            failures.append(f"{spec['invoice_number']}: not extracted")
            continue
        checks = {
            "date": spec["date"],
            "vendor": spec["vendor"],
            "total": spec["total"],
            "currency": spec["currency"],
        }
        for field_name, expected in checks.items():
            actual = getattr(record, field_name)
            if field_name == "total":
                actual = record.money(record.total)
            if actual != expected:
                failures.append(
                    f"{spec['invoice_number']}.{field_name}: "
                    f"expected {expected!r}, got {actual!r}"
                )

    if failures:
        print("[FAIL] Demo validation failed:")
        for failure in failures:
            print(f"  - {failure}")
        print(f"CSV : {csv_path}")
        return 1

    print(f"[OK] Demo validated: {len(DEMO_INVOICES)}/{len(DEMO_INVOICES)} "
          "invoices match expected values")
    print(f"Demo input: {input_dir}")
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="invoice_parser.py",
        description="Batch-extract invoice fields from English PDF files into CSV + JSON.",
    )
    parser.add_argument(
        "input", nargs="?", default=None,
        help="Folder containing PDF invoices/receipts (default: current folder).",
    )
    parser.add_argument(
        "--out-dir", default=None,
        help="Output folder (default: invoice_output, or demo_output with --demo).",
    )
    parser.add_argument(
        "--demo", action="store_true",
        help="Generate three realistic demo PDF invoices and verify extraction.",
    )
    parser.add_argument(
        "--no-recursive", action="store_true",
        help="Only scan the top level of the input folder.",
    )
    parser.add_argument(
        "--quiet", action="store_true", help="Suppress the console summary.",
    )
    parser.add_argument(
        "--version", action="version", version=f"%(prog)s {VERSION}",
    )
    return parser


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = build_parser().parse_args(argv)

    if args.demo:
        out_dir = Path(args.out_dir) if args.out_dir else Path("demo_output")
        return run_demo(out_dir)

    if not args.input:
        print("[ERROR] Pass a folder of PDF invoices, or use --demo.", file=sys.stderr)
        return 2

    folder = Path(args.input).expanduser()
    out_dir = Path(args.out_dir) if args.out_dir else Path("invoice_output")
    try:
        records, summary, _, _ = run_scan(
            folder, out_dir, recursive=not args.no_recursive, quiet=args.quiet
        )
    except InvoiceError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2
    except ImportError as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 2

    return 0 if summary["documents_extracted"] > 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
