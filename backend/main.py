import threading
from collections.abc import Iterator
from contextlib import asynccontextmanager
from datetime import date, datetime
from decimal import Decimal
from pathlib import Path
from typing import Annotated, Any
from uuid import UUID

from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from pydantic import BaseModel, ConfigDict
from sqlalchemy import select, update
from sqlalchemy.orm import Session, selectinload

from .database import DATA_DIR, create_schema, engine
from .models import AgentRule, AgentRun, Invoice, PurchaseOrder, SourceDocument
from .pipeline import agent, llm_review
from .workflow import WorkflowError, allowed_actions, apply_action


@asynccontextmanager
async def lifespan(_app: FastAPI):
    create_schema()  # adds new tables such as action_log to an existing database
    with Session(engine) as db:  # agent runs cut off by a restart will never finish
        db.execute(update(AgentRun).where(AgentRun.status == "running").values(status="interrupted"))
        db.commit()
    yield


app = FastAPI(lifespan=lifespan)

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


class ActionLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    action_id: UUID
    action: str
    from_status: str
    to_status: str
    actor: str
    role: str
    comment: str | None
    created_at: datetime


class InvoiceAgentFlagResponse(BaseModel):
    """One rule from the latest agent run that this invoice breaks."""

    name: str
    rule: str
    severity: int
    constraint: str
    why_it_matters: str | None
    row: dict[str, Any]  # the query's result row for this invoice = the evidence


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
    actions: list[ActionLogResponse]
    allowed_actions: list[str]
    # AI review of the findings (pipeline/llm_review.py); null until it has run
    llm_review: dict[str, Any] | None
    # rules the latest finished agent run (pipeline/agent.py) says this invoice breaks
    agent_flags: list[InvoiceAgentFlagResponse]
    agent_run_at: datetime | None  # when that run started; null if no run has produced rules
    agent_run_status: str | None  # finished, incomplete, failed, interrupted


def get_db() -> Iterator[Session]:
    with Session(engine) as session:
        yield session


@app.get("/")
async def root():
    return {"message": "Hello World"}


def load_invoices(db: Session, *conditions: Any) -> list[dict[str, Any]]:
    """Invoices joined with vendor, analysis (null if not analysed yet), matching PO
    record (by PO number + shipment), source documents and decision history."""
    invoices = db.scalars(
        select(Invoice)
        .where(*conditions)
        .options(
            selectinload(Invoice.vendor),
            selectinload(Invoice.analyses),
            selectinload(Invoice.documents),
            selectinload(Invoice.actions),
        )
        .order_by(Invoice.invoice_number)
    ).all()
    purchase_orders = {
        (po.po_number, po.shipment_id): po for po in db.scalars(select(PurchaseOrder))
    }
    # latest run with results; one still running has no rules yet and would hide the previous run
    run = _load_run(db, AgentRun.status != "running", AgentRun.rules.any())
    flags: dict[Any, list[dict[str, Any]]] = {}
    for rule in run.rules if run else []:
        for flag in rule.violations:
            flags.setdefault(flag.invoice_id or flag.invoice_number, []).append({
                "name": rule.name,
                "rule": rule.rule,
                "severity": rule.severity,
                "constraint": rule.constraint,
                "why_it_matters": rule.why_it_matters,
                "row": flag.row,
            })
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
            "actions": invoice.actions,
            "allowed_actions": allowed_actions(invoice),
            "llm_review": invoice.analyses[-1].llm_review if invoice.analyses else None,
            "agent_flags": flags.get(invoice.invoice_id) or flags.get(invoice.invoice_number, []),
            "agent_run_at": run.started_at if run else None,
            "agent_run_status": run.status if run else None,
        }
        for invoice in invoices
    ]


