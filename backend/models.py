from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import JSON, DateTime, ForeignKey, Numeric, String, Text, UniqueConstraint, func
from sqlalchemy.ext.mutable import MutableList
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, synonym


class Base(DeclarativeBase):
    pass


class Vendor(Base):
    __tablename__ = "vendor"

    vendor_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_code: Mapped[str] = mapped_column(unique=True)
    legal_name: Mapped[str]

    invoices: Mapped[list[Invoice]] = relationship(back_populates="vendor")
    purchase_orders: Mapped[list[PurchaseOrder]] = relationship(back_populates="vendor")


class PurchaseOrder(Base):
    """One PO/shipment row from Vendor_PO_Shipment_Data.xlsx. Amounts are in INR.

    Reference data only: invoice-side values are kept as recorded in the workbook,
    and ``invoice_number`` is a plain value rather than a link to ``invoice``.
    """

    __tablename__ = "purchase_order"
    __table_args__ = (UniqueConstraint("po_number", "shipment_id"),)

    purchase_order_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_id: Mapped[UUID] = mapped_column(ForeignKey("vendor.vendor_id"), index=True)
    case_id: Mapped[str] = mapped_column(unique=True)
    invoice_number: Mapped[str | None]
    po_number: Mapped[str]
    shipment_id: Mapped[str]
    po_unit_rate: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    invoice_unit_rate: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    po_quantity: Mapped[int]
    invoice_quantity: Mapped[int | None]
    received_quantity: Mapped[int | None]
    damaged_quantity: Mapped[int | None]
    po_due_at: Mapped[datetime | None]
    carrier_delivered_at: Mapped[datetime | None]
    receiver_delivered_at: Mapped[datetime | None]
    line_haul: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    fuel_surcharge: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    other_charge: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    gst_on_invoice: Mapped[Decimal | None] = mapped_column(Numeric(18, 2))
    record_note: Mapped[str | None] = mapped_column(Text)

    vendor: Mapped[Vendor] = relationship(back_populates="purchase_orders")


class Invoice(Base):
    __tablename__ = "invoice"
    __table_args__ = (UniqueConstraint("vendor_id", "invoice_number"),)

    invoice_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    vendor_id: Mapped[UUID] = mapped_column(ForeignKey("vendor.vendor_id"))
    invoice_number: Mapped[str]
    invoice_date: Mapped[date | None]
    po_number: Mapped[str | None]
    shipment_id: Mapped[str | None]
    currency: Mapped[str | None] = mapped_column(String(3))
    quantity: Mapped[int]
    unit_rate: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    line_haul: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    fuel_surcharge: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    other_charge: Mapped[Decimal] = mapped_column(Numeric(18, 2), default=Decimal("0.00"))
    subtotal: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    gst: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    invoice_total: Mapped[Decimal] = mapped_column(Numeric(18, 2))
    billed_total = synonym("invoice_total")
    workflow_status: Mapped[str] = mapped_column(default="received")
    vendor_note: Mapped[str | None] = mapped_column(Text)

    vendor: Mapped[Vendor] = relationship(back_populates="invoices")
    analyses: Mapped[list[Analysis]] = relationship(back_populates="invoice")
    documents: Mapped[list[SourceDocument]] = relationship(back_populates="invoice")
    actions: Mapped[list[ActionLog]] = relationship(
        back_populates="invoice", order_by="ActionLog.created_at"
    )


class SourceDocument(Base):
    __tablename__ = "source_document"

    document_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    invoice_id: Mapped[UUID | None] = mapped_column(ForeignKey("invoice.invoice_id"), index=True)
    document_type: Mapped[str]
    original_filename: Mapped[str]
    file_path: Mapped[str]
    # set per file, e.g. a copy that arrived through a second channel
    intake_note: Mapped[str | None] = mapped_column(Text)
    ingested_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    invoice: Mapped[Invoice | None] = relationship(back_populates="documents")


