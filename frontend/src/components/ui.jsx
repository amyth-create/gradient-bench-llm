import React, { useEffect, useId, useState } from 'react'
import Icon from './Icon.jsx'
import { g } from '../hooks'

/* ── banner: eyebrow category, sentence-case headline, body, actions ───── */
export function Banner({ kind = 'INFO', eyebrow, title, children, form, role, className = '' }) {
  return (
    <div className={`banner ${kind} ${className}`} role={role}>
      {eyebrow && <div className="label">{eyebrow}</div>}
      {title && <h4>{title}</h4>}
      {children}
      {form}
    </div>
  )
}

export function Err({ children }) {
  if (!children) return null
  return <div className="err" role="alert"><Icon name="warn" />{children}</div>
}

export function Busy({ label }) {
  if (!label) return null
  return <span className="busy"><span className="spin" />{label}</span>
}

/* ── lamp: state only, never clickable ────────────────────────────────── */
export function Light({ v, children, title }) {
  return <span className={`light ${v || ''}`} title={title}><i />{children || v}</span>
}

export function Tag({ kind = '', children, title }) {
  return <span className={`tag ${kind}`} title={title}>{children}</span>
}

/* ── the run budget meter ─────────────────────────────────────────────── */
export function Meter({ b, big = false }) {
  const [filled, setFilled] = useState(false)
  useEffect(() => { const r = requestAnimationFrame(() => setFilled(true))
                    return () => cancelAnimationFrame(r) }, [])
  const w = Math.max(2, Math.min(100, (b.fraction || 0) * 100))
  return (
    <span className={`meter ${b.state} ${big ? 'big' : ''}${filled ? ' in' : ''}`} data-fill=""
          role="progressbar" aria-valuemin={0} aria-valuemax={b.limit} aria-valuenow={b.used}
          aria-label={`${b.used} of ${b.limit} methods used`}>
      <i style={{ width: `${w}%` }} />
    </span>
  )
}

/* ── segmented control: a selection, never a primary action ───────────── */
export function Segmented({ options, value, onChange, label }) {
  return (
    <div className="seg" role="group" aria-label={label}>
      {options.map((o) => {
        const v = typeof o === 'string' ? o : o.value
        const l = typeof o === 'string' ? o : o.label
        return <button key={v} type="button" aria-pressed={value === v} onClick={() => onChange(v)}>{l}</button>
      })}
    </div>
  )
}

/* ── a labelled field ─────────────────────────────────────────────────── */
export function Field({ label, help, error, children, unit, className = '' }) {
  const id = useId()
  const child = React.isValidElement(children)
    ? React.cloneElement(children, { id, 'aria-describedby': help ? `${id}-h` : undefined,
                                     'aria-invalid': error ? true : undefined })
    : children
  return (
    <div className={`field ${className}`}>
      <label htmlFor={id}>{label}</label>
      {unit ? <div className="inputrow">{child}<span className="unit">{unit}</span></div> : child}
      {help && <div className="help" id={`${id}-h`}>{help}</div>}
      <Err>{error}</Err>
    </div>
  )
}

/* ── stat tiles ───────────────────────────────────────────────────────── */
export function Tile({ label, value, unit, note }) {
  return (
    <div className="tile">
      <div className="label">{label}</div>
      <div className="v">{value}{unit && <small> {unit}</small>}</div>
      {note && <div className="note">{note}</div>}
    </div>
  )
}

/* ── the gradient table an analyst keys into the instrument ───────────── */
export function GradientTable({ rows, T, compact = false }) {
  return (
    <div className={`tablewrap ${compact ? 'tight' : ''}`}>
      <table>
        <thead><tr><th className="l">time (min)</th><th>%B</th><th className="l">phase</th></tr></thead>
        <tbody>
          {(rows || []).map((r, i) => (
            <tr key={i}><td className="l num">{g(r.time_min)}</td>
              <td className="num">{g(r.pct_b, 1)}</td><td className="l">{r.phase}</td></tr>
          ))}
          {T != null && (
            <tr><td className="l" colSpan={2}>column temperature</td><td className="l num">{g(T, 1)} °C</td></tr>
          )}
        </tbody>
      </table>
    </div>
  )
}

