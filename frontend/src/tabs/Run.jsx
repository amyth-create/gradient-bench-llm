import React, { useEffect, useRef, useState } from 'react'
import { get, post, upload, runJob } from '../api'
import { useAsync, g, kTok } from '../hooks'
import Icon from '../components/Icon.jsx'
import Chromatogram, { Legend } from '../components/Chromatogram.jsx'
import MethodForm, { blankMethod, methodErrors } from '../components/MethodForm.jsx'
import { InstrumentRun } from '../components/Instrument.jsx'
import Benchmark from '../components/Benchmark.jsx'
import { Banner, Busy, Err, Tag, Meter, GradientTable, GradientPlot, Tile, Segmented, Disclose, BudgetActions, VERDICT_WORD } from '../components/ui.jsx'

/* What the model said it saw, as numbers the analyst can check against the picture. */
export function ReadingSummary({ r }) {
  const n = (s) => r.peaks.filter((p) => p.state === s).length
  return (
    <div className="reading">
      <span className="counts" aria-live="polite">
        <span><b>{r.n_peaks}</b> peaks</span>
        <span><b>{n('resolved')}</b> resolved</span>
        <span><b>{n('partial')}</b> partly</span>
        <span><b>{n('fused')}</b> fused</span>
        <span><b>{r.unresolved.length}</b> unresolved {r.unresolved.length === 1 ? 'region' : 'regions'}</span>
        <span>first <b>{g(r.first_peak_min)}</b> · last <b>{g(r.last_peak_min)}</b> min</span>
      </span>
      <p className="mb0 mt2">{r.summary}</p>
      {r.unresolved.length > 0 && (
        <ul className="plain">
          {r.unresolved.map((u, i) => <li key={i}><b className="mono">{g(u.from_min)}–{g(u.to_min)} min</b> {u.note}</li>)}
        </ul>
      )}
    </div>
  )
}

function useTrace(which, dep) {
  const [data, setData] = useState(null)
  useEffect(() => {
    let live = true
    setData(null)
    if (which == null) return undefined
    get(`/api/trace/${which}`).then((r) => { if (live) setData(r) }).catch(() => {})
    return () => { live = false }
  }, [which, dep])
  return data
}