class Contract(Base):
    __tablename__ = "contract"

    contract_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    document_id: Mapped[UUID] = mapped_column(ForeignKey("source_document.document_id"), index=True)
    document: Mapped[SourceDocument] = relationship()


class Analysis(Base):
    __tablename__ = "analysis"

    analysis_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    invoice_id: Mapped[UUID] = mapped_column(ForeignKey("invoice.invoice_id"), index=True)
    summary: Mapped[str | None] = mapped_column(Text)
    critical_level: Mapped[int]
    evidence: Mapped[list[dict[str, Any]]] = mapped_column(MutableList.as_mutable(JSON), default=list)
    # Written by pipeline/llm_review.py on top of the rule checks above:
    # {"model", "summary", "findings": [{check, rule, title, why_it_matters, supporting_values, written_by}]}
    llm_review: Mapped[dict[str, Any] | None] = mapped_column(JSON)
    llm_reviewed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    invoice: Mapped[Invoice] = relationship(back_populates="analyses")


class ActionLog(Base):
    """One row per decision a person takes on an invoice (approve, reject, dispute, hold).

    Append-only: rows are never updated or deleted, so this is the invoice's decision history.
    """

    __tablename__ = "action_log"

    action_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    invoice_id: Mapped[UUID] = mapped_column(ForeignKey("invoice.invoice_id"), index=True)
    action: Mapped[str]
    from_status: Mapped[str]
    to_status: Mapped[str]
    actor: Mapped[str]
    role: Mapped[str]
    comment: Mapped[str | None] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())

    invoice: Mapped[Invoice] = relationship(back_populates="actions")


class AgentRun(Base):
    """One run of the rule agent (pipeline/agent.py) over the whole database.

    ``transcript`` keeps every query the agent ran and what it returned, for audit.
    """

    __tablename__ = "agent_run"

    run_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    model: Mapped[str]
    # running, finished, incomplete (hit the step limit), failed, interrupted
    status: Mapped[str]
    summary: Mapped[str | None] = mapped_column(Text)
    steps: Mapped[int] = mapped_column(default=0)
    transcript: Mapped[list[dict[str, Any]]] = mapped_column(JSON, default=list)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    rules: Mapped[list[AgentRule]] = relationship(back_populates="run", order_by="AgentRule.severity.desc()")


class AgentRule(Base):
    """One contract rule the agent turned into SQL. The query returns every violating invoice."""

    __tablename__ = "agent_rule"

    agent_rule_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    run_id: Mapped[UUID] = mapped_column(ForeignKey("agent_run.run_id"), index=True)
    name: Mapped[str]  # short id the agent chose, e.g. fuel_cap
    rule: Mapped[str]  # contract heading, e.g. Fuel
    severity: Mapped[int]  # 1 can't verify, 2 rule broken / amount wrong, 3 would pay twice
    constraint: Mapped[str] = mapped_column(Text)  # the rule as a checkable condition
    why_it_matters: Mapped[str | None] = mapped_column(Text)
    query: Mapped[str] = mapped_column(Text)
    columns: Mapped[list[str]] = mapped_column(JSON, default=list)

    run: Mapped[AgentRun] = relationship(back_populates="rules")
    violations: Mapped[list[AgentFlag]] = relationship(back_populates="agent_rule")


class AgentFlag(Base):
    """One invoice returned by an AgentRule query. Advice only: never changes the invoice's status.

    ``row`` is the query's result row for this invoice, so the evidence comes from the
    database, not from the LLM.
    """

    __tablename__ = "agent_flag"

    flag_id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    agent_rule_id: Mapped[UUID] = mapped_column(ForeignKey("agent_rule.agent_rule_id"), index=True)
    invoice_id: Mapped[UUID | None] = mapped_column(ForeignKey("invoice.invoice_id"), index=True)
    invoice_number: Mapped[str]
    row: Mapped[dict[str, Any]] = mapped_column(JSON, default=dict)

    agent_rule: Mapped[AgentRule] = relationship(back_populates="violations")