/* ── the gradient as a picture: %B against time, with the limits' box ──── */
export function GradientPlot({ nodes, limits, height = 150 }) {
  const W = 320, H = height, P = { l: 34, r: 10, t: 10, b: 24 }
  const tmax = Math.max(limits?.duration_min?.[1] || 0, ...nodes.map((n) => Number(n.time_min) || 0), 1)
  const X = (t) => P.l + (t / tmax) * (W - P.l - P.r)
  const Y = (b) => P.t + (1 - b / 100) * (H - P.t - P.b)
  const pts = nodes.filter((n) => n.time_min !== '' && n.pct_b !== '').map((n) => `${X(+n.time_min)},${Y(+n.pct_b)}`).join(' ')
  return (
    <svg viewBox={`0 0 ${W} ${H}`} className="gplot" role="img"
         aria-label={`gradient profile: ${nodes.map((n) => `${n.pct_b} %B at ${n.time_min} min`).join(', ')}`}>
      {[0, 50, 100].map((b) => (
        <g key={b}><line x1={P.l} x2={W - P.r} y1={Y(b)} y2={Y(b)} stroke="var(--grid)" />
          <text x={P.l - 6} y={Y(b) + 3.5} textAnchor="end" className="svgtext">{b}</text></g>
      ))}
      {[0, tmax / 2, tmax].map((t) => (
        <text key={t} x={X(t)} y={H - 7} textAnchor="middle" className="svgtext">{g(t, 1)}</text>
      ))}
      <text x={W - P.r} y={H - 7} textAnchor="end" className="svgtext" dx={0} dy={-12}>min</text>
      <polyline points={pts} fill="none" stroke="var(--series)" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round" />
      {nodes.map((n, i) => (n.time_min !== '' && n.pct_b !== '') &&
        <circle key={i} cx={X(+n.time_min)} cy={Y(+n.pct_b)} r="3.4" fill="var(--surface)" stroke="var(--series)" strokeWidth="1.5" />)}
    </svg>
  )
}

export function Skeleton({ rows = 3 }) {
  return (
    <div className="card" aria-busy="true" aria-live="polite">
      <div className="stack">
        {Array.from({ length: rows }).map((_, i) => (
          <div key={i} className="skel" style={{ width: `${70 - i * 12}%`, height: i === 0 ? 22 : 14 }} />
        ))}
      </div>
    </div>
  )
}

export function Disclose({ summary, children, open = false }) {
  return (
    <details className="disclose" open={open}>
      <summary>{summary}</summary>
      {children}
    </details>
  )
}

/* ── the verdict, the same wording everywhere ─────────────────────────── */
export const VERDICT_WORD = { first: 'first run', better: 'better', worse: 'not as good', tie: 'no difference' }
export function Verdict({ v, by }) {
  if (!v) return <span className="muted">—</span>
  const kind = v === 'better' || v === 'first' ? 'pass' : v === 'worse' ? '' : 'info'
  return <Tag kind={kind} title={by === 'analyst' ? 'decided by the analyst' : by === 'llm' ? 'the model’s verdict, confirmed' : ''}>
    {VERDICT_WORD[v] || v}{by === 'analyst' ? ' · analyst' : ''}</Tag>
}

/* ── extend / finish / reopen ─────────────────────────────────────────── */
export function BudgetActions({ b, reload, show, post, run, busy, err }) {
  const [n, setN] = useState(5)
  const [why, setWhy] = useState('')
  const [end, setEnd] = useState('')
  const call = (label, url, body) => run(label, () => post(url, body).then(() => { setWhy(''); setEnd(''); return reload() })).catch(() => {})
  if (b.finished) {
    return (
      <div className="mt3">
        <Field label="Reopen this campaign: why?">
          <div className="row">
            <input style={{ flex: 1, minWidth: 220 }} value={why} onChange={(e) => setWhy(e.target.value)} placeholder="e.g. one more confirmation run at the best method" />
            <button disabled={!why.trim()} onClick={() => call('reopening', '/api/campaign/reopen', { reason: why })}>Reopen</button>
          </div>
        </Field>
        <Busy label={busy} /><Err>{err}</Err>
      </div>
    )
  }
  return (
    <div className={`grid ${show.extend && show.finish ? 'g2' : ''} mt3`}>
      {show.extend && (
        <div className="ctrl">
          <div className="top"><label>Extend the budget</label></div>
          <div className="inputrow">
            <input type="number" min="1" step="1" value={n} onChange={(e) => setN(+e.target.value)} />
            <span className="unit">more methods</span>
          </div>
          <input value={why} placeholder="why these methods are needed (goes on the record)" onChange={(e) => setWhy(e.target.value)} />
          <div className="row">
            <button className="primary" disabled={!why.trim() || !(n >= 1)} onClick={() => call('extending', '/api/budget/extend', { n, reason: why })}>Extend by {n} {n === 1 ? 'method' : 'methods'}</button>
          </div>
        </div>
      )}
      {show.finish && (
        <div className="ctrl">
          <div className="top"><label>Finish this campaign</label></div>
          <input value={end} placeholder="why you are stopping (goes on the record)" onChange={(e) => setEnd(e.target.value)} />
          <div className="chips">
            {['separation is good enough', 'run budget spent', 'sample or column changed'].map((p) => (
              <button key={p} className="chip" aria-pressed={end === p} onClick={() => setEnd(p)}>{p}</button>
            ))}
          </div>
          <div className="row">
            <button disabled={!end.trim()} onClick={() => call('finishing', '/api/campaign/finish', { reason: end })}>Finish the campaign</button>
          </div>
          <p className="muted mb0" style={{ fontSize: 12.5 }}>Stops new methods being proposed. Nothing is deleted or locked, and it can be reopened.</p>
        </div>
      )}
    </div>
  )
}
