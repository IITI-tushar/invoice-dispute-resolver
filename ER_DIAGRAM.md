# Invoice Platform ER Diagram

```mermaid
erDiagram
    VENDOR {
        CHAR_32 vendor_id PK
        VARCHAR vendor_code UK
        VARCHAR legal_name
    }

    INVOICE {
        CHAR_32 invoice_id PK
        CHAR_32 vendor_id FK
        VARCHAR invoice_number
        DATE invoice_date
        VARCHAR po_number
        VARCHAR shipment_id
        VARCHAR_3 currency
        INTEGER quantity
        NUMERIC_18_2 unit_rate
        NUMERIC_18_2 line_haul
        NUMERIC_18_2 fuel_surcharge
        NUMERIC_18_2 other_charge
        NUMERIC_18_2 subtotal
        NUMERIC_18_2 gst
        NUMERIC_18_2 invoice_total
        VARCHAR workflow_status
        TEXT vendor_note
    }

    PURCHASE_ORDER {
        CHAR_32 purchase_order_id PK
        CHAR_32 vendor_id FK
        VARCHAR case_id UK
        VARCHAR invoice_number
        VARCHAR po_number
        VARCHAR shipment_id
        NUMERIC_18_2 po_unit_rate
        NUMERIC_18_2 invoice_unit_rate
        INTEGER po_quantity
        INTEGER invoice_quantity
        INTEGER received_quantity
        INTEGER damaged_quantity
        DATETIME po_due_at
        DATETIME carrier_delivered_at
        DATETIME receiver_delivered_at
        NUMERIC_18_2 line_haul
        NUMERIC_18_2 fuel_surcharge
        NUMERIC_18_2 other_charge
        NUMERIC_18_2 gst_on_invoice
        TEXT record_note
    }

    SOURCE_DOCUMENT {
        CHAR_32 document_id PK
        CHAR_32 invoice_id FK
        VARCHAR document_type
        VARCHAR original_filename
        VARCHAR file_path
        DATETIME ingested_at
        TEXT intake_note
    }

    CONTRACT {
        CHAR_32 contract_id PK
        CHAR_32 document_id FK
    }

    ANALYSIS {
        CHAR_32 analysis_id PK
        CHAR_32 invoice_id FK
        TEXT summary
        INTEGER critical_level
        JSON evidence
    }

    VENDOR ||--o{ INVOICE : "is billed in"
    VENDOR ||--o{ PURCHASE_ORDER : "ships against"
    INVOICE o|--o{ SOURCE_DOCUMENT : "has"
    SOURCE_DOCUMENT ||--o{ CONTRACT : "supports"
    INVOICE ||--o{ ANALYSIS : "has"
```

## Key details

- `vendor_code` is unique.
- `invoice` has a composite unique constraint on `(vendor_id, invoice_number)`.
- `invoice.vendor_id` references `vendor.vendor_id`.
- `purchase_order.vendor_id` references `vendor.vendor_id`; `case_id` is unique and `(po_number, shipment_id)` is unique.
- `purchase_order` stores the PO/shipment workbook rows only (amounts in INR). Its `invoice_number` is a plain value, not a foreign key to `invoice`.
- `source_document.invoice_id` and `analysis.invoice_id` reference `invoice.invoice_id`.
- `contract.document_id` references `source_document.document_id`.
- `invoice.vendor_note` and `source_document.intake_note` are nullable; the intake note is per file (e.g. a second-channel copy), so it lives on the document rather than the invoice.
- The `invoice_total` field is also exposed as `billed_total` through a SQLAlchemy synonym.
