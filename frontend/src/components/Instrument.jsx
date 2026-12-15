import React, { useEffect, useRef, useState } from 'react'
import { get, post, runJob } from '../api'
import { useAsync, g } from '../hooks'
import Icon from './Icon.jsx'
import { Banner, Busy, Err, Field, Light, Segmented, Tag, Disclose } from './ui.jsx'

const MODE_WORD = { manual: 'by hand', chromeleon: 'Chromeleon', simulated: 'simulated' }
const STATE_WORD = { submitting: 'starting', queued: 'queued', running: 'running', uploading: 'saving data',
                     finished: 'collecting the trace', unknown: 'checking' }
const elapsed = (iso) => (iso ? Math.max(0, (Date.now() - new Date(iso).getTime()) / 60000) : 0)

/* The whole pump programme of one injection: the method's gradient, then the campaign's wash. */
export function ProgramTable({ program, nGradient, T }) {
  return (
    <div className="tablewrap tight">
      <table>
        <thead><tr><th className="l">time (min)</th><th>%B</th><th className="l">part</th></tr></thead>
        <tbody>
          {(program || []).map((n, i) => (
            <tr key={i}><td className="l num">{g(n.time_min)}</td><td className="num">{g(n.pct_b, 1)}</td>
              <td className="l">{i < nGradient ? 'gradient' : 'wash'}</td></tr>
          ))}
          {T != null && <tr><td className="l" colSpan={2}>column temperature</td><td className="l num">{g(T, 1)} °C</td></tr>}
        </tbody>
      </table>
    </div>
  )
}

