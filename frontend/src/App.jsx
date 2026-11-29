import { Fragment, useEffect, useState } from 'react'

// critical_level values written by backend/pipeline/analyze.py
const LEVELS = {
  0: { label: 'Clean', className: 'level-0' },
  1: { label: 'Needs check', className: 'level-1' },
  2: { label: 'Mismatch', className: 'level-2' },
  3: { label: 'Duplicate', className: 'level-3' },
}

function levelOf(invoice) {
  return invoice.analysis ? invoice.analysis.critical_level : null
}

function formatMoney(value, currency) {
  const amount = Number(value)
  return new Intl.NumberFormat('en-IN', {
    style: 'currency',
    currency: currency || 'INR',
    maximumFractionDigits: 2,
  }).format(amount)
}

function formatDateTime(value) {
  if (!value) return 'Not recorded'
  return new Date(value).toLocaleString('en-IN', { dateStyle: 'medium', timeStyle: 'short' })
}

function formatStatus(status) {
  return status.replaceAll('_', ' ')
}

function PurchaseOrder({ invoice }) {
  const po = invoice.purchase_order
  if (!po) return <p className="muted">No PO record for this PO / shipment.</p>
  return (
    <>
      <dl>
        <dt>Case</dt>
        <dd>{po.case_id}</dd>
        <dt>PO rate</dt>
        <dd>{formatMoney(po.po_unit_rate, invoice.currency)}</dd>
        <dt>Ordered qty</dt>
        <dd>{po.po_quantity}</dd>
        <dt>Received qty</dt>
        <dd>{po.received_quantity ?? 'Not recorded'}</dd>
        <dt>Damaged qty</dt>
        <dd>{po.damaged_quantity ?? 'Not recorded'}</dd>
        <dt>Due</dt>
        <dd>{formatDateTime(po.po_due_at)}</dd>
        <dt>Carrier delivered</dt>
        <dd>{formatDateTime(po.carrier_delivered_at)}</dd>
        <dt>Receiver delivered</dt>
        <dd>{formatDateTime(po.receiver_delivered_at)}</dd>
      </dl>
      {po.record_note && <p className="note">Record note: {po.record_note}</p>}
    </>
  )
}

function Documents({ invoice }) {
  if (invoice.documents.length === 0) return <p className="muted">No documents.</p>
  return (
    <ul className="documents">
      {invoice.documents.map((doc) => (
        <li key={doc.document_id}>
          <a href={`/api/documents/${doc.document_id}/file`} target="_blank" rel="noreferrer">
            {doc.original_filename}
          </a>{' '}
          <span className="muted">({doc.document_type})</span>
          {doc.intake_note && <div className="muted">{doc.intake_note}</div>}
        </li>
      ))}
    </ul>
  )
}

function LevelBadge({ level }) {
  if (level === null) return <span className="badge pending">Not analysed</span>
  const { label, className } = LEVELS[level] ?? { label: `Level ${level}`, className: '' }
  return <span className={`badge ${className}`}>{label}</span>
}

function Evidence({ invoice }) {
  const { analysis } = invoice
  if (!analysis) return <p className="muted">This invoice has not been analysed yet.</p>
  if (analysis.evidence.length === 0) return <p className="muted">No issues found.</p>
  return (
    <ul className="evidence">
      {analysis.evidence.map((item, i) => (
        <li key={i}>
          <LevelBadge level={item.level} />
          <code>{item.check}</code>
          <span>{item.message}</span>
          {(item.expected !== null || item.actual !== null) && (
            <span className="diff">
              expected <b>{item.expected ?? '—'}</b>, got <b>{item.actual ?? '—'}</b>
            </span>
          )}
        </li>
      ))}
    </ul>
  )
}

