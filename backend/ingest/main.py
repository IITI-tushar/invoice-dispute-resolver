"""Read the invoice PDFs and the PO/shipment workbook, and save them as models.

Run from this folder with ``python main.py``. Safe to re-run: rows that are
already in the database are reused, not duplicated.
"""
import os
import re
import sys
from datetime import datetime
from decimal import Decimal

from openpyxl import load_workbook
from sqlalchemy import select
from sqlalchemy.orm import Session

from pdf_parser import parse_invoice_pdf

# this file runs as a script, so make the repo root importable for `backend.*`
sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from backend.database import create_schema, engine  # noqa: E402
from backend.models import Invoice, PurchaseOrder, SourceDocument, Vendor  # noqa: E402

invoice_folder = "/home/prince/Desktop/HCLTECH-hackathon/data/Invoices"
vendor_file = "/home/prince/Desktop/HCLTECH-hackathon/data/Reference_Data/Vendor_PO_Shipment_Data.xlsx"


def read_invoices(folder):
    """Parse every PDF in the folder into the dicts from parse_invoice_pdf."""
    invoices = []
    for file_name in sorted(os.listdir(folder)):
        if file_name.lower().endswith(".pdf"):
            file_path = os.path.join(folder, file_name)
            with open(file_path, "rb") as pdf_file:
                invoice = parse_invoice_pdf(pdf_file.read(), file_name)
            invoice["file_path"] = os.path.abspath(file_path)
            invoices.append(invoice)
    return invoices


def read_po_rows(path):
    """Return the workbook rows as dicts keyed by the header row."""
    workbook = load_workbook(path, data_only=True, read_only=True)
    try:
        rows = workbook.active.iter_rows(values_only=True)
        headers = next(rows)
        return [dict(zip(headers, row)) for row in rows if any(v is not None for v in row)]
    finally:
        workbook.close()


def to_datetime(value):
    """'08-Dec-2026 17:00' -> datetime. Blank or 'Not recorded' -> None."""
    if isinstance(value, datetime):
        return value
    if value is None:
        return None
    try:
        return datetime.strptime(str(value).strip(), "%d-%b-%Y %H:%M")
    except ValueError:
        return None


def to_decimal(value):
    return None if value is None else Decimal(str(value))


def vendor_code_for(name):
    """'Apex Roadways' -> 'apex-roadways'. The data has no vendor code of its own."""
    return re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")


def get_or_create_vendor(session, name):
    name = name.strip()
    vendor = session.scalar(select(Vendor).where(Vendor.legal_name == name))
    if vendor is None:
        vendor = Vendor(vendor_code=vendor_code_for(name), legal_name=name)
        session.add(vendor)
        session.flush()
    return vendor


def purchase_order_from_row(row, vendor):
    """Build a PurchaseOrder from one workbook row (not added to a session)."""
    return PurchaseOrder(
        vendor=vendor,
        case_id=str(row["Case_ID"]).strip(),
        invoice_number=row["Invoice_No"],
        po_number=row["PO_No"],
        shipment_id=row["Shipment_ID"],
        po_unit_rate=to_decimal(row["PO_Unit_Rate_INR"]),
        invoice_unit_rate=to_decimal(row["Invoice_Unit_Rate_INR"]),
        po_quantity=row["PO_Qty"],
        invoice_quantity=row["Invoice_Qty"],
        received_quantity=row["Received_Qty"],
        damaged_quantity=row["Damaged_Qty"],
        po_due_at=to_datetime(row["PO_Due_Time"]),
        carrier_delivered_at=to_datetime(row["Carrier_Delivery_Time"]),
        receiver_delivered_at=to_datetime(row["Receiver_Delivery_Time"]),
        line_haul=to_decimal(row["Line_Haul_INR"]),
        fuel_surcharge=to_decimal(row["Fuel_INR"]),
        other_charge=to_decimal(row["Other_Charge_INR"]),
        gst_on_invoice=to_decimal(row["GST_On_Invoice_INR"]),
        record_note=row["Record_Note"],
    )


def invoice_from_parsed(parsed, vendor):
    """Build an Invoice from a parse_invoice_pdf dict (not added to a session)."""
    return Invoice(
        vendor=vendor,
        invoice_number=parsed["invoice_no"],
        invoice_date=parsed["invoice_date"],
        po_number=parsed["po_no"],
        shipment_id=parsed["shipment_no"],
        currency="INR",
        quantity=parsed["quantity"],
        unit_rate=parsed["unit_rate"],
        line_haul=parsed["line_haul"],
        fuel_surcharge=parsed["fuel_surcharge"],
        other_charge=parsed["other_charge"],
        subtotal=parsed["subtotal"],
        gst=parsed["gst"],
        invoice_total=parsed["total"],
        vendor_note=parsed["vendor_note"],
    )


def save_models(session, invoices, po_rows):
    """Create vendors, purchase orders, invoices and source documents.

    A second PDF with the same vendor + invoice number (e.g. AR-401_copy) does
    not create a second invoice; its file is attached to the existing one.
    Invoices with missing required fields are skipped and returned.
    """
    counts = {"vendors": 0, "purchase_orders": 0, "invoices": 0, "documents": 0}
    skipped = []
    vendors_before = len(session.scalars(select(Vendor.vendor_id)).all())

    for row in po_rows:
        vendor = get_or_create_vendor(session, row["Vendor"])
        exists = session.scalar(
            select(PurchaseOrder).where(PurchaseOrder.case_id == str(row["Case_ID"]).strip())
        )
        if exists is None:
            session.add(purchase_order_from_row(row, vendor))
            counts["purchase_orders"] += 1

    for parsed in invoices:
        if parsed["needs_ocr"] or parsed["missing_fields"]:
            skipped.append(parsed)
            continue

        vendor = get_or_create_vendor(session, parsed["vendor_name"])
        invoice = session.scalar(
            select(Invoice).where(
                Invoice.vendor_id == vendor.vendor_id,
                Invoice.invoice_number == parsed["invoice_no"],
            )
        )
        if invoice is None:
            invoice = invoice_from_parsed(parsed, vendor)
            session.add(invoice)
            session.flush()
            counts["invoices"] += 1
        elif invoice.vendor_note is None and parsed["vendor_note"]:
            invoice.vendor_note = parsed["vendor_note"]  # fill rows saved before this column existed

        document = session.scalar(
            select(SourceDocument).where(SourceDocument.file_path == parsed["file_path"])
        )
        if document is None:
            session.add(SourceDocument(
                invoice_id=invoice.invoice_id,
                document_type="invoice",
                original_filename=parsed["file_name"],
                file_path=parsed["file_path"],
                intake_note=parsed["intake_note"],
            ))
            counts["documents"] += 1
        elif document.intake_note is None and parsed["intake_note"]:
            document.intake_note = parsed["intake_note"]

    session.flush()
    counts["vendors"] = len(session.scalars(select(Vendor.vendor_id)).all()) - vendors_before
    return counts, skipped


if __name__ == "__main__":
    create_schema()
    invoices = read_invoices(invoice_folder)
    po_rows = read_po_rows(vendor_file)
    with Session(engine) as session, session.begin():
        counts, skipped = save_models(session, invoices, po_rows)
    print("Created:", ", ".join(f"{n} {name}" for name, n in counts.items()))
    for parsed in skipped:
        print(f"Skipped {parsed['file_name']}: missing {parsed['missing_fields'] or 'text (needs OCR)'}")
