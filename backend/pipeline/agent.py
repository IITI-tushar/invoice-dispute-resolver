"""Rule agent: an LLM turns each contract rule into SQL and finds every invoice that breaks it.

    python -m backend.pipeline.agent

Separate from analyze.py (fixed rule checks written by hand) and llm_review.py (explains
those checks). Here the LLM reads the contract, explores the data, and for each rule writes
ONE query that returns every violating invoice across the whole database. Its tools:

    run_sql(query)        explore: read-only SELECT on invoice, purchase_order, vendor, source_document
    record_rule(...)      save a rule as a query; the code runs it and every row is a violation
    finish(summary)       end the run

The violations are exactly the rows the query returns, with the row as evidence - the LLM
can't invent a violation, only write a wrong query, and the query is shown for review.

Safety:
  * the agent gets its own connection, opened read-only (mode=ro), so writes fail in SQLite
  * an SQLite authorizer allows only SELECT and only on the four tables above - it can't
    see the analysis, action log or its own tables, so it reasons from the source data
  * one statement per call, a row cap and a time limit per query

Results are stored in agent_run / agent_rule / agent_flag. Flags are advice and never change
an invoice's status. Data goes to Groq like llm_review.py.
"""

import json
import re
import sqlite3
import time
from datetime import datetime, timezone

import requests
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.database import DATABASE_PATH, create_schema, engine
from backend.models import AgentFlag, AgentRule, AgentRun, Base, Invoice

from .llm_review import GROQ_KEY, GROQ_MODEL, GROQ_URL, RULE_HEADINGS, read_rules

ALLOWED_TABLES = {"invoice", "purchase_order", "vendor", "source_document"}
MAX_STEPS = 30  # model calls per run
MAX_ROWS = 200
MAX_QUERY_CHARS = 4000
QUERY_SECONDS = 2.0
TRANSCRIPT_ROWS = 20  # rows kept per query in the stored transcript

TABLE_NOTES = {
    "vendor": "one row per vendor",
    "invoice": "what the vendor billed, read from the invoice PDF",
    "purchase_order": "our records for the shipment: what was ordered, received and delivered "
                      "(join to invoice on po_number AND shipment_id)",
    "source_document": "every file received; an invoice with two documents arrived twice",
}
COLUMN_NOTES = {
    "invoice.workflow_status": "review status, ignore for rule checks",
    "invoice.vendor_note": "free text printed on the invoice",
    "purchase_order.po_unit_rate": "approved rate",
    "purchase_order.po_quantity": "ordered quantity",
    "purchase_order.invoice_unit_rate": "ledger copy of the invoiced rate",
    "purchase_order.invoice_quantity": "ledger copy of the invoiced quantity",
    "purchase_order.received_quantity": "accepted by our receiver; NULL = not recorded",
    "purchase_order.damaged_quantity": "units the receiver marked damaged",
    "purchase_order.po_due_at": "delivery deadline",
    "purchase_order.carrier_delivered_at": "delivery time claimed by the carrier",
    "purchase_order.receiver_delivered_at": "delivery time confirmed by our receiver; NULL = not recorded",
    "purchase_order.line_haul": "ledger copy of invoiced line haul",
    "purchase_order.fuel_surcharge": "ledger copy of invoiced fuel surcharge",
    "purchase_order.other_charge": "ledger copy of invoiced other charge",
    "purchase_order.gst_on_invoice": "ledger copy of invoiced GST",
    "purchase_order.record_note": "free text from the shipment file (approvals, damage, exceptions)",
    "source_document.intake_note": "how the file arrived, e.g. a copy from a second channel",
}

