import React, { useEffect, useState } from 'react'
import { get, post } from '../api'
import { useAsync, g, kTok } from '../hooks'
import Icon from '../components/Icon.jsx'
import Chromatogram, { Legend } from '../components/Chromatogram.jsx'
import { Busy, Err, Tag, Tile, GradientTable, Verdict, Skeleton } from '../components/ui.jsx'
import { ReadingSummary } from './Run.jsx'

/* How many peaks the model counted in each run, and which run was the best at
   the time. The step line moves only when a run takes over, so the flat
   stretches (how long since the last improvement) are visible. */
function Progress({ runs, onPick, picked }) {
  const pts = runs.filter((r) => r.reading)
  if (pts.length < 2) return null
  const W = 880, H = 190, P = { l: 44, r: 16, t: 14, b: 34 }
  const nmax = Math.max(...pts.map((r) => r.reading.n_peaks), 1)
  const kmax = runs[runs.length - 1].run
  const X = (k) => P.l + 18 + ((k - 1) / Math.max(kmax - 1, 1)) * (W - P.l - P.r - 36)
  const Y = (n) => P.t + (1 - n / (nmax * 1.1)) * (H - P.t - P.b)
  const byRun = Object.fromEntries(runs.map((r) => [r.run, r]))
  const step = runs.map((r) => { const b = byRun[r.best_after]; return b?.reading ? [r.run, b.reading.n_peaks] : null }).filter(Boolean)
  let d = ''
  step.forEach(([k, n], i) => { d += i === 0 ? `M${X(k)},${Y(n)}` : `H${X(k)}V${Y(n)}` })
  return (
    <div className="card">
      <div className="cardhead"><h3>Peaks the model counted, run by run</h3>
        <span className="legend"><span><i style={{ background: 'var(--series)' }} />each run</span><span><i style={{ background: 'var(--series-2)', borderRadius: 2, width: 14, height: 3 }} />the best run at the time</span></span></div>
      <div className="chart">
        <svg viewBox={`0 0 ${W} ${H}`} role="img" aria-label="peak count of each run and of the best run so far">
          {[0, Math.ceil(nmax / 2), nmax].map((n) => <g key={n}><line x1={P.l} x2={W - P.r} y1={Y(n)} y2={Y(n)} stroke="var(--grid)" />
            <text x={P.l - 8} y={Y(n) + 3.5} textAnchor="end" className="svgtext">{n}</text></g>)}
          {runs.map((r) => (kmax <= 30 || r.run % 5 === 0 || r.run === 1) && <text key={r.run} x={X(r.run)} y={H - 14} textAnchor="middle" className="svgtext">{r.run}</text>)}
          <text x={(W + P.l) / 2} y={H - 2} textAnchor="middle" className="svgtext">run</text>
          <path d={d} fill="none" stroke="var(--series-2)" strokeWidth="2" />
          {pts.map((r) => (
            <circle key={r.run} cx={X(r.run)} cy={Y(r.reading.n_peaks)} r={picked === r.run ? 6 : 4.2} style={{ cursor: 'pointer' }}
                    fill={r.is_best ? 'var(--series)' : 'var(--surface)'} stroke="var(--series)" strokeWidth="1.8" onClick={() => onPick(r.run)}>
              <title>{`run ${r.run}: ${r.reading.n_peaks} peaks, ${r.describe}`}</title>
            </circle>
          ))}
        </svg>
      </div>
      <p className="muted mb0 mt2">A count is the model’s reading, not a measurement, and it is not what decides the best run: each verdict compares two traces as a whole and you confirm it.</p>
    </div>
  )
}

function Detail({ r, best, reload, onChanged }) {
  const { busy, err, run } = useAsync()
  const [data, setData] = useState(null)
  const [why, setWhy] = useState('')
  useEffect(() => { setData(null); get(`/api/trace/${r.run}`).then(setData).catch(() => {}) }, [r.run])
  return (
    <div className="card" id="run-detail">
      <div className="cardhead">
        <h3>Run {r.run} {r.is_best && <Tag kind="rec">best so far</Tag>} <Verdict v={r.verdict} by={r.verdict_by} /></h3>
        <span className="muted">{r.source === 'llm' ? 'proposed by the model' : 'entered by the analyst'} · recorded {String(r.recorded_at).slice(0, 16).replace('T', ' ')}</span>
      </div>
      <div className="grid g48">
        <GradientTable rows={r.gradient} T={r.method.temperature_c} />
        <div className="stack" style={{ gap: 10 }}>
          {r.rationale && <div><div className="label">why it was run</div><p className="mb0 small">{r.rationale}</p></div>}
          {r.expectation && <div><div className="label">what the model expected</div><p className="mb0 small">{r.expectation}</p></div>}
          {r.verdict !== 'first' && <div><div className="label">verdict against run {r.compared_to}</div>
            <p className="mb0 small">{r.reading?.reason || 'No reason from the model.'}{r.verdict_by === 'analyst' && r.verdict_llm && r.verdict_llm !== r.verdict ? ` The model said “${r.verdict_llm}”; the analyst recorded “${r.verdict}”.` : ''}</p></div>}
          {r.note && <div><div className="label">analyst’s note</div><p className="mb0 small">{r.note}</p></div>}
        </div>
      </div>
      <div className="mt4">
        {data ? <Chromatogram data={data} reading={r.reading} title={<span className="muted mono">{r.trace} · {r.original_name}</span>} /> : <div className="skel" style={{ height: 300 }} />}
        {r.reading ? <><div className="mt2"><Legend reading={r.reading} /></div><ReadingSummary r={r.reading} /></> : <p className="muted mt2">Recorded without the model reading the trace.</p>}
      </div>
      {!r.is_best && (
        <details className="disclose mt3">
          <summary>Make run {r.run} the best run instead of run {best}…</summary>
          <p className="muted">The best run is the one whose trace the model is shown in full and builds on. Changing it by hand goes on the record with your reason.</p>
          <div className="row">
            <input style={{ flex: 1, minWidth: 240 }} value={why} onChange={(e) => setWhy(e.target.value)} placeholder="why this run is the better separation" />
            <button disabled={!why.trim() || !!busy} onClick={() => run('setting the best run', () => post('/api/best', { run: r.run, reason: why }).then(() => { setWhy(''); onChanged(); return reload() })).catch(() => {})}>Make it the best</button>
            <Busy label={busy} />
          </div>
          <Err>{err}</Err>
        </details>
      )}
    </div>
  )
}

