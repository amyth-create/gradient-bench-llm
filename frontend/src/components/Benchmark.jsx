import React, { useCallback, useEffect, useState } from 'react'
import { get, runJob } from '../api'
import { useAsync, useLocal, g, kTok } from '../hooks'
import Icon from './Icon.jsx'
import Chromatogram, { Legend } from './Chromatogram.jsx'
import { Banner, Busy, Err, Tag, Tile, Disclose, VERDICT_WORD } from './ui.jsx'

/* The deployment benchmark: 18 requests over simulated chromatograms whose
   right answers are known, sent the way a campaign sends them. It is the first
   step of a campaign (Run tab, before step 1) and stays on the Setup tab. */

const BANNER = { ready: 'PASS', care: 'WATCH', poor: 'HALT', failed: 'HALT' }
const GRADE = { strong: 'pass', usable: 'watch', weak: 'halt' }
const when = (s) => String(s || '').slice(0, 16).replace('T', ' ')

export function useBenchmark(dep) {
  const [d, setD] = useState(null)
  const load = useCallback(() => get('/api/benchmark').then((r) => { setD(r); return r }), [])
  useEffect(() => { load().catch(() => {}) }, [load, dep])
  return [d, load]
}

function how(res) {
  const e = res.settings?.reasoning_effort
  return `${res.deployment}${e ? ` at ${e} reasoning effort` : ''}`
}

/* one task's outcome as a tag */
function Outcome({ t, a }) {
  if (!a) return <span className="muted">—</span>
  if (a.skipped) return <Tag>not sent</Tag>
  if (a.error) return <Tag kind="halt" title={a.error}>failed</Tag>
  const s = a.score
  if (t.task === 'compare') return <Tag kind={s.right ? 'pass' : 'halt'}>{s.right ? 'right' : 'wrong'}</Tag>
  if (t.task === 'propose') return s.improved ? <Tag kind="pass">better</Tag> : s.valid ? <Tag kind="watch">no better</Tag> : <Tag kind="halt" title={s.why}>not usable</Tag>
  const exact = s.count_ok && s.missed.length === 0 && s.false.length === 0
  if (exact && s.in_unresolved.length) return <Tag kind="info" title="Nothing wrong, but it left peaks that stand on their own inside a stretch it reported as unresolved">cautious</Tag>
  return <Tag kind={exact ? 'pass' : s.missed.length <= 0.15 * s.n_clear ? 'watch' : 'halt'}>{exact ? 'right' : 'partly'}</Tag>
}

function said(t, a) {
  if (!a || a.skipped) return '—'
  if (a.error) return a.error
  const s = a.score
  if (t.task === 'compare') return `${VERDICT_WORD[s.verdict] || s.verdict} · ${s.found}/${s.n_clear} peaks named in the new run`
  if (t.task === 'propose') return s.valid ? `${s.describe}: ${s.after.n_clear} peaks` : `${s.describe || 'no method'} (${s.why})`
  return `${s.n_reported} peaks · ${s.found}/${s.n_clear} named${s.in_unresolved.length ? ` · ${s.in_unresolved.length} left as unresolved` : ''}${s.false.length ? ` · ${s.false.length} not there` : ''}`
}

