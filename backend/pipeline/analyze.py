
import os
import sys
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "..")))
from backend.database import engine
from backend.models import Analysis, Base, Invoice, PurchaseOrder

GST_RATE = Decimal("0.18")
CENT = Decimal("0.01")

DUPLICATE, WRONG, CHECK = 3, 2, 1

# Statuses the pipeline owns. Anything else (e.g. approved, disputed) was set by a
# person and is left alone on re-analysis.
AUTOMATIC_STATUSES = {"received", "needs_review", "ready_for_approval"}


def money(value):
    return Decimal(value).quantize(CENT)


def finding(check, level, message, expected=None, actual=None):
    return {
        "check": check,
        "level": level,
        "message": message,
        "expected": None if expected is None else str(expected),
        "actual": None if actual is None else str(actual),
    }


def check_duplicates(session, invoice):
    findings = []
    if len(invoice.documents) > 1:
        files = ", ".join(sorted(d.original_filename for d in invoice.documents))
        message = f"Invoice {invoice.invoice_number} was submitted {len(invoice.documents)} times: {files}"
        # the intake note says how a copy arrived, e.g. "Copy received from second channel"
        intake = [f"{d.original_filename}: {d.intake_note}" for d in invoice.documents if d.intake_note]
        if intake:
            message += " (" + "; ".join(intake) + ")"
        findings.append(finding("duplicate_file", DUPLICATE, message))

    others = session.scalars(
        select(Invoice.invoice_number).where(
            Invoice.vendor_id == invoice.vendor_id,
            Invoice.po_number == invoice.po_number,
            Invoice.shipment_id == invoice.shipment_id,
            Invoice.invoice_id != invoice.invoice_id,
        )
    ).all()
    if others:
        findings.append(finding(
            "duplicate_shipment", DUPLICATE,
            f"Same PO {invoice.po_number} / shipment {invoice.shipment_id} is also billed on {', '.join(others)}",
        ))
    return findings


def check_against_po(invoice, po):
    if po is None:
        return [finding("no_po", CHECK, f"No PO record for {invoice.po_number} / {invoice.shipment_id}")]

    findings = []
    if invoice.quantity != po.po_quantity:
        findings.append(finding(
            "quantity_vs_po", WRONG, "Invoice quantity differs from PO quantity",
            po.po_quantity, invoice.quantity,
        ))

    if po.received_quantity is None:
        findings.append(finding(
            "no_receipt", CHECK, "No receiver-confirmed quantity, so the billed quantity can't be verified",
        ))
    elif invoice.quantity > po.received_quantity:
        findings.append(finding(
            "quantity_vs_received", WRONG,
            f"Billed for {invoice.quantity} but only {po.received_quantity} accepted"
            + (f" ({po.damaged_quantity} damaged)" if po.damaged_quantity else ""),
            po.received_quantity, invoice.quantity,
        ))

    if money(invoice.unit_rate) != money(po.po_unit_rate):
        findings.append(finding(
            "unit_price", WRONG, "Invoice unit rate differs from the approved PO rate",
            money(po.po_unit_rate), money(invoice.unit_rate),
        ))
    return findings

def check_accessorial(invoice):
    """Contract rule: an accessorial charge needs PO approval or supporting evidence.

    The PO records have no list of approved charges, so the only way to approve
    one is a supporting document attached to the invoice.
    """
    if money(invoice.other_charge) <= 0:
        return []
    message = f"Extra charge of {money(invoice.other_charge)} has no PO approval or supporting evidence"
    if invoice.vendor_note:
        message += f" (note: {invoice.vendor_note})"
    return [finding("accessorial_unapproved", WRONG, message, money(0), money(invoice.other_charge))]


def check_totals(invoice):
    findings = []
    expected_line_haul = money(invoice.quantity * invoice.unit_rate)
    expected_subtotal = money(invoice.line_haul + invoice.fuel_surcharge + invoice.other_charge)
    expected_gst = money(invoice.subtotal * GST_RATE)
    expected_total = money(invoice.subtotal + invoice.gst)

    for check, label, expected, actual in (
        ("line_haul_math", "Line haul is not quantity x unit rate", expected_line_haul, invoice.line_haul),
        ("subtotal_math", "Subtotal is not line haul + fuel + other", expected_subtotal, invoice.subtotal),
        ("gst_math", "GST is not 18% of subtotal", expected_gst, invoice.gst),
        ("total_math", "Total is not subtotal + GST", expected_total, invoice.invoice_total),
    ):
        if money(actual) != expected:
            findings.append(finding(check, WRONG, label, expected, money(actual)))
    return findings


def analyze_invoice(session, invoice):
    po = session.scalar(
        select(PurchaseOrder).where(
            PurchaseOrder.po_number == invoice.po_number,
            PurchaseOrder.shipment_id == invoice.shipment_id,
        )
    )
    findings = (
        check_duplicates(session, invoice)
        + check_against_po(invoice, po)
        + check_accessorial(invoice)
        + check_totals(invoice)
    )
    return Analysis(
        invoice_id=invoice.invoice_id,
        summary="; ".join(f["message"] for f in findings) or "No issues found",
        critical_level=max((f["level"] for f in findings), default=0),
        evidence=findings,
    )


def analyze_all(session):
    session.execute(delete(Analysis))
    results = []
    for invoice in session.scalars(select(Invoice).order_by(Invoice.invoice_number)):
        analysis = analyze_invoice(session, invoice)
        session.add(analysis)
        if invoice.workflow_status in AUTOMATIC_STATUSES:
            invoice.workflow_status = "needs_review" if analysis.critical_level > 0 else "ready_for_approval"
        results.append((invoice, analysis))
    return results


if __name__ == "__main__":
    Base.metadata.create_all(engine)
    with Session(engine) as session, session.begin():
        for invoice, analysis in analyze_all(session):
            print(f"[{analysis.critical_level}] {invoice.invoice_number}: {analysis.summary}")
