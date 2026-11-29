from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Annotated, Any
from uuid import UUID

from fastapi import Depends, FastAPI
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from .database import engine
from .models import Invoice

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


def get_db() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


@app.get("/")
async def root():
    return {"message": "Hello World"}


@app.get("/invoices", response_model=list[InvoiceWithAnalysisResponse])
def list_invoices(db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    """All invoices, each joined with its vendor and its analysis (null if not analysed yet)."""
    invoices = db.scalars(
        select(Invoice)
        .options(selectinload(Invoice.vendor), selectinload(Invoice.analyses))
        .order_by(Invoice.invoice_number)
    ).all()
    return [
        {
            **{field: getattr(invoice, field) for field in InvoiceWithAnalysisResponse.model_fields
               if hasattr(Invoice, field)},
            "vendor_code": invoice.vendor.vendor_code,
            "vendor_name": invoice.vendor.legal_name,
            # the pipeline keeps one analysis per invoice; take the last if there are several
            "analysis": invoice.analyses[-1] if invoice.analyses else None,
        }
        for invoice in invoices
    ]