function TaskDetail({ id, stamp }) {
  const [d, setD] = useState(null)
  useEffect(() => { setD(null); get(`/api/benchmark/item/${id}`).then(setD).catch(() => {}) }, [id, stamp])
  if (!d) return <div className="skel mt3" style={{ height: 240 }} />
  const { task: t, answer: a, views } = d
  const reading = a?.reply && t.task !== 'propose' ? a.reply : null
  const s = a?.score
  return (
    <div className="mt4" id="bench-detail">
      {views.map((v, i) => {
        const mine = reading && i === views.length - 1
        return (
          <div className={i ? 'mt4' : ''} key={v.name}>
            <Chromatogram data={v.trace} reading={mine ? reading : null} truth={v.truth} height={250}
                          title={<span><b className="mono">{v.role}</b> <span className="muted">{v.describe} · {v.truth.n_clear} peaks of their own from {v.truth.n_compounds} compounds</span></span>} />
            {mine && <div className="mt2"><Legend reading={reading} /></div>}
          </div>
        )
      })}
      <div className="legend mt2">
        <span><i style={{ background: 'var(--accent)', borderRadius: 1, width: 2, height: 9 }} />a peak that stands on its own (the truth)</span>
        <span><i style={{ background: 'var(--ink-faint)', borderRadius: 1, width: 2, height: 5 }} />every compound, also the ones hidden under a neighbour</span>
      </div>
      {reading && (
        <div className="reading">
          <p className="mb0">{reading.summary}</p>
          {reading.verdict && <p className="mb0 mt2"><b>Verdict: {VERDICT_WORD[reading.verdict]}</b> <span className="muted">(the answer is “{t.answer}”)</span>. {reading.reason}</p>}
          {s?.in_unresolved?.length > 0 && <p className="mb0 mt2 muted">Left inside a stretch it reported as unresolved: {s.in_unresolved.map((x) => g(x, 2)).join(', ')} min.</p>}
          {s?.missed?.length > 0 && <p className="mb0 mt2 muted">Missed: {s.missed.map((x) => g(x, 2)).join(', ')} min.</p>}
          {s?.false?.length > 0 && <p className="mb0 mt2 muted">Named but not there: {s.false.map((x) => g(x, 2)).join(', ')} min{s.counted_front ? ' (the injection disturbance among them)' : ''}.</p>}
        </div>
      )}
      {t.task === 'propose' && a?.reply && (
        <div className="reading">
          <p className="mb0"><b className="mono">{s.describe || 'no usable method'}</b>{s.valid ? `: ${s.after.n_clear} peaks of their own on the simulator, against ${s.before.n_clear} in the run it was shown (${s.best_known} is the best known).` : ` (${s.why}).`}</p>
          {a.reply.rationale && <p className="mb0 mt2 muted">{a.reply.rationale}</p>}
        </div>
      )}
      {a?.error && <Err>{a.error}</Err>}
    </div>
  )
}