@app.get("/invoices", response_model=list[InvoiceWithAnalysisResponse])
def list_invoices(db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    return load_invoices(db)


class ActionRequest(BaseModel):
    action: str
    actor: str
    role: str
    comment: str | None = None


@app.post("/invoices/{invoice_id}/actions", response_model=InvoiceWithAnalysisResponse)
def act_on_invoice(
    invoice_id: UUID, request: ActionRequest, db: Annotated[Session, Depends(get_db)]
) -> dict[str, Any]:
    """Approve, reject, dispute or hold an invoice. Logs the decision and returns the
    updated invoice; 400 if the action isn't allowed (wrong status, role or no comment)."""
    invoice = db.get(Invoice, invoice_id)
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    try:
        apply_action(db, invoice, request.action, request.actor, request.role, request.comment)
    except WorkflowError as err:
        raise HTTPException(status_code=400, detail=str(err))
    db.commit()
    return load_invoices(db, Invoice.invoice_id == invoice_id)[0]


@app.get("/documents/{document_id}/file")
def get_document_file(document_id: UUID, db: Annotated[Session, Depends(get_db)]) -> FileResponse:
    """Serve a source document (e.g. the invoice PDF) so the browser can open it."""
    document = db.get(SourceDocument, document_id)
    if document is None:
        raise HTTPException(status_code=404, detail="Document not found")
    path = Path(document.file_path)
    if not path.is_file() and "data" in path.parts:
        # ingested on another machine: re-root the part after ".../data/" onto DATA_DIR
        last = len(path.parts) - 1 - path.parts[::-1].index("data")
        path = DATA_DIR.joinpath(*path.parts[last + 1 :])
    if not path.is_file():
        raise HTTPException(status_code=404, detail="File missing on disk")
    return FileResponse(
        path,
        filename=document.original_filename,
        content_disposition_type="inline",
    )


# ---- AI review (pipeline/llm_review.py) ----


class LlmReviewResponse(BaseModel):
    invoice_id: UUID
    invoice_number: str
    vendor_name: str
    workflow_status: str
    critical_level: int | None
    reviewed_at: datetime | None
    # {"model", "written_by", "summary", "findings": [...]}, null until the review has run
    review: dict[str, Any] | None


def load_llm_reviews(db: Session) -> list[dict[str, Any]]:
    invoices = db.scalars(
        select(Invoice)
        .options(selectinload(Invoice.vendor), selectinload(Invoice.analyses))
        .order_by(Invoice.invoice_number)
    ).all()
    rows = []
    for invoice in invoices:
        analysis = invoice.analyses[-1] if invoice.analyses else None
        rows.append({
            "invoice_id": invoice.invoice_id,
            "invoice_number": invoice.invoice_number,
            "vendor_name": invoice.vendor.legal_name,
            "workflow_status": invoice.workflow_status,
            "critical_level": analysis.critical_level if analysis else None,
            "reviewed_at": analysis.llm_reviewed_at if analysis else None,
            "review": analysis.llm_review if analysis else None,
        })
    return rows


@app.get("/llm-reviews", response_model=list[LlmReviewResponse])
def list_llm_reviews(db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    """The AI review of every invoice (review is null if it hasn't run since the last analysis)."""
    return load_llm_reviews(db)


@app.post("/llm-reviews/run", response_model=list[LlmReviewResponse])
def run_llm_reviews(db: Annotated[Session, Depends(get_db)]) -> list[dict[str, Any]]:
    """Run the AI review over every analysed invoice now (one LLM call per invoice with
    findings, so this takes a while) and return the results."""
    llm_review.run_all(db)
    db.commit()
    return load_llm_reviews(db)


# ---- Rule agent (pipeline/agent.py) ----

_agent_busy = threading.Lock()


class AgentFlagResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    invoice_id: UUID | None
    invoice_number: str
    row: dict[str, Any]  # the query's result row for this invoice = the evidence


class AgentRuleResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    agent_rule_id: UUID
    name: str
    rule: str
    severity: int
    constraint: str
    why_it_matters: str | None
    query: str
    columns: list[str]
    violations: list[AgentFlagResponse]


class AgentRunResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    run_id: UUID
    model: str
    status: str
    summary: str | None
    steps: int
    started_at: datetime
    finished_at: datetime | None
    rules: list[AgentRuleResponse]


class AgentRunDetailResponse(AgentRunResponse):
    transcript: list[dict[str, Any]]


class AgentOverviewResponse(BaseModel):
    running: bool
    latest_run: AgentRunResponse | None
    # rule-check findings per invoice number, to compare with what the agent found
    rule_checks: dict[str, list[dict[str, Any]]]


def _load_run(db: Session, *conditions: Any) -> AgentRun | None:
    return db.scalar(
        select(AgentRun)
        .where(*conditions)
        .options(selectinload(AgentRun.rules).selectinload(AgentRule.violations))
        .order_by(AgentRun.started_at.desc())
        .limit(1)
    )


@app.get("/agent", response_model=AgentOverviewResponse)
def agent_overview(db: Annotated[Session, Depends(get_db)]) -> dict[str, Any]:
    """The latest agent run: each rule as SQL with the invoices that violate it."""
    invoices = db.scalars(select(Invoice).options(selectinload(Invoice.analyses))).all()
    return {
        "running": _agent_busy.locked(),
        "latest_run": _load_run(db),
        "rule_checks": {
            inv.invoice_number: [{k: f.get(k) for k in ("check", "level", "message")}
                                 for f in inv.analyses[-1].evidence] if inv.analyses else []
            for inv in invoices
        },
    }


@app.get("/agent/runs/{run_id}", response_model=AgentRunDetailResponse)
def agent_run_detail(run_id: UUID, db: Annotated[Session, Depends(get_db)]) -> AgentRun:
    """One run with its full transcript: every query the agent ran and what it got back."""
    run = _load_run(db, AgentRun.run_id == run_id)
    if run is None:
        raise HTTPException(status_code=404, detail="Run not found")
    return run


def _run_agent_in_background() -> None:
    try:
        agent.run_agent()
    finally:
        _agent_busy.release()


@app.post("/agent/run", status_code=202)
def start_agent(background: BackgroundTasks) -> dict[str, str]:
    """Start the agent in the background (several minutes). Poll GET /agent to follow it.
    409 if a run is already going."""
    if not agent.GROQ_KEY:
        raise HTTPException(status_code=400, detail="No GROQ_API_KEY configured")
    if not _agent_busy.acquire(blocking=False):
        raise HTTPException(status_code=409, detail="The agent is already running")
    background.add_task(_run_agent_in_background)
    return {"status": "started"}
