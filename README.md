# Invoice Dispute Resolver

A prototype that helps an accounts payable (AP) team review freight invoices against purchase-order and shipment records. It reads the invoice PDFs, checks them against the PO data and the contract rules, shows the evidence behind every problem, has an LLM explain each problem in plain English, and lets reviewers and approvers approve, reject, dispute or hold each invoice. Every decision is logged.

The data is the synthetic pack in [`data/`](data/): 10 vendors, 11 invoice PDFs (one invoice arrived twice), one PO/shipment spreadsheet and a short contract-rules PDF.

## How it works

```mermaid
flowchart LR
    subgraph data/
        PDF[Invoice PDFs]
        XLSX[Vendor_PO_Shipment_Data.xlsx]
        RULES[Shared_Contract_Rules.pdf]
    end

    PDF --> INGEST[1. Ingest<br/>backend/ingest]
    XLSX --> INGEST
    INGEST --> DB[(SQLite<br/>invoices.sqlite3)]
    DB --> ANALYZE[2. Rule checks<br/>pipeline/analyze.py]
    ANALYZE --> DB
    DB --> LLM[3. AI review<br/>pipeline/llm_review.py]
    RULES --> LLM
    LLM <--> GROQ[Groq API]
    LLM --> DB
    DB <--> API[FastAPI<br/>backend/main.py]
    API <--> UI[React UI<br/>frontend/]
```

1. **Ingest** reads each invoice PDF and each spreadsheet row and saves vendors, invoices, purchase orders and source documents.
2. **Rule checks** compare every invoice with its PO record and run the arithmetic. Each invoice gets one `analysis` row listing its findings and a severity level, and its status is set to *needs review* or *ready for approval*.
3. **AI review** sends each invoice, its PO record, its findings and the contract rules to an LLM. The LLM writes a title and a "why it matters" explanation for every finding. The code decides what is wrong; the LLM only explains it.
4. **The UI** shows the dashboard, the invoice details and the AI review, and lets users act on invoices through the API.

## Getting started

Requirements: Python 3.13 (what it was built and tested on) and Node 18+.

```bash
# backend
python -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt

python backend/ingest/main.py              # load PDFs + spreadsheet into backend/invoices.sqlite3
python -m backend.pipeline.analyze         # run the rule checks
python -m backend.pipeline.llm_review      # AI explanations (optional, needs a Groq key)

uvicorn backend.main:app --reload  
# or# API on http://localhost:8000
fastapi dev

# frontend (second terminal)
cd frontend
npm install
npm run dev                                # UI on http://localhost:5173
```

The dev server forwards `/api/*` to the backend on port 8000 (see [`frontend/vite.config.js`](frontend/vite.config.js)).

**Groq key.** The AI review reads `GROQ_API_KEY` from the environment, falling back to `backend/pipeline/groq_key.py` (git-ignored, one line: `GROQ_API_KEY = "..."`). `GROQ_MODEL` picks the model (default `openai/gpt-oss-120b`). Without a key, the review still runs and uses template text.

**Run order matters.** `analyze` recreates the analysis rows, which removes the AI review. Run `llm_review` again after every `analyze` run, or click **Run AI review** in the UI.

## Deploy with Docker

```bash
cp .env.example .env        # optional: add GROQ_API_KEY for real AI reviews
docker compose up -d --build
```

The UI runs on http://localhost:7999 and the API on http://localhost:7998 (docs at `/docs`). Change them with `FRONTEND_PORT` and `BACKEND_PORT` in `.env`. On first start the backend seeds the database from `data/` (ingest, rule checks, AI review). The database is kept in the `db` volume, so decisions survive restarts and rebuilds. Run `docker compose down -v` to delete it and reseed from scratch.

`DATA_DIR` and `DATABASE_PATH` point the backend at the data pack and the SQLite file. Docker sets both; locally they default to `data/` and `backend/invoices.sqlite3`.

### Behind another nginx, under a subpath

To serve the app at `https://<host>/invoice/` from an nginx that already runs another site, set `BASE_PATH=/invoice/` in `.env`, run `docker compose up -d --build`, and add this to that nginx's `server` block:

```nginx
location = /invoice { return 301 /invoice/; }

location ^~ /invoice/ {
    proxy_pass http://host.docker.internal:7999/;   # trailing slash strips /invoice
    proxy_set_header Host $host;
    proxy_set_header X-Forwarded-For $proxy_add_x_forwarded_for;
    proxy_set_header X-Forwarded-Proto $scheme;
    proxy_read_timeout 600s;                       # "Run AI review" waits for every LLM call
}
```

