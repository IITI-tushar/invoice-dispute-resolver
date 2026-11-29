"""Read an invoice PDF and turn it into a plain dict.

Works on these invoices because PyMuPDF gives each label and its value
together in one text block, e.g. "Fuel surcharge\nINR 960.00".
"""
import hashlib
import re
from datetime import datetime
from decimal import Decimal, InvalidOperation

import pymupdf

# label printed on the PDF -> key we use everywhere else
LABELS = {
    "Vendor": "vendor_name",
    "Invoice number": "invoice_no",
    "Invoice date": "invoice_date",
    "PO number": "po_no",
    "Shipment ID": "shipment_no",
    "Quantity": "quantity",
    "Unit rate": "unit_rate",
    "Line haul": "line_haul",
    "Fuel surcharge": "fuel_surcharge",
    "Other charge": "other_charge",
    "Subtotal": "subtotal",
    "GST": "gst",
    "Invoice total": "total",
    "Vendor note": "vendor_note",
    "Intake note": "intake_note",
}

# without these we can't check the invoice at all
REQUIRED_FIELDS = [
    "vendor_name", "invoice_no", "po_no", "shipment_no", "quantity",
    "unit_rate", "line_haul", "fuel_surcharge", "subtotal", "gst", "total",
]


def read_pdf(pdf_bytes):
    """Return (full_text, blocks) for a PDF given as bytes."""
    text_parts = []
    blocks = []
    with pymupdf.open(stream=pdf_bytes, filetype="pdf") as doc:
        for page in doc:
            text_parts.append(page.get_text())
            # each block is (x0, y0, x1, y1, text, block_no, block_type)
            for block in page.get_text("blocks"):
                if block[6] == 0:  # 0 = text, 1 = image
                    blocks.append(block[4].strip())
    return "\n".join(text_parts), blocks


def parse_fields(blocks):
    """Find "label\\nvalue" blocks. Values are still plain text here."""
    fields = {}
    for block in blocks:
        if "\n" not in block:
            continue  # title or vendor heading, no value
        label, value = block.split("\n", 1)
        key = LABELS.get(label.strip())
        if key:
            # long values (notes) can wrap over lines, join them back
            fields[key] = " ".join(value.split())
    return fields


def to_money(value):
    if value is None:
        return None
    try:
        return Decimal(value.replace("INR", "").replace(",", "").strip())
    except InvalidOperation:
        return None  # unreadable amount counts as missing, we don't guess


def to_date(value):
    if value is None:
        return None
    try:
        return datetime.strptime(value.strip(), "%d-%b-%Y").date()
    except ValueError:
        return None


def to_int(value):
    if value is None:
        return None
    try:
        return int(value.replace(",", "").strip())
    except ValueError:
        return None


def channel_from_intake_note(note):
    """Fallback for the sample files: an intake note means it came via a second channel.

    Returns (channel, received_date). received_date is None if the note has no date.
    """
    if not note:
        return "primary", None
    match = re.search(r"\d{2}-[A-Za-z]{3}-\d{4}", note)
    return "second_channel", to_date(match.group()) if match else None


def parse_invoice_pdf(pdf_bytes, file_name):
    text, blocks = read_pdf(pdf_bytes)
    raw = parse_fields(blocks)

    invoice = {
        "vendor_name": raw.get("vendor_name"),
        "invoice_no": raw.get("invoice_no"),
        "invoice_date": to_date(raw.get("invoice_date")),
        "po_no": raw.get("po_no"),
        "shipment_no": raw.get("shipment_no"),
        "quantity": to_int(raw.get("quantity")),
        "unit_rate": to_money(raw.get("unit_rate")),
        "line_haul": to_money(raw.get("line_haul")),
        "fuel_surcharge": to_money(raw.get("fuel_surcharge")),
        # no "Other charge" line on the invoice means there is none
        "other_charge": to_money(raw.get("other_charge")) or Decimal("0"),
        "subtotal": to_money(raw.get("subtotal")),
        "gst": to_money(raw.get("gst")),
        "total": to_money(raw.get("total")),
        "vendor_note": raw.get("vendor_note"),
        "intake_note": raw.get("intake_note"),
    }

    invoice["file_name"] = file_name
    invoice["file_hash"] = hashlib.sha256(pdf_bytes).hexdigest()
    invoice["raw_text"] = text
    # a scanned PDF has no text layer, it needs OCR or manual entry
    invoice["needs_ocr"] = not text.strip()
    invoice["missing_fields"] = [f for f in REQUIRED_FIELDS if invoice[f] is None]
    return invoice
