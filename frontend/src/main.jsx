import { useEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import './style.css'

async function call(path, body) {
  const res = await fetch(`/api/${path}`, body && {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
  })
  if (!res.ok) throw new Error((await res.json().catch(() => ({}))).detail || `Request failed (${res.status})`)
  return res.json()
}

const label = code => code.toLowerCase().replaceAll('_', ' ').replace('sku', 'SKU').replace('hsn', 'HSN').replace('gst', 'GST')

function Issue({ issue, busy, onDecide }) {
  const [value, setValue] = useState(issue.suggestion ?? '')
  const where = `${issue.entity} row ${issue.row}`
  return (
    <tr>
      <td><strong>{issue.ref || '(blank)'}</strong><small>{where}</small></td>
      <td><span className="tag">{label(issue.code)}</span></td>
      <td>{issue.message}</td>
      <td className="actions">
        <input aria-label={`New ${issue.field} for ${where}`} placeholder={issue.field} value={value} onChange={e => setValue(e.target.value)} />
        <button disabled={busy || value === issue.value} onClick={() => onDecide(issue, value)}>Save fix</button>
        <button disabled={busy} className="quiet" onClick={() => onDecide(issue, null)}>Leave out</button>
      </td>
    </tr>
  )
}

function App() {
  const [state, setState] = useState(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [outage, setOutage] = useState(false)

  async function run(path, body) {
    setBusy(true)
    setError('')
    try {
      if (path) await call(path, body)
      setState(await call('state'))
    } catch (e) {
      setError(e.message)
    }
    setBusy(false)
  }
  useEffect(() => { run() }, [])

  if (!state) return <main><p role="status">{error || 'Loading…'}</p></main>
  const { gate, issues, mapping, source_rows, audit } = state
  const decide = (i, value) => run('decisions', { entity: i.entity, row: i.row, field: i.field, value })

  return (
    <main>
      <header>
        <div>
          <h1>Cutover console</h1>
          <p>Spreadsheets to Base.com. Simulated brand, sample data, mock target API.</p>
        </div>
        <div className={`verdict ${gate.go ? 'go' : 'nogo'}`} role="status">{gate.go ? 'GO' : 'NO-GO'}</div>
      </header>
      {error && <p className="error" role="alert">{error}</p>}

      <div className="columns">
        <section>
          <h2>Go-live gate</h2>
          <ul className="checks">
            {gate.checks.map(c => (
              <li key={c.name}><b className={c.ok ? 'ok' : 'bad'}>{c.ok ? 'Pass' : 'Fail'}</b><span>{c.name}</span><em>{c.detail}</em></li>
            ))}
          </ul>
        </section>
        <section>
          <h2>Reconciliation</h2>
          <table>
            <thead><tr><th /><th className="num">Clean source</th><th className="num">In target</th></tr></thead>
            <tbody>
              {[['Products', 'products'], ['Stock units', 'stock'], ['Open orders', 'orders'], ['Order value (₹)', 'value']].map(([name, k]) => (
                <tr key={k}><td>{name}</td><td className="num">{gate.source[k].toLocaleString('en-IN')}</td><td className="num">{gate.target[k].toLocaleString('en-IN')}</td></tr>
              ))}
            </tbody>
          </table>
          <p className="note">
            Read {source_rows.catalogue} catalogue, {source_rows.inventory} stock, {source_rows.listings} listing and {source_rows.orders} order rows.
            Channel SKUs: {mapping.exact} exact, {mapping.auto} matched after clean-up, {mapping.review} for review.
          </p>
          <div className="actions">
            <button className="primary" disabled={busy} onClick={() => run('load', { outage_after: outage ? 5 : null })}>Load clean records</button>
            <button disabled={busy} onClick={() => confirm('Remove every record this tool loaded?') && run('rollback', {})}>Roll back</button>
            <label><input type="checkbox" checked={outage} onChange={e => setOutage(e.target.checked)} /> Simulate API outage</label>
          </div>
        </section>
      </div>

      <section>
        <h2>Needs review ({issues.length})</h2>
        {issues.length === 0 ? <p>Nothing left to review.</p> : (
          <div className="scroll"><table>
            <thead><tr><th>Record</th><th>Problem</th><th>Detail</th><th>Decision</th></tr></thead>
            <tbody>{issues.map(i => <Issue key={`${i.entity}${i.row}${i.code}${i.value}`} issue={i} busy={busy} onDecide={decide} />)}</tbody>
          </table></div>
        )}
      </section>

      <section>
        <h2>Audit log</h2>
        {audit.length === 0 ? <p>No actions yet.</p> : (
          <div className="scroll"><table><tbody>
            {audit.map(a => <tr key={a.id}><td className="time">{a.at} UTC</td><td>{a.actor}</td><td>{a.action}</td><td>{a.detail}</td></tr>)}
          </tbody></table></div>
        )}
      </section>
    </main>
  )
}

createRoot(document.getElementById('root')).render(<App />)