export default function App() {
  const [invoices, setInvoices] = useState([])
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  const [filter, setFilter] = useState('all')
  const [expanded, setExpanded] = useState(null)

  useEffect(() => {
    fetch('/api/invoices')
      .then((res) => {
        if (!res.ok) throw new Error(`Server returned ${res.status}`)
        return res.json()
      })
      .then(setInvoices)
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false))
  }, [])

  const counts = { all: invoices.length }
  for (const inv of invoices) {
    const key = String(levelOf(inv) ?? 'pending')
    counts[key] = (counts[key] ?? 0) + 1
  }

  const visible = invoices
    .filter((inv) => filter === 'all' || String(levelOf(inv) ?? 'pending') === filter)
    .sort((a, b) => (levelOf(b) ?? -1) - (levelOf(a) ?? -1))

  const filters = [
    ['all', 'All'],
    ['3', 'Duplicate'],
    ['2', 'Mismatch'],
    ['1', 'Needs check'],
    ['0', 'Clean'],
  ]

  return (
    <main>
      <header>
        <h1>Invoice Review</h1>
        <p className="muted">Each invoice with the findings from the analysis pipeline.</p>
      </header>

      {loading && <p>Loading invoices…</p>}
      {error && (
        <p className="error">
          Could not load invoices: {error}. Is the backend running on port 8000?
        </p>
      )}

      {!loading && !error && (
        <>
          <div className="filters">
            {filters.map(([key, label]) => (
              <button
                key={key}
                className={filter === key ? 'active' : ''}
                onClick={() => setFilter(key)}
              >
                {label} <span className="count">{counts[key] ?? 0}</span>
              </button>
            ))}
          </div>

          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Invoice</th>
                  <th>Vendor</th>
                  <th>Date</th>
                  <th>PO / Shipment</th>
                  <th className="num">Qty</th>
                  <th className="num">Total</th>
                  <th>Status</th>
                  <th>Finding</th>
                </tr>
              </thead>
              <tbody>
                {visible.map((inv) => {
                  const open = expanded === inv.invoice_id
                  return (
                    <Fragment key={inv.invoice_id}>
                      <tr
                        className={`row ${open ? 'open' : ''}`}
                        onClick={() => setExpanded(open ? null : inv.invoice_id)}
                      >
                        <td className="strong">{inv.invoice_number}</td>
                        <td>{inv.vendor_name}</td>
                        <td>{inv.invoice_date ?? '—'}</td>
                        <td>
                          {inv.po_number ?? '—'} / {inv.shipment_id ?? '—'}
                        </td>
                        <td className="num">{inv.quantity}</td>
                        <td className="num">{formatMoney(inv.invoice_total, inv.currency)}</td>
                        <td>{formatStatus(inv.workflow_status)}</td>
                        <td>
                          <LevelBadge level={levelOf(inv)} />
                        </td>
                      </tr>
                      {open && (
                        <tr className="details">
                          <td colSpan={8}>
                            <div className="detail-grid">
                              <div>
                                <h3>Charges</h3>
                                <dl>
                                  <dt>Unit rate</dt>
                                  <dd>{formatMoney(inv.unit_rate, inv.currency)}</dd>
                                  <dt>Line haul</dt>
                                  <dd>{formatMoney(inv.line_haul, inv.currency)}</dd>
                                  <dt>Fuel surcharge</dt>
                                  <dd>{formatMoney(inv.fuel_surcharge, inv.currency)}</dd>
                                  <dt>Other</dt>
                                  <dd>{formatMoney(inv.other_charge, inv.currency)}</dd>
                                  <dt>Subtotal</dt>
                                  <dd>{formatMoney(inv.subtotal, inv.currency)}</dd>
                                  <dt>GST</dt>
                                  <dd>{formatMoney(inv.gst, inv.currency)}</dd>
                                  <dt>Total</dt>
                                  <dd className="strong">
                                    {formatMoney(inv.invoice_total, inv.currency)}
                                  </dd>
                                </dl>
                                {inv.vendor_note && (
                                  <p className="note">Vendor note: {inv.vendor_note}</p>
                                )}
                              </div>
                              <div>
                                <h3>PO record</h3>
                                <PurchaseOrder invoice={inv} />
                              </div>
                              <div>
                                <h3>Findings</h3>
                                <Evidence invoice={inv} />
                                <h3 className="spaced">Documents</h3>
                                <Documents invoice={inv} />
                              </div>
                            </div>
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
                {visible.length === 0 && (
                  <tr>
                    <td colSpan={8} className="muted">
                      No invoices match this filter.
                    </td>
                  </tr>
                )}
              </tbody>
            </table>
          </div>
        </>
      )}
    </main>
  )
}
