"""AI review: explain every finding on every invoice in plain English.

    python -m backend.pipeline.analyze       # first: rule checks fill the analysis table
    python -m backend.pipeline.llm_review    # then: adds the AI review to the same rows

Builds on the `analysis` rows that analyze.py wrote - it never decides what is wrong.
For each invoice the LLM gets:
    system prompt -> the contract rules (read from Shared_Contract_Rules.pdf)
    message       -> the invoice row, its PO / shipment row and the rule-check findings

The LLM only writes the title, "why it matters" and a one-line summary. Rules, amounts and
supporting values are copied from the db rows, never from the LLM, and it can't add findings.
If the LLM is unavailable or fails, template text is used, so a run never breaks.

Saves into analysis.llm_review / analysis.llm_reviewed_at. analyze.py recreates the analysis
rows, so run this again after every analyze.py run.
"""

import json
import os
from datetime import datetime, timezone
from pathlib import Path

import pymupdf
import requests
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from backend.database import create_schema, engine
from backend.models import Invoice, PurchaseOrder

try:
    from .groq_key import GROQ_API_KEY as _LOCAL_KEY  # local, git-ignored
except ImportError:
    _LOCAL_KEY = None

GROQ_KEY = os.environ.get("GROQ_API_KEY") or _LOCAL_KEY
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"

RULES_PDF = Path(__file__).resolve().parents[2] / "data" / "Reference_Data" / "Shared_Contract_Rules.pdf"
RULE_HEADINGS = ["Fuel", "Price", "Quantity", "Extra charges", "Delivery SLA", "Exceptions", "Tax"]

# which contract rule each check in analyze.py belongs to (missing = a records check)
CHECK_RULE = {
    "unit_price": "Price",
    "quantity_vs_received": "Quantity",
    "no_receipt": "Quantity",
    "accessorial_unapproved": "Extra charges",
    "gst_math": "Tax",
}

# the db fields that back up each check: (source, field)
EVIDENCE_FIELDS = {
    "duplicate_file": [("invoice", "invoice_number")],
    "duplicate_shipment": [("invoice", "po_number"), ("invoice", "shipment_id")],
    "no_po": [("invoice", "po_number"), ("invoice", "shipment_id")],
    "no_receipt": [("po", "received_quantity"), ("po", "receiver_delivered_at"),
                   ("po", "carrier_delivered_at"), ("po", "record_note")],
    "quantity_vs_po": [("invoice", "quantity"), ("po", "po_quantity")],
    "quantity_vs_received": [("invoice", "quantity"), ("po", "received_quantity"), ("po", "damaged_quantity")],
    "unit_price": [("invoice", "unit_rate"), ("po", "po_unit_rate"), ("po", "record_note")],
    "accessorial_unapproved": [("invoice", "other_charge"), ("po", "record_note")],
    "line_haul_math": [("invoice", "quantity"), ("invoice", "unit_rate"), ("invoice", "line_haul")],
    "subtotal_math": [("invoice", "line_haul"), ("invoice", "fuel_surcharge"),
                      ("invoice", "other_charge"), ("invoice", "subtotal")],
    "gst_math": [("invoice", "subtotal"), ("invoice", "gst")],
    "total_math": [("invoice", "subtotal"), ("invoice", "gst"), ("invoice", "invoice_total")],
}

# used when the LLM is off or fails
DEFAULT_WHY = {
    "duplicate_file": "Paying both copies would pay the same invoice twice.",
    "duplicate_shipment": "The same shipment is billed on more than one invoice, so it could be paid twice.",
    "no_po": "Without a matching PO and shipment nothing else on the invoice can be checked.",
    "no_receipt": "Nobody on our side confirmed what arrived, so we can't verify the quantity we'd pay for.",
    "quantity_vs_po": "We would pay for a different quantity than was ordered.",
    "quantity_vs_received": "We would pay for units the receiver did not accept.",
    "unit_price": "Only the approved PO rate can be paid unless there is a signed PO amendment.",
    "accessorial_unapproved": "Extra charges need PO approval or supporting evidence before they can be paid.",
    "line_haul_math": "Line haul doesn't equal quantity x rate, so the invoice can't be trusted as billed.",
    "subtotal_math": "The charges don't add up to the subtotal, so the total is wrong.",
    "gst_math": "Wrong GST means the invoice total is wrong and the tax records will be off.",
    "total_math": "The total isn't subtotal + GST, so the amount to pay is wrong.",
}

SYSTEM_PROMPT = """You help an accounts payable team review freight invoices.

These are the contract rules:
{rules}

You get one invoice, its PO / shipment record and the findings from checks that code already ran.
The findings and all numbers are final - don't recalculate, change or invent any number, and
don't add problems the checks didn't find.

For every item in "findings" write:
- title: one short sentence saying what is wrong, with the INR amounts from the finding
- why_it_matters: one or two sentences in plain English - which rule it breaks or why it can't be
  verified, and what it means for paying the invoice
Also write "summary": one sentence for the whole invoice saying whether it can be paid as billed.

Reply only with JSON:
{{"summary": "...", "findings": [{{"check": "<check name>", "title": "...", "why_it_matters": "..."}}]}}"""

INVOICE_FIELDS = ["invoice_number", "invoice_date", "po_number", "shipment_id", "quantity", "unit_rate",
                  "line_haul", "fuel_surcharge", "other_charge", "subtotal", "gst", "invoice_total",
                  "vendor_note"]