export default function Run({ st, reload, setTab }) {
  const { busy, err, run, setErr } = useAsync()
  const [over, setOver] = useState(false)
  const [own, setOwn] = useState(null)             // the analyst's own method, while it is being typed
  const [ownWhy, setOwnWhy] = useState('')
  const [verdict, setVerdict] = useState(null)
  const [note, setNote] = useState('')
  const [recorded, setRecorded] = useState(null)
  const [bestRun, setBestRun] = useState(null)
  const fileRef = useRef(null)
  const autoRead = useRef(null)

  const p = st.pending, b = st.budget, c = st.campaign, llm = st.llm
  const inst = st.instrument, wired = inst && inst.mode !== 'manual'
  const onInstrument = p?.step === 'running'
  const step = p?.step || 'propose'
  const blocked = st.next.blocked
  const best = c.best
  const reading = p?.reading
  const trace = useTrace(p?.trace ? 'pending' : null, p?.uploaded_at)
  const bestTrace = useTrace(p?.trace && best ? best : null, best)
  const canAsk = llm?.configured

  useEffect(() => { setVerdict(null); setNote(''); setErr(null) }, [p?.run])   // eslint-disable-line
  useEffect(() => {
    if (p?.trace && best) get('/api/runs').then((r) => setBestRun(r.runs.find((x) => x.run === best) || null)).catch(() => {})
    else setBestRun(null)
  }, [p?.trace, best])

  const ask = () => run('asking the model for the next method', (prog) => runJob('/api/suggest', {}, prog).then(reload)).then(() => setRecorded(null)).catch(() => {})
  const doRead = () => run('the model is reading the trace', (prog) => runJob('/api/read', {}, prog).then(reload)).catch(() => {})
  /* The reading starts by itself once, when a trace arrives; a failure is not retried behind the analyst's back. */
  useEffect(() => {
    if (step === 'read' && canAsk && !busy && autoRead.current !== p.uploaded_at) { autoRead.current = p.uploaded_at; doRead() }
  }, [step, p?.uploaded_at])   // eslint-disable-line
  const onFiles = (files) => files[0] && run('uploading', () => upload(files[0]).then(reload)).catch(() => {})
  const submitOwn = () => run('saving your method', () => post('/api/manual', { method: own, reason: ownWhy }).then(reload))
    .then(() => { setOwn(null); setOwnWhy(''); setRecorded(null) }).catch(() => {})
  const discard = () => run('discarding', () => post('/api/discard').then(reload)).catch(() => {})
  const record = () => run('recording', () => post('/api/record', { verdict: best ? (verdict || reading?.verdict) : null, note })
    .then((r) => { setRecorded(r); return reload() })).catch(() => {})

  const final = verdict || reading?.verdict || null
  const overruled = reading?.verdict && verdict && verdict !== reading.verdict
  const sent = trace?.sent

  return (
    <main>
      {llm?.demo && (
        <Banner kind="WATCH" eyebrow="offline demo" title="A stand-in is answering instead of a model">
          <p>The app was started with <code>--demo</code>. Proposals are a fixed walk through the limits and readings are a count of local maxima. Use it to learn the screens, not to develop a method.</p>
        </Banner>
      )}
      {llm && !llm.configured && (
        <Banner kind="WATCH" eyebrow="model" title="The model is not set up yet">
          <p>{llm.reason}</p>
          <p className="muted mt2">Until then you can still enter methods yourself, upload traces and record your own verdicts. <button className="sm ghost" onClick={() => setTab('Setup')}>Open Setup</button></p>
        </Banner>
      )}
      {b.finished && (
        <Banner kind="FINISHED" eyebrow="campaign" title="This campaign is closed"
                form={<BudgetActions b={b} reload={reload} show={{}} post={post} run={run} busy={busy} err={err} />}>
          <p>{b.reason}</p>
        </Banner>
      )}
      {!b.finished && b.exhausted && !p && (
        <Banner kind="EXHAUSTED" eyebrow="budget" title="Out of methods: extend the budget or finish the campaign"
                form={<BudgetActions b={b} reload={reload} show={{ extend: true, finish: true }} post={post} run={run} busy={busy} err={err} />}>
          <p>{b.reason}{best ? ` The best run is run ${best}: ${c.best_method}.` : ''}</p>
        </Banner>
      )}
      {recorded && !p && (
        <Banner kind="PASS" eyebrow="recorded" title={`Run ${recorded.run.run} is on the record`}>
          <p>{recorded.run.verdict === 'first' ? 'The first run is the best so far by default.'
            : recorded.run.verdict === 'better' ? `It is the new best run, ahead of run ${recorded.run.compared_to}.`
            : `Run ${recorded.best} stays the best run.`} The method, the trace and the reading are in the campaign folder.</p>
        </Banner>
      )}

      {/* before the first method: what can be expected of the deployment */}
      {c.n_runs === 0 && !p && !blocked && (
        <Benchmark variant="step" llm={llm} campaign={c.root} dep={`${llm?.deployment}|${JSON.stringify(st.settings)}`} />
      )}

      {/* step 1 */}
      <section className={`card step ${step === 'propose' ? 'now' : 'done'}`} aria-labelledby="s1">
        <div className="stephead">
          <span className="n">Step 1</span>
          <h2 id="s1">{p ? `Run ${p.run}: ${p.source === 'llm' ? 'the model’s method' : 'your method'}` : blocked ? 'Nothing to run right now' : st.next.title}</h2>
          {p && <span className="state"><Tag kind={p.source === 'llm' ? 'info' : ''}>{p.source === 'llm' ? 'model proposal' : 'entered by you'}</Tag></span>}
        </div>
        {!p && (
          <>
            <p className="lead">{blocked ? (b.finished ? 'Reopen the campaign above to run another method. The record stays readable on the Results tab.' : 'Extend the budget above with a reason, or finish the campaign.') : st.next.detail}</p>
            {!blocked && !own && (
              <div className="row">
                <button className="primary lg" disabled={!canAsk || !!busy} onClick={ask} title={canAsk ? '' : 'The model is not set up'}>
                  <Icon name="flask" />{c.n_runs === 0 ? 'Ask the model for the first method' : 'Ask the model for the next method'}
                </button>
                <button disabled={!!busy} onClick={() => setOwn(blankMethod(st.limits))}><Icon name="plus" />Enter a method yourself</button>
                <Busy label={busy} />
              </div>
            )}
            {!blocked && own && (
              <div className="mt3">
                <p className="muted">For a method you already planned or ran: the lab’s usual scouting gradient, one from the literature, a repeat. It goes through the same limits, and the model is told it was yours.</p>
                <MethodForm value={own} onChange={setOwn} limits={st.limits} />
                <div className="field mt3"><label htmlFor="ownwhy">Why this method (the model reads this)</label>
                  <input id="ownwhy" value={ownWhy} onChange={(e) => setOwnWhy(e.target.value)} placeholder="e.g. our standard 5 to 95 scouting gradient" /></div>
                <div className="row mt3">
                  <button className="primary" disabled={methodErrors(own, st.limits).length > 0 || !!busy} onClick={submitOwn}><Icon name="check" />Use this method for run {c.n_runs + 1}</button>
                  <button className="ghost" onClick={() => setOwn(null)}>Cancel</button>
                  <Busy label={busy} />
                </div>
              </div>
            )}
            {step === 'propose' && <Err>{err}</Err>}
          </>
        )}
        {p && (
          <>
            <p className="lead"><b>{wired ? 'Check this method, then send it to the instrument below. Nothing is injected until you say so.' : 'Run this on the HPLC, changing nothing else, then upload the exported trace below.'}</b></p>
            <div className="grid g48">
              <GradientTable rows={p.gradient} T={p.method.temperature_c} />
              <div className="grid g2">
                <div className="detail"><GradientPlot nodes={p.method.gradient} limits={st.limits} /></div>
                <div className="stack" style={{ gap: 10 }}>
                  {p.rationale && <div><div className="label">why</div><p className="mb0 small">{p.rationale}</p></div>}
                  {p.expectation && <div><div className="label">what the model expects</div><p className="mb0 small">{p.expectation}</p></div>}
                  {p.usage?.propose && <div className="muted" style={{ fontSize: 12 }}>{kTok(p.usage.propose.prompt_tokens)} tokens in, {kTok(p.usage.propose.completion_tokens)} out, {g(p.usage.propose.latency_s, 0)} s{p.usage.propose.calls > 1 ? `, ${p.usage.propose.calls} attempts` : ''}</div>}
                </div>
              </div>
            </div>
            {step === 'upload' && (
              <div className="row mt3">
                <button className="ghost sm" disabled={!!busy} onClick={discard} title="Drops this method without running it. Nothing is recorded and no budget is spent."><Icon name="x" />Discard this method</button>
              </div>
            )}
          </>
        )}
      </section>

      {/* step 2 */}
      {p && (
        <section className={`card step ${step === 'upload' || onInstrument ? 'now' : 'done'}`} aria-labelledby="s2">
          <div className="stephead"><span className="n">Step 2</span><h2 id="s2">{wired || onInstrument ? 'Run it on the instrument' : 'Upload the chromatogram'}</h2>
            <span className="state">{p.trace ? <Tag kind="pass"><Icon name="check" size={11} />{p.original_name}</Tag> : onInstrument ? <Tag kind="info">on the instrument</Tag> : <Tag>waiting for the trace</Tag>}</span></div>
          {!p.trace && (wired || onInstrument) && <InstrumentRun st={st} reload={reload} setTab={setTab} />}
          {!p.trace && wired && !onInstrument && <p className="muted small mt3 mb0">Or run it yourself and give the app the export:</p>}
          {!onInstrument && <div className={`drop ${over ? 'over' : ''} ${p.trace || wired ? 'small' : ''}`} role="button" tabIndex={0}
               onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') fileRef.current.click() }}
               onDragOver={(e) => { e.preventDefault(); setOver(true) }} onDragLeave={() => setOver(false)}
               onDrop={(e) => { e.preventDefault(); setOver(false); onFiles([...e.dataTransfer.files]) }}
               onClick={() => fileRef.current.click()}>
            <input ref={fileRef} type="file" style={{ display: 'none' }} accept=".txt,.TXT,.csv,.CSV,.asc,.dat,.tsv" onChange={(e) => { onFiles([...e.target.files]); e.target.value = '' }} />
            <Icon name="upload" size={p.trace ? 16 : 22} />
            <div className="big">{p.trace ? 'Drop a different file to replace it' : 'Drop the exported ASCII file here, or click to choose'}</div>
            {!p.trace && !wired && <div className="muted">Time in the first column, signal in the second; any header is fine. The file is copied into the campaign folder and kept as it is. No peak picking is run on it: the model reads the file itself.</div>}
          </div>}
          {sent && (
            <p className="muted mt2 mb0">{trace.lines} lines, about {kTok(trace.tokens_est)} tokens. {sent.mode === 'verbatim'
              ? 'It fits the per-trace allowance, so the model is sent the file as written.'
              : `That is over the per-trace allowance, so the model is sent it thinned: each line the mean of ${sent.block} samples, ${sent.rows} lines.`}</p>
          )}
          {step === 'upload' && <div className="row mt2"><Busy label={busy} /><Err>{err}</Err></div>}
        </section>
      )}

      {/* step 3 */}
      {p?.trace && (
        <section className={`card step ${step === 'read' ? 'now' : 'done'}`} aria-labelledby="s3">
          <div className="stephead"><span className="n">Step 3</span><h2 id="s3">The model reads the trace</h2>
            <span className="state row" style={{ gap: 8 }}>
              {reading && <Tag kind="pass">read</Tag>}
              {p.read_skipped && <Tag>no reading</Tag>}
              {(reading || p.read_skipped) && canAsk && <button className="sm ghost" disabled={!!busy} onClick={doRead}><Icon name="refresh" />read again</button>}
            </span>
          </div>
          {step === 'read' && (
            <>
              <p className="lead">The export of run {p.run}{best ? ` and the export of run ${best}, the best so far,` : ''} {best ? 'go' : 'goes'} to the model in full. It says what it sees{best ? ' and which run is the better separation' : ''}. This usually takes half a minute to two minutes.</p>
              <div className="row">
                {busy ? <Busy label={busy} /> : <>
                  <button className="primary" disabled={!canAsk} onClick={doRead}><Icon name="flask" />Have the model read it</button>
                  <button onClick={() => run('skipping', () => post('/api/read/skip').then(reload)).catch(() => {})}>Record without the model’s reading</button>
                </>}
              </div>
              <Err>{err}</Err>
            </>
          )}
          {trace && (
            <div className="mt3">
              <Chromatogram data={trace} reading={reading} title={<b className="mono">run {p.run}</b>} />
              {reading && <><div className="mt2"><Legend reading={reading} /></div><ReadingSummary r={reading} /></>}
            </div>
          )}
          {bestTrace && bestRun && (
            <div className="mt4">
              <Chromatogram data={bestTrace} reading={bestRun.reading} height={240}
                            title={<span><b className="mono">run {best}</b> <Tag kind="rec">best so far</Tag> <span className="muted">{bestRun.describe}</span></span>} />
            </div>
          )}
        </section>
      )}

      {/* step 4 */}
      {p && step === 'check' && (
        <section className="card step now" aria-labelledby="s4">
          <div className="stephead"><span className="n">Step 4</span><h2 id="s4">Check the reading and record</h2></div>
          {!best && <p className="lead">This is the first run, so it becomes the best so far by default. Check that the marks sit on the peaks you see; if the reading is wrong, say so in the note and the model will read it next time.</p>}
          {best && reading && (
            <>
              <p className="lead">The model says run {p.run} is <b>{VERDICT_WORD[reading.verdict]}</b>{reading.verdict === 'tie' ? ' from' : reading.verdict === 'better' ? ' than' : ' as'} run {best} <span className="muted">(confidence {g(reading.confidence, 2)})</span>. {reading.reason}</p>
              <p className="muted">Look at both traces above. What is recorded is your decision, and it decides which run the model builds on.</p>
            </>
          )}
          {best && !reading && <p className="lead">There is no reading from the model for this run. Compare the two traces above and say which is the better separation.</p>}
          {best && (
            <div className="field">
              <label>Run {p.run} against run {best}</label>
              <div className="row">
                <Segmented label="verdict" value={final} onChange={setVerdict}
                           options={[{ value: 'better', label: `run ${p.run} is better` }, { value: 'tie', label: 'no difference' }, { value: 'worse', label: `run ${best} stays the best` }]} />
                {overruled && <Tag kind="watch">you are overruling the model</Tag>}
              </div>
            </div>
          )}
          <div className="field mt3">
            <label htmlFor="note">Note for the record and for the model (optional)</label>
            <textarea id="note" rows={2} value={note} onChange={(e) => setNote(e.target.value)}
                      placeholder="e.g. the peak at 1.2 min is the solvent front; pressure reached 380 bar; the reading missed the shoulder at 7.4 min" />
          </div>
          <div className="row mt3">
            <button className="primary lg" disabled={!!busy || (best && !final)} onClick={record}><Icon name="check" />Record run {p.run}</button>
            <button className="ghost" disabled={!!busy} onClick={discard} title="Drops this run. The uploaded file is moved to traces/discarded, not deleted."><Icon name="x" />Discard this run</button>
            <Busy label={busy} />
          </div>
          <Err>{err}</Err>
        </section>
      )}

      <section className="card flat">
        <div className="row between">
          <span className="row" style={{ gap: 12 }}><span className="label">Budget</span><Meter b={b} /><span className="small">{b.reason}</span></span>
          <span className="muted">{kTok(c.usage.prompt_tokens + c.usage.completion_tokens)} tokens in {c.usage.calls} model {c.usage.calls === 1 ? 'call' : 'calls'}</span>
        </div>
        {!b.finished && !b.exhausted && (
          <Disclose summary="Finish this campaign early, or extend it…">
            <BudgetActions b={b} reload={reload} show={{ extend: true, finish: true }} post={post} run={run} busy={busy} err={err} />
          </Disclose>
        )}
      </section>
    </main>
  )
}