/* Step 2 of the Run tab when an instrument is connected: approve the injection, then watch it. */
export function InstrumentRun({ st, reload, setTab }) {
  const { busy, err, run } = useAsync()
  const [armed, setArmed] = useState(false)
  const [looked, setLooked] = useState(false)
  const [stopping, setStopping] = useState(false)
  const [leaving, setLeaving] = useState(false)
  const [, tick] = useState(0)
  const p = st.pending, inst = st.instrument
  const block = p.instrument
  const live = p.step === 'running'
  const polling = useRef(false)

  useEffect(() => { setArmed(false); setLooked(false); setStopping(false); setLeaving(false) }, [p.run, block?.state])
  useEffect(() => {
    if (!live) return undefined
    const ask = () => {
      if (polling.current) return
      polling.current = true
      post('/api/instrument/poll').then(reload).catch(() => {}).finally(() => { polling.current = false })
    }
    const every = inst.mode === 'simulated' ? 2000 : 15000
    const a = setInterval(ask, every), b = setInterval(() => tick((x) => x + 1), 1000)
    ask()
    return () => { clearInterval(a); clearInterval(b) }
  }, [live, inst.mode])   // eslint-disable-line

  const inject = () => run('sending the method to the instrument',
    (prog) => runJob('/api/instrument/submit', { run: p.run, approved: true, confirm_unknown: looked }, prog).then(reload)).catch(() => reload())
  const stop = () => run('stopping the run', () => post('/api/instrument/abort').then(reload)).catch(() => reload())
  const detach = () => run('letting go of the run', () => post('/api/instrument/detach').then(reload)).catch(() => reload())

  const total = p.program ? p.program[p.program.length - 1].time_min : null
  const nGradient = p.method.gradient.length

  if (live) {
    const min = block.state === 'running' ? elapsed(block.running_since || block.started_at) : 0
    return (
      <div className="detail">
        <div className="row between">
          <span className="row" style={{ gap: 10 }}>
            <Light v={block.poll_error || block.collect_error ? 'WATCH' : 'PASS'}>{STATE_WORD[block.state] || block.state}</Light>
            <span className="mono small">{block.sequence_name}</span>
          </span>
          <span className="muted small">{inst.name} · programme {g(total)} min{block.checked_at ? ` · asked ${String(block.checked_at).slice(11, 19)}` : ''}</span>
        </div>
        {block.state === 'running' && total > 0 && inst.mode !== 'simulated' && (
          <p className="small mb0 mt2">About <b className="mono">{g(Math.min(min, total), 1)}</b> of <b className="mono">{g(total)}</b> min since the run was started. The trace is collected when the data system reports the injection finished.</p>
        )}
        {block.state === 'queued' && <p className="small mb0 mt2">The data system has the sequence and is preparing the injection: equilibration and the ready check come before time zero.</p>}
        {block.online && Object.keys(block.online).length > 0 && (
          <dl className="kv mt2">{Object.entries(block.online).map(([k, v]) => <React.Fragment key={k}><dt>{k}</dt><dd>{v == null ? '—' : String(v)}</dd></React.Fragment>)}</dl>
        )}
        {(block.messages || []).slice(-3).map((m, i) => <div className="histline" key={i}><b>{m.level}</b> {m.device ? `${m.device}: ` : ''}{m.message}</div>)}
        {block.poll_error && <Banner kind="WATCH" eyebrow="no answer" title="The data system could not be asked about the run" className="mt2"><p>{block.poll_error}</p><p className="muted mt2">The run itself is not affected. The app keeps asking.</p></Banner>}
        {block.collect_error && <Banner kind="WATCH" eyebrow="trace" title="The run finished, but its trace could not be collected yet" className="mt2"><p>{block.collect_error}</p><p className="muted mt2">Fix the setting on the Setup tab and the app collects it on the next try, or stop watching and upload the export yourself.</p></Banner>}
        <div className="row mt3">
          {!stopping && !leaving && <>
            <button className="ghost sm" disabled={!!busy || !block.sequence_url} onClick={() => setStopping(true)}><Icon name="x" />{block.state === 'finished' ? 'Stop waiting for this trace…' : 'Stop this run…'}</button>
            {(block.poll_error || block.collect_error || block.state === 'unknown' || err) && <button className="ghost sm" disabled={!!busy} onClick={() => setLeaving(true)}>Stop watching, leave the instrument alone…</button>}
          </>}
          {stopping && <>
            <button className="sm" disabled={!!busy} onClick={stop}>{block.state === 'finished' ? 'Stop waiting now' : 'Stop the run on the instrument now'}</button>
            <button className="ghost sm" onClick={() => setStopping(false)}>{block.state === 'finished' ? 'Keep waiting' : 'Keep it running'}</button>
            <span className="muted small">{block.state === 'finished' ? 'The run has ended. The method stays here and you can upload its export yourself.' : 'Stops the pump programme and data acquisition for this sequence only. The method stays here.'}</span>
          </>}
          {leaving && <>
            <button className="sm" disabled={!!busy} onClick={detach}>Stop watching now</button>
            <button className="ghost sm" onClick={() => setLeaving(false)}>Keep watching</button>
            <span className="muted small">Nothing is sent to the instrument: a run that is on there carries on. Use this when the data system cannot be reached, then upload the export yourself.</span>
          </>}
          <Busy label={busy} />
        </div>
        <Err>{err}</Err>
      </div>
    )
  }

  const ended = block && ['failed', 'cancelled', 'unknown', 'detached'].includes(block.state)
  const unsure = block && ['unknown', 'detached'].includes(block.state)
  return (
    <div className="detail">
      {ended && (
        <Banner kind={unsure ? 'HALT' : 'WATCH'} eyebrow={block.state === 'detached' ? 'not watched' : unsure ? 'not known' : block.state === 'cancelled' ? 'stopped' : 'did not run'}
                title={block.state === 'detached' ? 'The app stopped watching the last attempt' : unsure ? 'It is not known whether the last attempt started' : block.state === 'cancelled' ? 'The last attempt was stopped' : 'The last attempt did not finish'} className="mb4">
          <p>{block.error}</p>
          {unsure && (
            <label className="row mt2" style={{ gap: 8 }}>
              <input type="checkbox" checked={looked} onChange={(e) => setLooked(e.target.checked)} />
              <span>I looked at the instrument’s queue in Chromeleon: sequence <b className="mono">{block.sequence_name}</b> is not queued and is not running.</span>
            </label>
          )}
        </Banner>
      )}
      {!inst.ready && (
        <Banner kind="WATCH" eyebrow="instrument" title="The instrument is not fully set up">
          <p>Still needed: {inst.missing.join(', ')}. <button className="sm ghost" onClick={() => setTab('Setup')}>Open Setup</button></p>
          <p className="muted mt2">Until then, run the method yourself and upload the export below.</p>
        </Banner>
      )}
      {inst.ready && (
        <>
          <div className="grid g2">
            <ProgramTable program={p.program} nGradient={nGradient} T={p.method.temperature_c} />
            <dl>
              <dt>instrument</dt><dd>{inst.name} <Tag kind={inst.mode === 'simulated' ? 'watch' : 'info'}>{MODE_WORD[inst.mode]}</Tag></dd>
              <dt>injection</dt><dd>{inst.injection_volume != null ? `${g(inst.injection_volume)} µL` : 'the template’s volume'}{inst.position ? ` from ${inst.position}` : ''}</dd>
              <dt>template</dt><dd className="mono small" style={{ wordBreak: 'break-all' }}>{inst.template_method || '—'}</dd>
              <dt>changed</dt><dd>%B over time and the column temperature. Flow, pressure limits, equilibration and the detector stay as the template has them.</dd>
            </dl>
          </div>
          <div className="row mt3">
            {!armed && <button className="primary" disabled={!!busy || (unsure && !looked)} onClick={() => setArmed(true)}><Icon name="flask" />Send run {p.run} to the instrument…</button>}
            {armed && <>
              <button className="primary lg" disabled={!!busy} onClick={inject}><Icon name="check" />Inject run {p.run} now</button>
              <button className="ghost" disabled={!!busy} onClick={() => setArmed(false)}>Not yet</button>
              {!busy && <span className="muted small">The vial is in place and the column is the one this campaign describes. The data system runs its own ready check before it starts.</span>}
            </>}
            <Busy label={busy} />
          </div>
        </>
      )}
      <Err>{err}</Err>
    </div>
  )
}