SYSTEM_PROMPT = """You are an accounts payable audit agent. You turn contract rules into SQL
queries that find EVERY freight invoice in a read-only SQLite database that breaks each rule.

CONTRACT RULES
{rules}

DATABASE (SQLite, read-only; you can only see these tables)
{schema}
Amounts are INR. Timestamps are local time stored as 'YYYY-MM-DD HH:MM:SS(.ffffff)'; use
julianday() for time differences. Ids are 32-character hex strings. Join invoice to
purchase_order on po_number AND shipment_id.

METHOD
1. Go straight to record_rule - its reply shows the rows your query returned, so it doubles as
   exploration. Use run_sql only when you really need to look at data first.
   Call record_rule for SEVERAL rules in the same turn to save turns.
2. For every contract rule, write ONE query over all invoices that returns only the invoices
   that break it, and save it with record_rule. Split a rule into several record_rule calls
   when it has separate conditions (e.g. Quantity: billed more than accepted; damaged units
   without a disposition).
3. Also record: duplicates (an invoice with more than one source_document, or two invoices for
   the same PO and shipment) and invoice arithmetic (line_haul = quantity x unit_rate,
   subtotal = line_haul + fuel_surcharge + other_charge, invoice_total = subtotal + gst).
4. Every query MUST return a column named invoice_number, one row per violating invoice, plus
   the columns that prove the violation (the values compared, and the computed limit or
   expected value, e.g. fuel_surcharge, line_haul, fuel_cap, excess).
5. record_rule runs your query and tells you which invoices it returned. Check that this makes
   sense; if the query is wrong, call record_rule again with the same name to replace it.
6. Never guess. Where a rule can't be checked because a record is missing, record a
   severity 1 rule that returns the invoices with the missing data. Free-text notes
   (record_note, vendor_note) can show whether an approval or disposition exists.
7. When every rule is recorded, call finish with a short summary.

Severity: 3 = would pay twice; 2 = a rule is broken or an amount is wrong; 1 = can't be
verified from the records. You have at most {max_steps} turns, so don't over-explore."""

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "run_sql",
            "description": f"Explore: run one read-only SELECT (or WITH ... SELECT). Returns at most {MAX_ROWS} rows.",
            "parameters": {
                "type": "object",
                "properties": {"query": {"type": "string"}},
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "record_rule",
            "description": "Save one rule as a query returning every violating invoice (one row each, "
                           "with an invoice_number column). Calling again with the same name replaces it.",
            "parameters": {
                "type": "object",
                "properties": {
                    "name": {"type": "string", "description": "short snake_case id, e.g. fuel_cap"},
                    "rule": {"type": "string", "enum": RULE_HEADINGS + ["Duplicate", "Arithmetic", "Records"]},
                    "severity": {"type": "integer", "enum": [1, 2, 3]},
                    "constraint": {"type": "string", "description": "the rule as a checkable condition"},
                    "why_it_matters": {"type": "string", "description": "what a violation means for payment"},
                    "query": {"type": "string"},
                },
                "required": ["name", "rule", "severity", "constraint", "why_it_matters", "query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "finish",
            "description": "End the run once every rule is recorded.",
            "parameters": {
                "type": "object",
                "properties": {"summary": {"type": "string"}},
                "required": ["summary"],
            },
        },
    },
]


# ---- read-only SQL ----


class QueryError(Exception):
    pass


def _authorize(action, arg1, _arg2, _db_name, _trigger):
    if action == sqlite3.SQLITE_SELECT:
        return sqlite3.SQLITE_OK
    if action == sqlite3.SQLITE_READ:  # arg1 = table name
        return sqlite3.SQLITE_OK if arg1 in ALLOWED_TABLES else sqlite3.SQLITE_DENY
    if action in (sqlite3.SQLITE_FUNCTION, getattr(sqlite3, "SQLITE_RECURSIVE", -1)):
        return sqlite3.SQLITE_OK
    return sqlite3.SQLITE_DENY


def open_readonly():
    conn = sqlite3.connect(f"file:{DATABASE_PATH}?mode=ro", uri=True, check_same_thread=False)
    conn.set_authorizer(_authorize)
    return conn


def _cell(value):
    return value.hex() if isinstance(value, bytes) else value


