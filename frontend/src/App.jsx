import { Fragment, useEffect, useState } from 'react'

// '/api' locally; '/invoice/api' when built with VITE_BASE=/invoice/ to run under a subpath
const API = `${import.meta.env.BASE_URL}api`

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
          <a href={`${API}/documents/${doc.document_id}/file`} target="_blank" rel="noreferrer">
            {doc.original_filename}
          </a>{' '}
          <span className="muted">({doc.document_type})</span>
          {doc.intake_note && <div className="muted">{doc.intake_note}</div>}
        </li>
      ))}
    </ul>
  )
}

// mirrors backend/workflow.py: only an approver may approve or reject
const ACTION_LABELS = { approve: 'Approve', reject: 'Reject', dispute: 'Dispute', hold: 'Put on hold' }
const ACTION_PAST = { approve: 'approved', reject: 'rejected', dispute: 'disputed', hold: 'put on hold' }
const APPROVER_ONLY = new Set(['approve', 'reject'])

function formatTimestamp(value) {
  // action timestamps are stored in UTC without a zone suffix
  return formatDateTime(/[zZ]|[+-]\d\d:\d\d$/.test(value) ? value : `${value}Z`)
}

function Decision({ invoice, user, onUpdated }) {
  const [comment, setComment] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState(null)

  async function act(action) {
    if (!user.name.trim()) {
      setError('Enter your name at the top of the page first.')
      return
    }
    setBusy(true)
    setError(null)
    try {
      const res = await fetch(`${API}/invoices/${invoice.invoice_id}/actions`, {
        method: 'POST',
        headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ action, actor: user.name, role: user.role, comment }),
      })
      const body = await res.json()
      if (!res.ok) throw new Error(body.detail ?? `Server returned ${res.status}`)
      setComment('')
      onUpdated(body)
    } catch (err) {
      setError(err.message)
    } finally {
      setBusy(false)
    }
  }

  return (
    <div className="decision">
      <div>
        <h3>Decision</h3>
        {invoice.allowed_actions.length === 0 ? (
          <p className="muted">This invoice is {formatStatus(invoice.workflow_status)}. No further actions.</p>
        ) : (
          <>
            <textarea
              rows={2}
              placeholder="Comment (required unless approving a clean invoice)"
              value={comment}
              onChange={(e) => setComment(e.target.value)}
            />
            <div className="actions">
              {invoice.allowed_actions.map((action) => {
                const blocked = APPROVER_ONLY.has(action) && user.role !== 'approver'
                return (
                  <button
                    key={action}
                    className={`action-${action}`}
                    disabled={busy || blocked}
                    title={blocked ? 'Only an approver can do this' : ''}
                    onClick={() => act(action)}
                  >
                    {ACTION_LABELS[action] ?? action}
                  </button>
                )
              })}
            </div>
            {error && <p className="error">{error}</p>}
          </>
        )}
      </div>
      <div>
        <h3>History</h3>
        {invoice.actions.length === 0 ? (
          <p className="muted">No decisions yet.</p>
        ) : (
          <ol className="history">
            {invoice.actions.map((entry) => (
              <li key={entry.action_id}>
                <b>{entry.actor}</b> <span className="muted">({entry.role})</span> {ACTION_PAST[entry.action] ?? entry.action}:{' '}
                {formatStatus(entry.from_status)} → <b>{formatStatus(entry.to_status)}</b>
                <span className="muted"> · {formatTimestamp(entry.created_at)}</span>
                {entry.comment && <div className="note">“{entry.comment}”</div>}
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  )
}

const FINAL_STATUSES = new Set(['approved', 'rejected'])

function sumTotals(invoices) {
  return invoices.reduce((sum, inv) => sum + Number(inv.invoice_total), 0)
}

function Summary({ invoices }) {
  const open = invoices.filter((inv) => !FINAL_STATUSES.has(inv.workflow_status))
  const byStatus = (...statuses) => invoices.filter((inv) => statuses.includes(inv.workflow_status))

  const cards = [
    { label: 'Awaiting decision', items: open, tone: '' },
    { label: 'Flagged, not decided', items: open.filter((inv) => (levelOf(inv) ?? 0) > 0), tone: 'level-2' },
    { label: 'Ready for approval', items: byStatus('ready_for_approval'), tone: '' },
    { label: 'Disputed / on hold', items: byStatus('disputed', 'on_hold'), tone: 'level-1' },
    { label: 'Approved', items: byStatus('approved'), tone: 'level-0' },
    { label: 'Rejected', items: byStatus('rejected'), tone: 'level-3' },
  ]

  const vendors = new Map()
  for (const inv of invoices) {
    const findings = inv.analysis?.evidence.length ?? 0
    const v = vendors.get(inv.vendor_name) ?? { name: inv.vendor_name, invoices: 0, findings: 0, worst: 0, flagged: 0 }
    v.invoices += 1
    v.findings += findings
    v.worst = Math.max(v.worst, levelOf(inv) ?? 0)
    if (findings > 0) v.flagged += Number(inv.invoice_total)
    vendors.set(inv.vendor_name, v)
  }
  const topVendors = [...vendors.values()]
    .filter((v) => v.findings > 0)
    .sort((a, b) => b.worst - a.worst || b.findings - a.findings || b.flagged - a.flagged)
    .slice(0, 5)

  return (
    <section className="summary">
      <div className="cards">
        {cards.map((card) => (
          <div key={card.label} className="card">
            <div className="card-label">
              {card.tone && <span className={`dot ${card.tone}`} />}
              {card.label}
            </div>
            <div className="card-value">{card.items.length}</div>
            <div className="card-sub">{formatMoney(sumTotals(card.items))}</div>
          </div>
        ))}
      </div>
      <div className="card vendors">
        <div className="card-label">Vendors with the most issues</div>
        {topVendors.length === 0 ? (
          <p className="muted">No vendor has findings.</p>
        ) : (
          <table>
            <thead>
              <tr>
                <th>Vendor</th>
                <th className="num">Invoices</th>
                <th className="num">Findings</th>
                <th className="num">₹ flagged</th>
                <th>Worst</th>
              </tr>
            </thead>
            <tbody>
              {topVendors.map((v) => (
                <tr key={v.name}>
                  <td>{v.name}</td>
                  <td className="num">{v.invoices}</td>
                  <td className="num">{v.findings}</td>
                  <td className="num">{formatMoney(v.flagged)}</td>
                  <td>
                    <LevelBadge level={v.worst} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        )}
      </div>
    </section>
  )
}

const SOURCE_LABELS = { invoice: 'Invoice', po_shipment: 'PO / shipment', contract: 'Contract rule' }

function AiFinding({ finding }) {
  return (
    <li className="ai-finding">
      <div className="ai-finding-head">
        <LevelBadge level={finding.level} />
        <b>{finding.title}</b>
        {finding.rule && <span className="tag">Rule: {finding.rule}</span>}
        <span className="tag">{finding.written_by === 'llm' ? 'AI' : 'template'}</span>
      </div>
      <p className="why">
        <span className="muted">Why it matters: </span>
        {finding.why_it_matters}
      </p>
      {finding.supporting_values.length > 0 && (
        <ul className="supporting">
          {finding.supporting_values.map((v, i) => (
            <li key={i}>
              <span className="muted">
                {SOURCE_LABELS[v.source] ?? v.source} · {v.field}:
              </span>{' '}
              {v.value ?? <i className="muted">not recorded</i>}
            </li>
          ))}
        </ul>
      )}
    </li>
  )
}

function AiReview() {
  const [rows, setRows] = useState(null)
  const [error, setError] = useState(null)
  const [running, setRunning] = useState(false)

  async function request(url, options) {
    setError(null)
    try {
      const res = await fetch(url, options)
      const body = await res.json()
      if (!res.ok) throw new Error(body.detail ?? `Server returned ${res.status}`)
      setRows(body)
    } catch (err) {
      setError(err.message)
    }
  }

  useEffect(() => {
    request(`${API}/llm-reviews`)
  }, [])

  async function run() {
    setRunning(true)
    await request(`${API}/llm-reviews/run`, { method: 'POST' })
    setRunning(false)
  }

  if (error && !rows) return <p className="error">Could not load the AI review: {error}</p>
  if (!rows) return <p>Loading AI review…</p>

  const reviewed = rows.filter((r) => r.review)
  const byAi = reviewed.filter((r) => r.review.written_by === 'llm').length
  const explained = reviewed.reduce((n, r) => n + r.review.findings.length, 0)
  const lastRun = reviewed.map((r) => r.reviewed_at).sort().at(-1)
  const sorted = [...rows].sort((a, b) => (b.critical_level ?? -1) - (a.critical_level ?? -1))

  const cards = [
    { label: 'Invoices reviewed', value: `${reviewed.length} / ${rows.length}` },
    { label: 'Written by AI', value: byAi, sub: `${reviewed.length - byAi} used template text` },
    { label: 'Findings explained', value: explained },
    { label: 'Last run', value: lastRun ? formatTimestamp(lastRun) : 'Never', small: true },
  ]

  return (
    <section>
      <div className="ai-toolbar">
        <p className="muted">
          The AI explains each rule-check finding in plain English, citing the contract rule and the
          records behind it. It can't add findings or change amounts.
        </p>
        <button className="primary" onClick={run} disabled={running}>
          {running ? 'Running… (about a minute)' : 'Run AI review'}
        </button>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="cards ai-cards">
        {cards.map((card) => (
          <div key={card.label} className="card">
            <div className="card-label">{card.label}</div>
            <div className={`card-value ${card.small ? 'card-value-small' : ''}`}>{card.value}</div>
            {card.sub && <div className="card-sub">{card.sub}</div>}
          </div>
        ))}
      </div>

      <div className="ai-list">
        {sorted.map((row) => (
          <article key={row.invoice_id} className="card ai-invoice">
            <header className="ai-invoice-head">
              <b>{row.invoice_number}</b>
              <span>{row.vendor_name}</span>
              <LevelBadge level={row.critical_level} />
              <span className="muted">{formatStatus(row.workflow_status)}</span>
            </header>
            {!row.review ? (
              <p className="muted">Not reviewed since the last analysis run. Click “Run AI review”.</p>
            ) : (
              <>
                <p className="ai-summary">{row.review.summary}</p>
                {row.review.findings.length > 0 && (
                  <ul className="ai-findings">
                    {row.review.findings.map((f) => (
                      <AiFinding key={f.check} finding={f} />
                    ))}
                  </ul>
                )}
              </>
            )}
          </article>
        ))}
      </div>
    </section>
  )
}

const RUN_STATUS = {
  running: 'Running…',
  finished: 'Finished',
  incomplete: 'Hit step limit',
  failed: 'Failed',
  interrupted: 'Interrupted',
}

function AgentTranscript({ runId }) {
  const [steps, setSteps] = useState(null)
  useEffect(() => {
    fetch(`${API}/agent/runs/${runId}`)
      .then((res) => res.json())
      .then((run) => setSteps(run.transcript ?? []))
      .catch(() => setSteps([]))
  }, [runId])
  if (!steps) return <p className="muted">Loading…</p>
  return (
    <ol className="transcript">
      {steps.map((t, i) => (
        <li key={i}>
          <span className="muted">{t.type === 'rule' ? `record_rule ${t.name}` : t.type}</span>{' '}
          {t.query && <code className="sql">{t.query}</code>}
          <div className="muted">
            {t.error && `Error: ${t.error}`}
            {t.type === 'sql' && !t.error && `${t.row_count} row(s)`}
            {t.type === 'rule' && !t.error && `violations: ${t.violations.join(', ') || 'none'}`}
            {t.type === 'finish' && t.summary}
          </div>
        </li>
      ))}
    </ol>
  )
}

function AgentRuleCard({ rule }) {
  return (
    <article className="card ai-invoice">
      <header className="ai-invoice-head">
        <LevelBadge level={rule.severity} />
        <b>{rule.name}</b>
        <span className="tag">Rule: {rule.rule}</span>
        <span className="muted">
          {rule.violations.length} invoice{rule.violations.length === 1 ? '' : 's'}
        </span>
      </header>
      <p className="ai-summary">{rule.constraint}</p>
      {rule.why_it_matters && <p className="why muted">{rule.why_it_matters}</p>}
      {rule.violations.length > 0 ? (
        <div className="table-wrap rule-table">
          <table>
            <thead>
              <tr>
                {rule.columns.map((c) => (
                  <th key={c}>{c}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {rule.violations.map((v) => (
                <tr key={v.invoice_number}>
                  {rule.columns.map((c) => (
                    <td key={c}>{v.row[c] === null ? <i className="muted">null</i> : String(v.row[c])}</td>
                  ))}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      ) : (
        <p className="muted">No invoice breaks this rule.</p>
      )}
      <details className="queries">
        <summary>SQL</summary>
        <pre className="sql-block">{rule.query}</pre>
      </details>
    </article>
  )
}

function AgentView() {
  const [data, setData] = useState(null)
  const [error, setError] = useState(null)

  async function load() {
    try {
      const res = await fetch(`${API}/agent`)
      if (!res.ok) throw new Error(`Server returned ${res.status}`)
      setData(await res.json())
      setError(null)
    } catch (err) {
      setError(err.message)
    }
  }

  async function start() {
    setError(null)
    const res = await fetch(`${API}/agent/run`, { method: 'POST' })
    if (!res.ok) setError((await res.json()).detail ?? `Server returned ${res.status}`)
    load()
  }

  useEffect(() => {
    load()
  }, [])

  const run = data?.latest_run
  const busy = Boolean(data?.running || run?.status === 'running')
  // follow progress while a run is going
  useEffect(() => {
    if (!busy) return
    const timer = setInterval(load, 3000)
    return () => clearInterval(timer)
  }, [busy])

  if (error && !data) return <p className="error">Could not load the agent results: {error}</p>
  if (!data) return <p>Loading agent results…</p>

  const rules = run?.rules ?? []
  const byInvoice = {}
  for (const rule of rules) {
    for (const v of rule.violations) {
      ;(byInvoice[v.invoice_number] ??= []).push(rule)
    }
  }
  const invoiceNumbers = Object.keys(data.rule_checks).sort()
  const cards = [
    { label: 'Rules turned into SQL', value: rules.length },
    { label: 'Invoices flagged', value: `${Object.keys(byInvoice).length} / ${invoiceNumbers.length}` },
    { label: 'Violations', value: rules.reduce((n, r) => n + r.violations.length, 0) },
    { label: 'Run', value: run ? RUN_STATUS[run.status] ?? run.status : 'Never', small: true },
  ]

  return (
    <section>
      <div className="ai-toolbar">
        <p className="muted">
          An AI agent reads the contract, turns each rule into one SQL query over all invoices and
          runs it read-only. Every row a query returns is a violating invoice, so the evidence comes
          straight from the database. Flags are advice only and never change an invoice&apos;s status.
        </p>
        <button className="primary" onClick={start} disabled={busy}>
          {busy ? 'Agent running…' : 'Run agent'}
        </button>
      </div>
      {error && <p className="error">{error}</p>}

      <div className="cards ai-cards">
        {cards.map((card) => (
          <div key={card.label} className="card">
            <div className="card-label">{card.label}</div>
            <div className={`card-value ${card.small ? 'card-value-small' : ''}`}>{card.value}</div>
          </div>
        ))}
      </div>

      {run?.summary && <p className="ai-summary">{run.summary}</p>}

      <h2 className="section-title">Rules</h2>
      {rules.length === 0 ? (
        <p className="muted">{busy ? 'Rules appear here when the run finishes.' : 'No rules yet. Click “Run agent”.'}</p>
      ) : (
        <div className="ai-list">
          {rules.map((rule) => (
            <AgentRuleCard key={rule.agent_rule_id} rule={rule} />
          ))}
        </div>
      )}

      <h2 className="section-title">By invoice: agent vs. rule checks</h2>
      <div className="table-wrap">
        <table>
          <thead>
            <tr>
              <th>Invoice</th>
              <th>Agent rules broken</th>
              <th>Rule-check findings</th>
            </tr>
          </thead>
          <tbody>
            {invoiceNumbers.map((n) => (
              <tr key={n}>
                <td className="strong">{n}</td>
                <td className="wrap">
                  {(byInvoice[n] ?? []).map((r) => r.name).join(', ') || <span className="muted">none</span>}
                </td>
                <td className="wrap">
                  {data.rule_checks[n].map((c) => c.check).join(', ') || <span className="muted">none</span>}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      {run && (
        <details className="queries">
          <summary>View every query the agent ran ({run.steps} steps)</summary>
          <AgentTranscript runId={run.run_id} key={`${run.run_id}-${run.steps}`} />
        </details>
      )}
    </section>
  )
}

function loadUser() {
  try {
    return JSON.parse(localStorage.getItem('invoice-user')) ?? { name: '', role: 'reviewer' }
  } catch {
    return { name: '', role: 'reviewer' }
  }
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

// summary of the AI review + agent for the main table's "Agents" column
function AgentsCell({ invoice }) {
  const flags = invoice.agent_flags
  const worst = flags.length ? Math.max(...flags.map((f) => f.severity)) : null
  const review = invoice.llm_review
  return (
    <div className="agents-cell">
      {invoice.agent_run_at === null ? (
        <span className="muted">Agent not run</span>
      ) : flags.length === 0 ? (
        <span className="badge level-0">Agent: clean</span>
      ) : (
        <span className={`badge ${LEVELS[worst]?.className ?? ''}`} title={flags.map((f) => f.name).join(', ')}>
          Agent: {flags.length} rule{flags.length === 1 ? '' : 's'}
        </span>
      )}
      {review ? (
        <span className="tag" title={review.summary ?? ''}>
          {review.written_by === 'llm' ? 'AI reviewed' : 'Template review'}
        </span>
      ) : (
        <span className="muted">No AI review</span>
      )}
    </div>
  )
}

function InvoiceAgents({ invoice }) {
  const review = invoice.llm_review
  const flags = invoice.agent_flags
  return (
    <div className="agent-grid">
      <div>
        <h3>AI review</h3>
        {!review ? (
          <p className="muted">Not reviewed yet. Run it from the AI review tab.</p>
        ) : (
          <>
            {review.summary && <p className="ai-summary">{review.summary}</p>}
            {review.findings.length > 0 ? (
              <ul className="ai-findings">
                {review.findings.map((f, i) => (
                  <AiFinding key={i} finding={f} />
                ))}
              </ul>
            ) : (
              <p className="muted">No findings to explain.</p>
            )}
          </>
        )}
      </div>
      <div>
        <h3>Agent flags</h3>
        {invoice.agent_run_at !== null && invoice.agent_run_status !== 'finished' && (
          <p className="muted">
            From a run that ended as “{RUN_STATUS[invoice.agent_run_status] ?? invoice.agent_run_status}”,
            so some rules may be missing.
          </p>
        )}
        {invoice.agent_run_at === null ? (
          <p className="muted">The agent has no results yet. Start a run from the Agent tab.</p>
        ) : flags.length === 0 ? (
          <p className="muted">
            The agent found no broken rules (run of {formatDateTime(invoice.agent_run_at)}).
          </p>
        ) : (
          <ul className="ai-findings">
            {flags.map((f) => (
              <li key={f.name} className="ai-finding">
                <div className="ai-finding-head">
                  <LevelBadge level={f.severity} />
                  <b>{f.name}</b>
                  <span className="tag">Rule: {f.rule}</span>
                </div>
                <p className="why">{f.constraint}</p>
                {f.why_it_matters && (
                  <p className="why">
                    <span className="muted">Why it matters: </span>
                    {f.why_it_matters}
                  </p>
                )}
                <ul className="supporting">
                  {Object.entries(f.row).map(([k, v]) => (
                    <li key={k}>
                      <span className="muted">{k}:</span>{' '}
                      {v === null ? <i className="muted">null</i> : String(v)}
                    </li>
                  ))}
                </ul>
              </li>
            ))}
          </ul>
        )}
      </div>
    </div>
  )
}

export default function App() {
  const [invoices, setInvoices] = useState([])
  const [error, setError] = useState(null)
  const [loading, setLoading] = useState(true)
  const [filter, setFilter] = useState('all')
  const [statusFilter, setStatusFilter] = useState('all')
  const [expanded, setExpanded] = useState(null)
  const [user, setUser] = useState(loadUser)
  const [view, setView] = useState('invoices')

  function updateUser(change) {
    const next = { ...user, ...change }
    setUser(next)
    try {
      localStorage.setItem('invoice-user', JSON.stringify(next))
    } catch {
      // storage unavailable; the choice just won't be remembered
    }
  }

  function replaceInvoice(updated) {
    setInvoices((list) => list.map((inv) => (inv.invoice_id === updated.invoice_id ? updated : inv)))
  }

  useEffect(() => {
    if (view !== 'invoices') return
    fetch(`${API}/invoices`)
      .then((res) => {
        if (!res.ok) throw new Error(`Server returned ${res.status}`)
        return res.json()
      })
      .then(setInvoices)
      .catch((err) => setError(err.message))
      .finally(() => setLoading(false))
  }, [view])

  const counts = { all: invoices.length }
  for (const inv of invoices) {
    const key = String(levelOf(inv) ?? 'pending')
    counts[key] = (counts[key] ?? 0) + 1
  }

  const statusCounts = { all: invoices.length }
  for (const inv of invoices) {
    statusCounts[inv.workflow_status] = (statusCounts[inv.workflow_status] ?? 0) + 1
  }

  const visible = invoices
    .filter((inv) => filter === 'all' || String(levelOf(inv) ?? 'pending') === filter)
    .filter((inv) => statusFilter === 'all' || inv.workflow_status === statusFilter)
    .sort((a, b) => (levelOf(b) ?? -1) - (levelOf(a) ?? -1))

  const statusFilters = [
    ['all', 'All'],
    ['needs_review', 'Needs review'],
    ['ready_for_approval', 'Ready for approval'],
    ['on_hold', 'On hold'],
    ['disputed', 'Disputed'],
    ['approved', 'Approved'],
    ['rejected', 'Rejected'],
  ]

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
        <div className="user">
          <label>
            Acting as{' '}
            <input
              placeholder="Your name"
              value={user.name}
              onChange={(e) => updateUser({ name: e.target.value })}
            />
          </label>
          <select value={user.role} onChange={(e) => updateUser({ role: e.target.value })}>
            <option value="reviewer">Reviewer</option>
            <option value="approver">Approver</option>
          </select>
        </div>
      </header>

      <nav className="tabs">
        <button className={view === 'invoices' ? 'active' : ''} onClick={() => setView('invoices')}>
          Invoices
        </button>
        <button className={view === 'ai' ? 'active' : ''} onClick={() => setView('ai')}>
          AI review
        </button>
        <button className={view === 'agent' ? 'active' : ''} onClick={() => setView('agent')}>
          Agent
        </button>
      </nav>

      {view === 'ai' && <AiReview />}
      {view === 'agent' && <AgentView />}

      {view === 'invoices' && loading && <p>Loading invoices…</p>}
      {view === 'invoices' && error && (
        <p className="error">
          Could not load invoices: {error}. Is the backend running on port 8000?
        </p>
      )}

      {view === 'invoices' && !loading && !error && (
        <>
          <Summary invoices={invoices} />
          <div className="filters">
            <span className="filter-label">Status</span>
            {statusFilters.map(([key, label]) => (
              <button
                key={key}
                className={statusFilter === key ? 'active' : ''}
                onClick={() => setStatusFilter(key)}
              >
                {label} <span className="count">{statusCounts[key] ?? 0}</span>
              </button>
            ))}
          </div>
          <div className="filters">
            <span className="filter-label">Finding</span>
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
                  <th>Agents</th>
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
                        <td>
                          <AgentsCell invoice={inv} />
                        </td>
                      </tr>
                      {open && (
                        <tr className="details">
                          <td colSpan={9}>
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
                            <InvoiceAgents invoice={inv} />
                            <Decision invoice={inv} user={user} onUpdated={replaceInvoice} />
                          </td>
                        </tr>
                      )}
                    </Fragment>
                  )
                })}
                {visible.length === 0 && (
                  <tr>
                    <td colSpan={9} className="muted">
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