`BASE_PATH` is baked into the frontend at build time, so rebuild after changing it.

## Project layout

```
backend/
  main.py              FastAPI app: all API endpoints
  models.py            SQLAlchemy models (the database schema)
  database.py          SQLite engine; create_schema() adds new tables/columns to an existing db
  workflow.py          approval workflow: allowed actions, roles and status transitions
  ingest/
    main.py            loads invoice PDFs and the PO spreadsheet into the database
    pdf_parser.py      extracts the invoice fields from a PDF
  pipeline/
    analyze.py         rule checks -> analysis table + workflow status
    llm_review.py      AI explanations -> analysis.llm_review
  invoices.sqlite3     the database
frontend/
  src/App.jsx          the whole UI (dashboard, invoice details, decisions, AI review)
  src/App.css          styles, light and dark mode
  src/main.jsx         entry point and error boundary
data/                  the challenge data pack
ER_DIAGRAM.md          entity-relationship diagram
```

## Data model

| Table               | What it holds                                                                                                                                                             |
| ------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `vendor`          | One row per vendor                                                                                                                                                        |
| `invoice`         | One row per invoice: the fields read from the PDF plus `workflow_status`                                                                                                |
| `purchase_order`  | One row per spreadsheet row: PO rate and quantity, received and damaged quantities, due and delivery times, record note. Matched to an invoice by PO number + shipment ID |
| `source_document` | Every file received, linked to its invoice. A duplicate PDF gives one invoice two documents                                                                               |
| `analysis`        | One row per invoice: `critical_level`, `summary`, `evidence` (the rule-check findings) and `llm_review` / `llm_reviewed_at` (the AI review)                     |
| `action_log`      | Every decision a person made: action, status before and after, who, role, comment, time. Rows are only added, never changed                                               |
| `contract`        | Reserved for contract documents                                                                                                                                           |

See [`ER_DIAGRAM.md`](ER_DIAGRAM.md) for the diagram. It predates `action_log` and the `llm_review` columns.

## Rule checks

[`backend/pipeline/analyze.py`](backend/pipeline/analyze.py) runs these checks on every invoice. Each finding records the expected and actual value where there is one.

| Check                                                               | Level         | Finds                                                                                      |
| ------------------------------------------------------------------- | ------------- | ------------------------------------------------------------------------------------------ |
| `duplicate_file`                                                  | 3 Duplicate   | The same invoice arrived as more than one file                                             |
| `duplicate_shipment`                                              | 3 Duplicate   | Another invoice bills the same PO and shipment                                             |
| `no_po`                                                           | 1 Needs check | No PO record for the invoice's PO number and shipment                                      |
| `no_receipt`                                                      | 1 Needs check | Nobody on the receiving side recorded a quantity, so the billed quantity can't be verified |
| `quantity_vs_po`                                                  | 2 Mismatch    | Billed quantity differs from the PO quantity                                               |
| `quantity_vs_received`                                            | 2 Mismatch    | Billed for more units than were accepted                                                   |
| `unit_price`                                                      | 2 Mismatch    | Unit rate differs from the approved PO rate                                                |
| `accessorial_unapproved`                                          | 2 Mismatch    | Extra charge with no approval document attached                                            |
| `line_haul_math`, `subtotal_math`, `gst_math`, `total_math` | 2 Mismatch    | The invoice's own arithmetic is wrong, including GST at 18%                                |

An invoice's level is its worst finding: **0 Clean**, **1 Needs check**, **2 Mismatch**, **3 Duplicate**.

## AI review

[`backend/pipeline/llm_review.py`](backend/pipeline/llm_review.py) makes one Groq call per invoice that has findings. The system prompt contains the contract rules; the message contains the invoice, its PO record and its findings. The LLM returns a one-line summary for the invoice and, for each finding, a title and a "why it matters" explanation.

Safeguards:

- The LLM can't add findings. Replies for checks the code didn't flag are dropped.
- The contract rule and the supporting values for each finding (invoice fields, PO fields, rule text) are copied from the database, not written by the LLM.
- If the call fails, or there is no key, template text is used and the finding is marked `template` instead of `llm`.

## Approval workflow

Defined in [`backend/workflow.py`](backend/workflow.py).