def run_sql(conn, query):
    """Returns (columns, rows, truncated). Raises QueryError with a message for the agent."""
    query = (query or "").strip().rstrip(";").strip()
    if not query:
        raise QueryError("Empty query")
    if len(query) > MAX_QUERY_CHARS:
        raise QueryError(f"Query longer than {MAX_QUERY_CHARS} characters")
    if not re.match(r"(?is)^(select|with)\b", query):
        raise QueryError("Only SELECT or WITH ... SELECT queries are allowed")
    deadline = time.monotonic() + QUERY_SECONDS
    conn.set_progress_handler(lambda: 1 if time.monotonic() > deadline else 0, 10_000)
    try:
        cursor = conn.execute(query)  # sqlite3 refuses more than one statement
        columns = [d[0] for d in cursor.description or []]
        rows = cursor.fetchmany(MAX_ROWS + 1)
    except sqlite3.Error as err:
        raise QueryError(str(err)) from None
    finally:
        conn.set_progress_handler(None, 0)
    return columns, [[_cell(v) for v in row] for row in rows[:MAX_ROWS]], len(rows) > MAX_ROWS


def schema_text():
    lines = []
    for table in Base.metadata.sorted_tables:
        if table.name not in ALLOWED_TABLES:
            continue
        lines.append(f"{table.name}: {TABLE_NOTES[table.name]}")
        for column in table.columns:
            note = COLUMN_NOTES.get(f"{table.name}.{column.name}")
            kind = column.type.compile(engine.dialect)
            lines.append(f"  {column.name} {kind}" + (f"  -- {note}" if note else ""))
    return "\n".join(lines)


def call_groq(messages):
    for _attempt in range(6):
        res = requests.post(
            GROQ_URL,
            headers={"Authorization": f"Bearer {GROQ_KEY}"},
            json={
                "model": GROQ_MODEL,
                "messages": messages,
                "tools": TOOLS,
                "tool_choice": "auto",  # "required" makes Groq error when the model answers in text
                "temperature": 0.1,
            },
            timeout=120,
        )
        if res.status_code == 429:  # rate limited: wait as told, then retry
            time.sleep(min(float(res.headers.get("retry-after", 5)), 60))
            continue
        body = res.json()
        if "choices" not in body:
            raise RuntimeError(body.get("error", {}).get("message", body))
        return body["choices"][0]["message"]
    raise RuntimeError("Groq rate limit: gave up after 6 tries")


def _record_rule(conn, args, rules, step, transcript):
    """Run the agent's rule query; every returned row is one violating invoice."""
    missing = [k for k in ("name", "rule", "severity", "constraint", "query") if not args.get(k)]
    if missing or args.get("severity") not in (1, 2, 3):
        return {"error": f"Missing or invalid: {missing or ['severity']}"}
    try:
        columns, rows, truncated = run_sql(conn, args["query"])
    except QueryError as err:
        transcript.append({"step": step, "type": "rule", "name": args["name"], "query": args["query"],
                           "error": str(err)})
        return {"error": str(err)}
    lowered = [c.lower() for c in columns]
    if "invoice_number" not in lowered:
        return {"error": "The query must return a column named invoice_number"}
    key = lowered.index("invoice_number")
    rows_by_invoice = {}
    for row in rows:  # one violation per invoice, even if the query repeats it
        rows_by_invoice.setdefault(str(row[key]), dict(zip(columns, row)))
    rules[args["name"]] = {**{k: args.get(k) for k in ("name", "rule", "severity", "constraint",
                                                        "why_it_matters", "query")},
                           "columns": columns, "rows": rows_by_invoice}
    transcript.append({"step": step, "type": "rule", "name": args["name"], "rule": args["rule"],
                       "query": args["query"], "violations": sorted(rows_by_invoice)})
    return {"recorded": args["name"], "violating_invoices": sorted(rows_by_invoice),
            "rows": rows[:10], "columns": columns, "truncated": truncated or len(rows) > 10}