export default function Results({ st, reload }) {
  const { busy, err, run } = useAsync()
  const [data, setData] = useState(null)
  const [picked, setPicked] = useState(null)
  const load = () => get('/api/runs').then((r) => { setData(r); return r })
  useEffect(() => { load().then((r) => setPicked((p) => p ?? r.best)) }, [st.campaign.n_runs, st.campaign.best])   // eslint-disable-line

  if (!data) return <main><Skeleton rows={4} /></main>
  const runs = data.runs
  const best = runs.find((r) => r.is_best)
  const sel = runs.find((r) => r.run === picked)
  const u = st.campaign.usage
  const sinceBest = best ? runs.length - runs.findIndex((r) => r.run === best.run) - 1 : 0
  const pick = (n) => { setPicked(n); setTimeout(() => document.getElementById('run-detail')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 40) }

  return (
    <main>
      <div className="pagehead">
        <div><h1>Results</h1><p className="sub mb0">Every run in the order the instrument saw it. The best run is the one each new trace is compared against.</p></div>
        <div className="row">
          <Busy label={busy} />
          <button onClick={() => run('revealing', () => post('/api/campaigns/reveal', {})).catch(() => {})}><Icon name="external" />Reveal the campaign folder</button>
        </div>
      </div>
      <Err>{err}</Err>

      {runs.length === 0 && <div className="card"><h3>No runs recorded yet</h3><p className="mb0">The Run tab proposes the first method. Once a run is recorded it appears here with its trace and the model’s reading of it.</p></div>}

      {runs.length > 0 && (
        <>
          <div className="tiles mb4">
            <Tile label="runs" value={`${runs.length}`} unit={`of ${st.budget.limit}`} />
            <Tile label="best run" value={best ? `run ${best.run}` : '—'} note={best?.describe} />
            <Tile label="peaks in the best run" value={best?.reading ? best.reading.n_peaks : '—'} note={best?.reading ? `${best.reading.unresolved.length} unresolved ${best.reading.unresolved.length === 1 ? 'region' : 'regions'}, by the model’s reading` : 'no reading'} />
            <Tile label="since the best run" value={sinceBest} unit={sinceBest === 1 ? 'run' : 'runs'} note="runs that did not beat it" />
            <Tile label="tokens" value={kTok(u.prompt_tokens + u.completion_tokens)} note={`${u.calls} calls, ${Math.round(u.seconds / 60)} min of model time`} />
          </div>

          <Progress runs={runs} onPick={pick} picked={picked} />

          <div className="card">
            <div className="cardhead"><h3>The record</h3><span className="muted mono" style={{ fontSize: 12 }}>{data.csv}</span></div>
            <div className="tablewrap">
              <table className="clickable">
                <thead><tr><th>run</th><th className="l">method</th><th className="l">by</th><th>peaks</th><th>unresolved</th><th>last peak</th><th className="l">verdict</th><th className="l">note</th></tr></thead>
                <tbody>
                  {runs.map((r) => (
                    <tr key={r.run} className={`${r.is_best ? 'best' : ''} ${picked === r.run ? 'picked' : ''}`} onClick={() => pick(r.run)} tabIndex={0}
                        onKeyDown={(e) => { if (e.key === 'Enter') pick(r.run) }} aria-label={`run ${r.run}, open details`}>
                      <td>{r.run}{r.is_best ? ' ★' : ''}</td>
                      <td className="l">{r.describe}</td>
                      <td className="l">{r.source === 'llm' ? 'model' : 'analyst'}</td>
                      <td>{r.reading ? r.reading.n_peaks : '—'}</td>
                      <td>{r.reading ? r.reading.unresolved.length : '—'}</td>
                      <td>{r.reading ? `${g(r.reading.last_peak_min)} min` : '—'}</td>
                      <td className="l"><Verdict v={r.verdict} by={r.verdict_by} /></td>
                      <td className="l wrap">{r.note}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
            <p className="muted mt2 mb0">The same table is kept as <code>runs.csv</code> in the campaign folder and rewritten on every run, so it opens in a spreadsheet without this app.</p>
          </div>

          {sel && <Detail r={sel} best={data.best} reload={reload} onChanged={load} />}

          {data.history.length > 1 && (
            <div className="card flat">
              <div className="label">Campaign events</div>
              {data.history.map((h, i) => <div className="histline" key={i}><span className="when">{String(h.when).slice(0, 16).replace('T', ' ')}</span> <b>{h.event}</b> {h.detail}</div>)}
            </div>
          )}
        </>
      )}
    </main>
  )
}