PO_FIELDS = ["po_number", "shipment_id", "po_unit_rate", "po_quantity", "received_quantity",
             "damaged_quantity", "po_due_at", "carrier_delivered_at", "receiver_delivered_at", "record_note"]


def read_rules():
    """Returns (full_text, {heading: rule}) from the contract rules PDF."""
    with pymupdf.open(RULES_PDF) as doc:
        text = "\n".join(page.get_text() for page in doc)
    rules, current = {}, None
    for line in text.splitlines():
        line = line.strip()
        if line in RULE_HEADINGS:
            current = line
            rules[current] = ""
        elif current and line:
            rules[current] = (rules[current] + " " + line).strip()
    return text, rules


def row_to_dict(row, fields):
    return {f: None if getattr(row, f) is None else str(getattr(row, f)) for f in fields}


def find_po(db, invoice):
    return db.scalar(select(PurchaseOrder).where(
        PurchaseOrder.po_number == invoice.po_number,
        PurchaseOrder.shipment_id == invoice.shipment_id,
    ))


def ask_llm(system_prompt, invoice, po, findings):
    """Returns (summary or None, {check: {title, why_it_matters}}); (None, {}) if the LLM is off / fails."""
    if not GROQ_KEY or not findings:
        return None, {}
    message = {
        "invoice": {"vendor": invoice.vendor.legal_name, **row_to_dict(invoice, INVOICE_FIELDS)},
        "po_shipment_record": row_to_dict(po, PO_FIELDS) if po else None,
        "findings": [{k: f.get(k) for k in ("check", "level", "message", "expected", "actual")} for f in findings],
    }
    try:
        res = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {GROQ_KEY}"},
            json={
                "model": GROQ_MODEL,
                "temperature": 0.2,
                "response_format": {"type": "json_object"},
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": json.dumps(message, indent=2)},
                ],
            },
            timeout=60,
        )
        body = res.json()
        if "choices" not in body:
            raise RuntimeError(body.get("error", {}).get("message", body))
        reply = json.loads(body["choices"][0]["message"]["content"])
        # only keep texts for checks that really were found - the LLM can't add problems
        wanted = {f["check"] for f in findings}
        texts = {f["check"]: f for f in reply.get("findings", []) if f.get("check") in wanted}
        return reply.get("summary"), texts
    except Exception as e:  # network, quota, bad JSON - fall back to templates
        print(f"  llm failed for {invoice.invoice_number} ({e}), using template")
        return None, {}


def supporting_values(check, invoice, po, rules):
    values = []
    for source, field in EVIDENCE_FIELDS.get(check, []):
        row = invoice if source == "invoice" else po
        if row is not None:
            value = getattr(row, field)
            values.append({"source": "invoice" if source == "invoice" else "po_shipment",
                           "field": field, "value": None if value is None else str(value)})
    rule = CHECK_RULE.get(check)
    if rule:
        values.append({"source": "contract", "field": rule, "value": rules.get(rule)})
    return values


def review_invoice(db, invoice, system_prompt, rules):
    """Writes the AI review onto the invoice's analysis row. Returns it, or None if not analysed yet."""
    if not invoice.analyses:
        return None
    analysis = invoice.analyses[-1]
    findings = list(analysis.evidence)
    po = find_po(db, invoice)

    summary, texts = ask_llm(system_prompt, invoice, po, findings)
    reviewed = []
    for f in findings:
        text = texts.get(f["check"], {})
        reviewed.append({
            "check": f["check"],
            "level": f["level"],
            "rule": CHECK_RULE.get(f["check"]),
            "title": text.get("title") or f["message"],
            "why_it_matters": text.get("why_it_matters") or DEFAULT_WHY.get(f["check"]),
            "supporting_values": supporting_values(f["check"], invoice, po, rules),
            "written_by": "llm" if text else "template",
        })

    if not summary:
        summary = ("No problems found; the invoice can proceed to approval." if not findings
                   else f"{len(findings)} problem(s) to resolve before paying: "
                        + "; ".join(r["title"] for r in reviewed))
    # assign a new dict (not edit in place) so SQLAlchemy saves the JSON column
    analysis.llm_review = {
        "model": GROQ_MODEL if texts else None,
        "written_by": "llm" if texts else "template",
        "summary": summary,
        "findings": reviewed,
    }
    analysis.llm_reviewed_at = datetime.now(timezone.utc)
    return analysis.llm_review


def run_all(db):
    """Review every analysed invoice. Returns [(invoice_number, review or None)]."""
    rules_text, rules = read_rules()
    system_prompt = SYSTEM_PROMPT.format(rules=rules_text.strip())
    invoices = db.scalars(
        select(Invoice)
        .options(selectinload(Invoice.analyses), selectinload(Invoice.vendor))
        .order_by(Invoice.invoice_number)
    ).all()
    return [(inv.invoice_number, review_invoice(db, inv, system_prompt, rules)) for inv in invoices]


if __name__ == "__main__":
    create_schema()  # adds the llm_review columns to an existing database
    if not GROQ_KEY:
        print("No GROQ_API_KEY - using template text.")
    with Session(engine) as db, db.begin():
        for number, review in run_all(db):
            if review is None:
                print(f"{number:8} skipped - no analysis yet, run backend.pipeline.analyze first")
            else:
                print(f"{number:8} {len(review['findings'])} finding(s), written by {review['written_by']}")