def _handle(conn, name, args, rules, step, transcript):
    """Runs one tool call. Returns (result for the model, summary if finished else None)."""
    if args is None:
        return {"error": "Arguments were not valid JSON"}, None
    if name == "run_sql":
        query = args.get("query", "")
        try:
            columns, rows, truncated = run_sql(conn, query)
        except QueryError as err:
            transcript.append({"step": step, "type": "sql", "query": query, "error": str(err)})
            return {"error": str(err)}, None
        transcript.append({"step": step, "type": "sql", "query": query, "columns": columns,
                           "rows": rows[:TRANSCRIPT_ROWS], "row_count": len(rows)})
        return {"columns": columns, "rows": rows[:30], "truncated": truncated or len(rows) > 30}, None
    if name == "record_rule":
        return _record_rule(conn, args, rules, step, transcript), None
    if name == "finish":
        summary = args.get("summary") or "Finished."
        transcript.append({"step": step, "type": "finish", "summary": summary})
        return {"ok": True}, summary
    return {"error": f"Unknown tool {name}"}, None


def _save_rules(db, run, rules):
    invoice_ids = {number: invoice_id for number, invoice_id in
                   db.execute(select(Invoice.invoice_number, Invoice.invoice_id))}
    for r in rules.values():
        agent_rule = AgentRule(run_id=run.run_id, name=r["name"], rule=r["rule"], severity=r["severity"],
                               constraint=r["constraint"], why_it_matters=r["why_it_matters"],
                               query=r["query"], columns=r["columns"])
        db.add(agent_rule)
        db.flush()
        for number, row in r["rows"].items():
            db.add(AgentFlag(agent_rule_id=agent_rule.agent_rule_id, invoice_id=invoice_ids.get(number),
                             invoice_number=number, row=json.loads(json.dumps(row, default=str))))


def run_agent(log=print):
    """One run over the whole contract and database. Returns the AgentRun."""
    if not GROQ_KEY:
        raise RuntimeError("No GROQ_API_KEY - the agent needs the LLM")
    create_schema()
    rules_text, _ = read_rules()
    system_prompt = SYSTEM_PROMPT.format(rules=rules_text.strip(), schema=schema_text(), max_steps=MAX_STEPS)
    conn = open_readonly()
    try:
        with Session(engine) as db:
            run = AgentRun(model=GROQ_MODEL, status="running", transcript=[])
            db.add(run)
            db.commit()  # visible to the UI while it runs

            messages = [
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": "Check every invoice in the database against every contract rule."},
            ]
            transcript, rules = [], {}
            status, summary = "incomplete", None
            try:
                for step in range(1, MAX_STEPS + 1):
                    message = call_groq(messages)
                    calls = message.get("tool_calls") or []
                    reply = {"role": "assistant", "content": message.get("content") or ""}
                    if calls:
                        reply["tool_calls"] = calls
                    messages.append(reply)
                    if not calls:
                        messages.append({"role": "user",
                                         "content": "Use a tool: run_sql, record_rule or finish."})
                        continue
                    for call in calls:
                        try:
                            args = json.loads(call["function"].get("arguments") or "{}")
                        except json.JSONDecodeError:
                            args = None
                        result, text = _handle(conn, call["function"]["name"], args, rules, step, transcript)
                        summary = text or summary
                        messages.append({"role": "tool", "tool_call_id": call["id"],
                                         "content": json.dumps(result, default=str)})
                    run.steps = step
                    run.transcript = list(transcript)  # new list so SQLAlchemy saves the JSON
                    db.commit()
                    log(f"step {step:2}: " + ", ".join(c["function"]["name"] for c in calls))
                    if text:
                        status = "finished"
                        break
                else:
                    summary = summary or f"Stopped after {MAX_STEPS} steps without finishing."
            except Exception as err:  # network, quota, bad reply - keep the rules recorded so far
                status, summary = "failed", f"Agent error: {err}"

            _save_rules(db, run, rules)
            run.status, run.summary = status, summary
            run.transcript = list(transcript)
            run.finished_at = datetime.now(timezone.utc)
            db.commit()
            log(f"{status}: {len(rules)} rule(s) recorded. {summary}")
            return run
    finally:
        conn.close()


if __name__ == "__main__":
    run_agent()
