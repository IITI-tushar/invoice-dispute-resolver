"""Invoice approval workflow: which actions are allowed, by whom, and what they do.

Statuses set by the analysis pipeline: received, needs_review, ready_for_approval.
Statuses set by people through actions: approved, rejected, disputed, on_hold.
approved and rejected are final.
"""

from dataclasses import dataclass

from sqlalchemy.orm import Session

from .models import ActionLog, Invoice

OPEN = {"received", "needs_review", "ready_for_approval"}

ROLES = {"reviewer", "approver"}


@dataclass(frozen=True)
class Transition:
    to_status: str
    from_statuses: frozenset[str]
    roles: frozenset[str]


TRANSITIONS = {
    # only an approver may make a final decision
    "approve": Transition("approved", frozenset(OPEN | {"on_hold", "disputed"}), frozenset({"approver"})),
    "reject": Transition("rejected", frozenset(OPEN | {"on_hold", "disputed"}), frozenset({"approver"})),
    # anyone reviewing may raise a dispute or park the invoice
    "dispute": Transition("disputed", frozenset(OPEN | {"on_hold"}), frozenset(ROLES)),
    "hold": Transition("on_hold", frozenset(OPEN | {"disputed"}), frozenset(ROLES)),
}


class WorkflowError(ValueError):
    pass


def allowed_actions(invoice: Invoice) -> list[str]:
    """Actions valid from the invoice's current status (ignoring role)."""
    return [name for name, t in TRANSITIONS.items() if invoice.workflow_status in t.from_statuses]


def comment_required(invoice: Invoice, action: str) -> bool:
    """A comment is required for everything except approving an invoice with no findings."""
    return not (action == "approve" and invoice.workflow_status == "ready_for_approval")


def apply_action(
    session: Session, invoice: Invoice, action: str, actor: str, role: str, comment: str | None
) -> ActionLog:
    transition = TRANSITIONS.get(action)
    if transition is None:
        raise WorkflowError(f"Unknown action '{action}'")
    if role not in ROLES:
        raise WorkflowError(f"Unknown role '{role}'")
    if role not in transition.roles:
        raise WorkflowError(f"A {role} cannot {action} an invoice")
    if invoice.workflow_status not in transition.from_statuses:
        raise WorkflowError(f"Cannot {action} an invoice that is {invoice.workflow_status}")
    actor = actor.strip()
    if not actor:
        raise WorkflowError("Actor name is required")
    comment = (comment or "").strip() or None
    if comment is None and comment_required(invoice, action):
        raise WorkflowError(f"A comment is required to {action} this invoice")

    entry = ActionLog(
        invoice_id=invoice.invoice_id,
        action=action,
        from_status=invoice.workflow_status,
        to_status=transition.to_status,
        actor=actor,
        role=role,
        comment=comment,
    )
    invoice.workflow_status = transition.to_status
    session.add(entry)
    return entry