/* The Setup tab: how runs reach the instrument. */
export function InstrumentSetup({ st, onSaved }) {
  const { busy, err, run } = useAsync()
  const [d, setD] = useState(null)
  const [v, setV] = useState(null)
  const [why, setWhy] = useState('')
  const [rep, setRep] = useState(null)
  const [found, setFound] = useState(null)
  const load = () => get('/api/instrument').then((r) => { setD(r); setV(r.config) })
  useEffect(() => { load() }, [])
  if (!d || !v) return null

  const same = (a, b) => JSON.stringify(a ?? '') === JSON.stringify(b ?? '')
  const changed = Object.keys(v).filter((k) => !same(v[k], d.config[k]))
  const material = changed.filter((k) => d.material.includes(k))
  const needWhy = material.length > 0 && d.n_runs > 0
  const set = (k) => (e) => setV({ ...v, [k]: e.target.value })
  const num = (k) => (e) => setV({ ...v, [k]: e.target.value === '' ? null : Number(e.target.value) })
  const save = () => run('saving', () => post('/api/instrument/config', { updates: Object.fromEntries(changed.map((k) => [k, v[k]])), reason: why })
    .then(() => { setWhy(''); setRep(null); return Promise.all([load(), onSaved()]) })).catch(() => {})
  const check = () => { setRep(null); run('checking the instrument', (prog) => runJob('/api/instrument/check', {}, prog).then((r) => setRep(r.report))).catch(() => {}) }
  const discover = () => { setFound(null); run('asking Chromeleon', (prog) => runJob('/api/instrument/discover', {}, prog).then((r) => setFound(r.info))).catch(() => {}) }
  const modes = d.modes.filter((m) => m !== 'simulated' || d.demo || d.config.mode === 'simulated')
  const cm = v.mode === 'chromeleon', saved = changed.length === 0
  const lamp = d.view.mode === 'manual' ? { v: '', text: 'runs by hand' } : d.view.ready ? { v: 'PASS', text: `${MODE_WORD[d.view.mode]} · set up` } : { v: 'WATCH', text: 'not fully set up' }

  return (
    <div className="card">
      <div className="cardhead"><h3>The instrument</h3><Light v={lamp.v}>{lamp.text}</Light></div>
      <p className="muted" style={{ marginTop: 0 }}>How a method gets from this page to the HPLC. Whichever is chosen, a method is only injected after you approve that one run on the Run tab, and the file drop stays available.</p>
      <Field label="Runs are made">
        <Segmented label="instrument mode" value={v.mode} onChange={(m) => setV({ ...v, mode: m })}
                   options={modes.map((m) => ({ value: m, label: m === 'manual' ? 'by hand, export uploaded' : m === 'chromeleon' ? 'through Chromeleon' : 'on a simulated instrument' }))} />
      </Field>
      {v.mode === 'simulated' && <Banner kind="WATCH" eyebrow="simulated" title="There is no instrument behind this" className="mt3"><p>Traces are computed from the pump programme with made-up compounds, and each minute of programme takes a second. Use it to learn the screens. Every trace says SIMULATED in its first line.</p></Banner>}

      {cm && (
        <>
          {!d.bridge.found && <Banner kind="WATCH" eyebrow="bridge" title="ChromeleonBridge.exe was not found" className="mt3"><p>{d.bridge.reason}</p></Banner>}
          <dl className="kv wide mt3">
            <dt>bridge</dt><dd><b>{d.bridge.bridge}</b></dd>
            <dt>logon</dt><dd>{d.bridge.user ? <>as <b>{d.bridge.user}</b>{d.bridge.has_password ? '' : ' (no password set)'}</> : 'no user set: works only while Chromeleon’s user management is off'} · set in <b>{d.bridge.env_file}</b>, never stored in the campaign</dd>
          </dl>
          <div className="grid g2 mt3">
            <Field label="Instrument" help="Its name in Chromeleon, or its URL."><input value={v.instrument} onChange={set('instrument')} placeholder="e.g. UltiMate3000_1" /></Field>
            <Field label="Folder for new sequences" help="URL of a folder or data vault. One sequence is created per run."><input value={v.folder} onChange={set('folder')} placeholder="chrom://server/vault/GradientLLM" /></Field>
            <Field label="Template instrument method" help="URL of the method every run is a copy of. It owns flow, pressure limits, equilibration and the detector."><input value={v.template_method} onChange={set('template_method')} placeholder="chrom://server/vault/Templates/Scout.instmeth" /></Field>
            <Field label="Processing method (optional)" help="URL. Copied into each sequence so the run opens with your usual processing."><input value={v.processing_method} onChange={set('processing_method')} /></Field>
            <Field label="%B symbol in the template" help="Press Check: the symbols found in the template are offered."><input value={v.pct_b_path} onChange={set('pct_b_path')} placeholder="e.g. PumpModule.Pump.%B.Value" /></Field>
            <Field label="Oven temperature symbol in the template"><input value={v.temperature_path} onChange={set('temperature_path')} placeholder="e.g. ColumnOven.Temperature.Nominal" /></Field>
            <Field label="Detector channel to read" help="Needed when the method records more than one channel."><input value={v.channel} onChange={set('channel')} placeholder="e.g. UV_VIS_1" /></Field>
            <Field label="Live values to show during a run (optional)" help="Property names, comma separated."><input value={(v.watch || []).join(', ')} onChange={(e) => setV({ ...v, watch: e.target.value.split(',').map((x) => x.trim()).filter(Boolean) })} placeholder="e.g. PumpModule.Pump.Pressure.Value" /></Field>
          </div>
        </>
      )}
      {v.mode !== 'manual' && (
        <div className="grid g3 mt3">
          <Field label="Injection volume" unit="µL" help="Blank keeps the template’s."><input type="number" min={0} step={0.1} value={v.injection_volume ?? ''} onChange={num('injection_volume')} /></Field>
          <Field label="Vial position" help="As the autosampler names it."><input value={v.position} onChange={set('position')} placeholder="e.g. RA1" /></Field>
          <span />
          <Field label="Wash after the gradient" unit="%B" help="Blank for no wash. The same for every run, so it is not part of the method the model proposes."><input type="number" min={0} max={100} step={1} value={v.wash_pct_b ?? ''} onChange={num('wash_pct_b')} /></Field>
          <Field label="Ramp to the wash" unit="min"><input type="number" min={0.1} step={0.1} value={v.wash_ramp_min ?? ''} onChange={num('wash_ramp_min')} /></Field>
          <Field label="Hold at the wash" unit="min"><input type="number" min={0} step={0.5} value={v.wash_hold_min ?? ''} onChange={num('wash_hold_min')} /></Field>
        </div>
      )}
      {needWhy && (
        <Banner kind="WATCH" eyebrow="material change" title={`Changing ${material.join(', ').replaceAll('_', ' ')} after ${d.n_runs} recorded ${d.n_runs === 1 ? 'run' : 'runs'}`} className="mt3">
          <p>These say how the recorded runs were injected. Later runs will not be the same experiment as earlier ones unless this is a correction.</p>
          <input className="mt2" style={{ width: '100%' }} value={why} onChange={(e) => setWhy(e.target.value)} placeholder="reason (goes on the record)" />
        </Banner>
      )}
      <div className="row mt3">
        <button className="primary" disabled={saved || (needWhy && !why.trim()) || !!busy} onClick={save}>Save instrument settings</button>
        {!saved && <button className="ghost" onClick={() => { setV(d.config); setWhy('') }}>Undo changes</button>}
        {d.config.mode !== 'manual' && <button disabled={!saved || !!busy || (d.config.mode === 'chromeleon' && (!d.bridge.found || !d.config.instrument))} onClick={check} title={saved ? '' : 'Save first'}><Icon name="refresh" />Check the instrument</button>}
        {d.config.mode === 'chromeleon' && <button className="ghost" disabled={!saved || !!busy || !d.bridge.found} onClick={discover}>What does Chromeleon have?</button>}
        <Busy label={busy} />
      </div>
      <Err>{err}</Err>

      {found && (
        <div className="detail mt3">
          <div className="label">Chromeleon {found.sdk} · logged on as {found.user || '—'} · {found.bitness}-bit</div>
          <div className="label mt2">instruments</div>
          {(found.instruments || []).map((i, k) => <div className="histline" key={k}><button className="sm ghost" onClick={() => setV({ ...v, instrument: i.name })}>use</button> <b>{i.name}</b> {i.connection}{i.run_state ? ` · ${i.run_state}` : ''} <span className="when">{i.url}</span></div>)}
          <div className="label mt2">data vaults</div>
          {(found.vaults || []).map((x, k) => <div className="histline" key={k}><button className="sm ghost" onClick={() => setV({ ...v, folder: x.url })}>use as folder</button> <b>{x.name}</b> <span className="when">{x.url}</span></div>)}
        </div>
      )}
      {rep && (
        <div className="detail mt3">
          <div className="row between"><span className="label">Check</span><Light v={rep.ok ? 'PASS' : 'WATCH'}>{rep.ok ? 'ready for a run' : 'not ready'}</Light></div>
          {rep.checks.map((c, i) => <div className="histline" key={i}><Tag kind={c.ok ? 'pass' : 'watch'}>{c.ok ? 'ok' : 'no'}</Tag> <b>{c.name}</b> {c.detail}</div>)}
          {['pct_b', 'temperature'].map((k) => {
            const key = k === 'pct_b' ? 'pct_b_path' : 'temperature_path'
            const offer = (rep.candidates[k] || []).filter((x) => x !== v[key])
            return offer.length > 0 && <p className="small mt2 mb0" key={k}>{k === 'pct_b' ? '%B' : 'Temperature'} symbols in the template: {offer.map((x) => <button key={x} className="sm ghost mono" onClick={() => setV({ ...v, [key]: x })}>{x}</button>)}</p>
          })}
          {rep.template?.gradient?.length > 0 && <p className="small mt2 mb0">The template now runs {rep.template.gradient.map((n) => `${g(n.time_min)} min ${n.value}`).join(', ')} at {rep.template.temperature || '—'} and stops at {g(rep.template.stop_min)} min. Each run replaces these and nothing else.</p>}
          {rep.template?.symbols?.length > 0 && <Disclose summary="Every symbol the template sets…"><pre className="pre">{rep.template.symbols.join('\n')}</pre></Disclose>}
        </div>
      )}
    </div>
  )
}
