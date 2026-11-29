from collections.abc import Iterator
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .database import engine
from .models import Invoice, PurchaseOrder, SourceDocument

app = FastAPI()

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class AnalysisResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    analysis_id: UUID
    summary: str | None
    critical_level: int
    evidence: list[dict[str, Any]]


class PurchaseOrderResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    case_id: str
    po_number: str
    shipment_id: str
    po_unit_rate: Decimal
    po_quantity: int
    received_quantity: int | None
    damaged_quantity: int | None
    po_due_at: datetime | None
    carrier_delivered_at: datetime | None
    receiver_delivered_at: datetime | None
    record_note: str | None


class DocumentResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    document_id: UUID
    document_type: str
    original_filename: str
    intake_note: str | None
    ingested_at: datetime


class InvoiceWithAnalysisResponse(BaseModel):
    invoice_id: UUID
    vendor_id: UUID
    vendor_code: str
    vendor_name: str
    invoice_number: str
    invoice_date: date | None
    po_number: str | None
    shipment_id: str | None
    currency: str | None
    quantity: int
    unit_rate: Decimal
    line_haul: Decimal
    fuel_surcharge: Decimal
    other_charge: Decimal
    subtotal: Decimal
    gst: Decimal
    invoice_total: Decimal
    workflow_status: str
    vendor_note: str | None
    analysis: AnalysisResponse | None
    purchase_order: PurchaseOrderResponse | None
    documents: list[DocumentResponse]


def get_db() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


@app.get("/")
async def root():
    return {"message": "Hello World"}


@app.get("/invoices", response_model=list[InvoiceWithAnalysisResponse])
def list_invoices(db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    """All invoices, each joined with its vendor, analysis (null if not analysed yet),
    matching PO record (by PO number + shipment) and source documents."""
    invoices = db.scalars(
        select(Invoice)
        .options(
            selectinload(Invoice.vendor),
            selectinload(Invoice.analyses),
            selectinload(Invoice.documents),
        )
        .order_by(Invoice.invoice_number)
    ).all()
    purchase_orders = {
        (po.po_number, po.shipment_id): po for po in db.scalars(select(PurchaseOrder))
    }
    return [
        {
            **{field: getattr(invoice, field) for field in InvoiceWithAnalysisResponse.model_fields
               if hasattr(Invoice, field)},
            "vendor_code": invoice.vendor.vendor_code,
            "vendor_name": invoice.vendor.legal_name,
            # the pipeline keeps one analysis per invoice; take the last if there are several
            "analysis": invoice.analyses[-1] if invoice.analyses else None,
            "purchase_order": purchase_orders.get((invoice.po_number, invoice.shipment_id)),
            "documents": sorted(invoice.documents, key=lambda d: d.ingested_at),
        }
        for invoice in invoices
    ]


@app.get("/documents/{document_id}/file")
def get_document_file(document_id: UUID, db: Annotated[Session, Depends(get_db)]) -> FileResponse:
    """Serve a source document (e.g. the invoice PDF) so the browser can open it."""
    document = db.get(SourceDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    if not Path(document.file_path).is_file():
        raise HTTPException(status_code=404, detail="File missing on disk")
    return FileResponse(
        document.file_path,
        filename=document.original_filename,
        content_disposition_type="inline",
    )
