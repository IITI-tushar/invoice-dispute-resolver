from collections.abc import Iterator
from datetime import date
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import Depends, FastAPI
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select
from sqlalchemy.orm import Session

from .database import engine
from .models import Invoice

app = FastAPI()


class InvoiceResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    invoice_id: UUID
    vendor_id: UUID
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


def get_db() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


@app.get("/")
async def root():
    return {"message": "Hello World"}


@app.get("/invoices", response_model=list[InvoiceResponse])
def list_invoices(db: Annotated[Session, Depends(get_db)]) -> list[Invoice]:
    return list(db.scalars(select(Invoice)).all())