| Action  | Allowed from                                        | Who                  | New status                 |
| ------- | --------------------------------------------------- | -------------------- | -------------------------- |
| Approve | needs review, ready for approval, on hold, disputed | approver             | **approved** (final) |
| Reject  | needs review, ready for approval, on hold, disputed | approver             | **rejected** (final) |
| Dispute | needs review, ready for approval, on hold           | reviewer or approver | disputed                   |
| Hold    | needs review, ready for approval, disputed          | reviewer or approver | on hold                    |

- A comment is required for every action except approving a clean invoice. Approving an invoice that has findings means writing down why.
- `received`, `needs_review` and `ready_for_approval` are set by the analysis. Re-running the analysis never overwrites a status a person set.

## API

| Method   | Path                       | Returns                                                                                                                          |
| -------- | -------------------------- | -------------------------------------------------------------------------------------------------------------------------------- |
| `GET`  | `/invoices`              | Every invoice with its vendor, analysis, PO record, documents, decision history and allowed actions                              |
| `POST` | `/invoices/{id}/actions` | Applies `{action, actor, role, comment}` and returns the updated invoice. 400 with a plain message if the action isn't allowed |
| `GET`  | `/documents/{id}/file`   | The source PDF, shown inline in the browser                                                                                      |
| `GET`  | `/llm-reviews`           | The AI review for every invoice (`review` is `null` if it hasn't run since the last analysis)                                |
| `POST` | `/llm-reviews/run`       | Runs the AI review now (about a minute) and returns the results                                                                  |

Interactive docs: http://localhost:8000/docs.

## The UI

**Invoices tab**

- **Summary cards:** awaiting decision, flagged and not decided, ready for approval, disputed or on hold, approved and rejected, each with a count and the ₹ total. Next to them, the vendors with the most issues.
- **Filters:** by status and by finding level. The two combine.
- **Invoice table,** worst problems first. Clicking a row opens:
  - the charge breakdown and vendor note
  - the matching PO record (ordered, received and damaged quantities, due and delivery times)
  - the findings, with expected vs. actual values
  - links to the source PDFs
  - a **Decision** box with the allowed actions, and the invoice's history
- **Acting as:** at the top you enter your name and pick Reviewer or Approver. Approve and Reject are greyed out for reviewers.

**AI review tab:** cards for invoices reviewed, how many were written by the AI, findings explained and the last run time; a **Run AI review** button; and one card per invoice with the AI summary and each finding's title, contract rule, "why it matters" and supporting records.

## Challenge capabilities

| Capability                       | Status                                                                                                                              |
| -------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------- |
| Operations dashboard             | Done: summary cards, vendors with the most issues, status and finding filters                                                       |
| Invoice management               | Done: invoice details, PO record, findings, source PDFs, status, history                                                            |
| Invoice analysis                 | Mostly done: 12 checks with evidence, plus AI explanations of why each matters. Four contract rules are not checked yet (see below) |
| Approval and dispute management  | Done: approve, reject, dispute and hold with roles, comments and enforced status transitions. No real login                         |
| Audit and operational visibility | Partial: every decision is logged and shown per invoice. Ingest and analysis runs are not logged                                    |

## Assumptions and known limitations

- **Four contract rules are not checked yet:** fuel surcharge capped at 8% of line haul, SLA credit for late delivery, delay exceptions needing written customer approval, and a recorded disposition for damaged goods. Until they are, DF-220, EC-944 and HL-810 show as Clean.
- **No real login.** The name and role are chosen in the browser, so the role rules prevent mistakes, not misuse.
- **Receipt means `Received_Qty`.** Delivery counts as confirmed only when the spreadsheet has a received quantity. The carrier's delivery time on its own is the vendor's claim.
- **Extra charges need an attached document.** The PO data has no list of approved charges, so an extra charge is cleared only by a source document of type `accessorial_approval` or `po_amendment`. Nothing creates those yet, so every extra charge is flagged.
- **Re-running the analysis replaces the previous findings** and removes the AI review. Earlier results are not kept.
- **Ingest uses absolute paths** to `data/` in [`backend/ingest/main.py`](backend/ingest/main.py). Change them when running on another machine.
- **The AI sometimes calculates amounts** that aren't in the findings (for example units × rate). The prompt tells it not to, so check its figures against the supporting values.
- **The invoice data is sent to Groq** when the AI review runs.