function Tasks({ d }) {
  const [picked, setPicked] = useState(null)
  const byId = Object.fromEntries((d.result?.items || []).map((i) => [i.id, i]))
  const pick = (id) => { setPicked(id); setTimeout(() => document.getElementById('bench-detail')?.scrollIntoView({ behavior: 'smooth', block: 'nearest' }), 60) }
  return (
    <>
      <div className="tablewrap mt3">
        <table className="clickable">
          <thead><tr><th className="l">task</th><th className="l">kind</th><th className="l">the right answer</th><th className="l">the model</th><th className="l">outcome</th></tr></thead>
          <tbody>
            {d.tasks.map((t) => (
              <tr key={t.id} className={picked === t.id ? 'picked' : ''} onClick={() => pick(t.id)} tabIndex={0}
                  onKeyDown={(e) => { if (e.key === 'Enter') pick(t.id) }} aria-label={`${t.id}, open the chromatogram`}>
                <td className="l">{t.id}</td>
                <td className="l">{t.level}</td>
                <td className="l">{t.answer}</td>
                <td className="l wrap">{said(t, byId[t.id])}</td>
                <td className="l"><Outcome t={t} a={byId[t.id]} /></td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="muted mt2 mb0">Click a task to see the export it is about, with what the simulator put in it marked under the axis{d.result ? ' and the model’s reading on top' : ''}.</p>
      {picked && <TaskDetail id={picked} stamp={d.result?.when} />}
    </>
  )
}

/* the same benchmark on deployments it was measured on, to hold a result against */
function Reference({ sp, res }) {
  const rows = sp.reference?.results || []
  if (!rows.length) return null
  const line = (key, x, mine) => (
    <tr key={key} className={mine ? 'best' : ''}>
      <td className="l">{x.deployment}{x.reasoning_effort ? ` at ${x.reasoning_effort}` : ''}{mine ? ' (this result)' : ''}</td>
      <td className="l"><Tag kind={GRADE[{ ready: 'strong', care: 'usable', poor: 'weak', failed: 'weak' }[x.level]]}>{x.label}</Tag></td>
      <td>{x.reading.found}/{x.reading.clear}</td><td>{x.reading.in_unresolved}</td><td>{x.reading.missed}</td><td>{x.reading.false}</td>
      <td>{x.compare.right}/{x.compare.pairs}</td><td>{x.propose.improved}/{x.propose.n}</td>
      <td>{g(x.seconds.compare, 0)} s</td>
    </tr>
  )
  const s = res?.summary
  const mine = s && s.level !== 'failed' && !rows.some((x) => x.deployment === res.deployment && (x.reasoning_effort || '') === (res.settings?.reasoning_effort || ''))
  return (
    <>
      <h4 className="mt6">The same benchmark on other deployments</h4>
      <div className="tablewrap">
        <table>
          <thead><tr><th className="l">deployment</th><th className="l">level</th><th>peaks named</th><th>left unresolved</th><th>missed</th><th>not there</th><th>verdicts right</th><th>better methods</th><th>read a pair</th></tr></thead>
          <tbody>
            {mine && line('mine', { deployment: res.deployment, reasoning_effort: res.settings?.reasoning_effort, level: s.level, label: s.label, reading: s.reading, compare: s.compare, propose: s.propose, seconds: { compare: s.usage.per_call.compare.seconds } }, true)}
            {rows.map((x) => line(x.deployment + x.reasoning_effort, x, false))}
          </tbody>
        </table>
      </div>
      <p className="muted mt2 mb0">{sp.reference.note} One run each: a second run of the same deployment can differ by a few peaks.</p>
    </>
  )
}

function Summary({ res }) {
  const s = res.summary, r = s.reading, c = s.compare, p = s.propose, u = s.usage
  return (
    <>
      {s.level !== 'failed' && (
        <div className="tiles mt3">
          <Tile label="reading" value={`${r.found}/${r.clear}`} unit="peaks named"
                note={<><Tag kind={GRADE[r.grade]}>{r.grade}</Tag> {r.in_unresolved} left as unresolved · {r.missed} missed · {r.false} not there · count right on {r.count_ok} of {r.answered} exports</>} />
          <Tile label="comparing" value={`${c.right}/${c.pairs}`} unit="verdicts right"
                note={<><Tag kind={GRADE[c.grade]}>{c.grade}</Tag> {c.clear[0]}/{c.clear[1]} plain · {c.close[0]}/{c.close[1]} close{c.replicate ? ` · same run twice: “${VERDICT_WORD[c.replicate] || c.replicate}”` : ''}</>} />
          <Tile label="proposing" value={`${p.improved}/${p.n}`} unit="better methods"
                note={<><Tag kind={GRADE[p.grade]}>{p.grade}</Tag> {p.valid}/{p.n} inside the limits at once{p.gap_closed != null ? ` · ${Math.round(p.gap_closed * 100)} % of the way to the best known` : ''}</>} />
        </div>
      )}
      <ul className="expect">
        {s.expect.map((e) => <li key={e.about}><span className="label">{e.about}</span>{e.text}</li>)}
      </ul>
      <p className="muted mb0">{u.calls} requests, {kTok(u.prompt_tokens)} tokens in and {kTok(u.completion_tokens)} out, {g(res.wall_s, 0)} s{s.errors ? `, ${s.errors} failed` : ''} · {when(res.when)}{res.campaign ? ` · run from “${res.campaign}”` : ''}</p>
    </>
  )
}

export default function Benchmark({ llm, variant = 'card', campaign, dep, onDone }) {
  const [d, load] = useBenchmark(dep)
  const { busy, err, run } = useAsync()
  const [skipped, setSkipped] = useLocal(`gl.bench.skip.${campaign || ''}`, false)
  const [open, setOpen] = useState(false)
  if (!d) return null

  const sp = d.spec, res = d.result
  const can = !!llm?.configured
  const start = () => run('benchmarking the deployment', (prog) => runJob('/api/benchmark/run', {}, prog).then(load))
    .then(() => { setSkipped(false); if (onDone) onDone() }).catch(() => {})
  const button = (label, cls = 'primary') => (
    <button className={cls} disabled={!can || !!busy} onClick={start} title={can ? '' : 'The model is not set up'}><Icon name="flask" />{label}</button>
  )
  const size = <span className="muted">{sp.requests} requests · about {kTok(sp.tokens_est)} tokens in · a few minutes</span>
  const stale = res && !d.current
  const step = variant === 'step'
  const state = res && d.current ? 'done' : skipped ? 'done' : 'now'

  const intro = (
    <>
      <p className="lead">
        Before the campaign leans on <b>{llm?.demo ? 'the offline stand-in' : (d.deployment || 'the model')}</b>, see what it does where the answers are known:
        {' '}{sp.read} exports to read, {sp.compare} pairs to compare and {sp.propose} runs to improve on, sent with this campaign’s prompt and settings exactly as a campaign sends them.
      </p>
      <p className="muted">The chromatograms are simulated from the measured retention of {sp.sets.map((x) => x.compounds).join(' and ')} real compounds, so every answer can be scored. It is also the deployment check: the first request goes out alone, and if the deployment cannot answer it the run stops there with the reason.</p>
    </>
  )
  const headline = res && (
    <Banner kind={stale ? 'NEUTRAL' : BANNER[res.summary.level]} eyebrow={res.demo ? 'benchmark of the offline stand-in, not of a model' : 'deployment benchmark'}
            title={`${res.summary.label}: ${how(res)}`}>
      {stale && <p>This result is for another deployment, other model settings or another prompt than the campaign uses now{d.deployment ? ` (${d.deployment})` : ''}. Run the benchmark again to see what to expect from the one in use.</p>}
      {!stale && <p>{res.summary.meaning}{d.source === 'deployment' ? ' Benchmarked earlier with the same deployment, settings and prompt, so it applies to this campaign as it is.' : ''}</p>}
    </Banner>
  )
  const body = (
    <>
      {!res && intro}
      {headline}
      {res && <Summary res={res} />}
      <div className="row mt3">
        {button(res ? 'Run the benchmark again' : 'Run the benchmark', res && !stale ? '' : 'primary lg')}
        {step && !res && !skipped && <button className="ghost" disabled={!!busy} onClick={() => setSkipped(true)}>Skip for now</button>}
        {busy ? <Busy label={busy} /> : size}
      </div>
      <Err>{err}</Err>
      <Disclose summary={res ? 'Every task, its right answer and what the model said…' : 'What is in the benchmark…'} open={open}>
        <Tasks d={d} />
        <Reference sp={sp} res={res} />
        <p className="muted mt3 mb0">{sp.caveat}</p>
        <p className="muted mt2 mb0">Source of the compounds: {sp.source}. Benchmark version {sp.version}, data {sp.data}.</p>
      </Disclose>
    </>
  )

  if (!step) {
    return (
      <div className="card" id="benchmark">
        <div className="cardhead"><h3>What to expect from this deployment</h3>{res && !stale && <Tag kind={GRADE[{ ready: 'strong', care: 'usable', poor: 'weak', failed: 'weak' }[res.summary.level]]}>{res.summary.label}</Tag>}</div>
        {body}
      </div>
    )
  }
  return (
    <section className={`card step ${state}`} aria-labelledby="s0">
      <div className="stephead">
        <span className="n">First</span>
        <h2 id="s0">Benchmark the deployment</h2>
        <span className="state row" style={{ gap: 8 }}>
          {res && !stale && <Tag kind={GRADE[{ ready: 'strong', care: 'usable', poor: 'weak', failed: 'weak' }[res.summary.level]]}>{res.summary.label}</Tag>}
          {!res && skipped && <><Tag>skipped</Tag><button className="sm ghost" onClick={() => { setSkipped(false); setOpen(false) }}>show</button></>}
        </span>
      </div>
      {!(skipped && !res) && body}
    </section>
  )
}
