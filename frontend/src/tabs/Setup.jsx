import React, { useEffect, useState } from 'react'
import { get, post, runJob } from '../api'
import { useAsync, g, kTok } from '../hooks'
import Icon from '../components/Icon.jsx'
import { Banner, Busy, Err, Field, Light, Skeleton } from '../components/ui.jsx'
import { INFO_FIELDS } from './Campaign.jsx'
import { modelLamp } from '../App.jsx'
import { InstrumentSetup } from '../components/Instrument.jsx'
import Benchmark from '../components/Benchmark.jsx'

function Model({ llm, settings, onSaved }) {
  const { busy, err, run } = useAsync()
  const [res, setRes] = useState(null)
  const [s, setS] = useState(settings)
  const dirty = JSON.stringify(s) !== JSON.stringify(settings)
  const lamp = modelLamp(llm)
  return (
    <div className="card">
      <div className="cardhead"><h3>The model</h3><Light v={lamp.v}>{lamp.text}</Light></div>
      {llm.configured && !llm.demo && (
        <dl className="kv wide">
          <dt>deployment</dt><dd><b>{llm.deployment}</b></dd>
          <dt>endpoint</dt><dd><b>{llm.endpoint}</b> ({llm.surface} surface)</dd>
          <dt>settings file</dt><dd><b>{llm.env_file}</b></dd>
        </dl>
      )}
      {!llm.configured && (
        <Banner kind="WATCH" eyebrow="not set up" title="Fill in the settings file">
          <p>{llm.reason}</p>
          <p className="muted mt2">The file needs <code>AZURE_ENDPOINT</code>, <code>AZURE_DEPLOYMENT</code> and <code>AZURE_API_KEY</code>. It is read on every request, so there is nothing to restart. The key never leaves that file: it is not written to a campaign folder and not sent to this page.</p>
        </Banner>
      )}
      {llm.demo && <p className="muted">Started with <code>--demo</code>: a stand-in answers instead of a model. Restart without the flag to use the deployment in <code>{llm.env_file}</code>.</p>}
      <div className="row mt3">
        <button disabled={!!busy || !llm.configured} onClick={() => { setRes(null); run('calling the deployment', (prog) => runJob('/api/llm/check', {}, prog).then(setRes)).catch(() => {}) }}><Icon name="refresh" />Check connection</button>
        <Busy label={busy} />
        {res && <span className="small"><Icon name="check" /> {res.demo ? 'The offline stand-in answered.' : `Answered with a structured reply in ${g(res.latency_s, 1)} s.`}</span>}
      </div>
      <Err>{err}</Err>

      <h4 className="mt6">How this campaign calls it</h4>
      <div className="grid g3">
        <Field label="Tokens per trace" help="An export under this size is sent as written; a longer one is thinned to fit.">
          <input type="number" min={2000} step={1000} value={s.trace_tokens} onChange={(e) => setS({ ...s, trace_tokens: parseInt(e.target.value || '0', 10) })} />
        </Field>
        <Field label="Output tokens" help="The most the model may spend on one answer, its reasoning included. Raise it if an answer comes back empty.">
          <input type="number" min={1024} step={1024} value={s.max_completion_tokens} onChange={(e) => setS({ ...s, max_completion_tokens: parseInt(e.target.value || '0', 10) })} />
        </Field>
        <Field label="Reasoning effort" help="Not every deployment accepts this; leave it on the default if a request is refused.">
          <select value={s.reasoning_effort} onChange={(e) => setS({ ...s, reasoning_effort: e.target.value })}>
            {['', 'low', 'medium', 'high'].map((x) => <option key={x} value={x}>{x || 'the deployment’s default'}</option>)}
          </select>
        </Field>
      </div>
      <div className="row mt3">
        <button className="primary" disabled={!dirty || !!busy} onClick={() => run('saving', () => post('/api/setup/settings', { settings: s }).then(onSaved)).catch(() => {})}>Save model settings</button>
      </div>
    </div>
  )
}

function Facts({ d, onSaved }) {
  const { busy, err, run } = useAsync()
  const fields = [...INFO_FIELDS.filter(([k]) => k !== 'name'), ['fixed_method', 'Fixed parts of the method', '']]
  const [v, setV] = useState(d.info)
  const [why, setWhy] = useState('')
  useEffect(() => { setV(d.info) }, [d.info])
  const changed = Object.keys(v).filter((k) => (v[k] || '').trim() !== (d.info[k] || '').trim())
  const material = changed.filter((k) => d.material.includes(k))
  const needWhy = material.length > 0 && d.n_runs > 0
  return (
    <div className="card">
      <div className="cardhead"><h3>What the model is told about the campaign</h3><Busy label={busy} /></div>
      <p className="muted" style={{ marginTop: 0 }}>Sent word for word with every request. The notes are yours to keep adding to: a system peak you have identified, a pressure limit, what matters most.</p>
      <Field label="Notes for the model">
        <textarea rows={6} value={v.notes || ''} onChange={(e) => setV({ ...v, notes: e.target.value })} />
      </Field>
      <div className="grid g2 mt3">
        {fields.map(([k, label, ph]) => (
          <Field key={k} label={label}><input value={v[k] || ''} placeholder={ph} onChange={(e) => setV({ ...v, [k]: e.target.value })} /></Field>
        ))}
      </div>
      {needWhy && (
        <Banner kind="WATCH" eyebrow="material change" title={`Changing ${material.join(', ').replaceAll('_', ' ')} after ${d.n_runs} recorded ${d.n_runs === 1 ? 'run' : 'runs'}`} className="mt3">
          <p>These say what the recorded runs are measurements of. If the sample, the column or the mobile phase really changed, the earlier runs are a different experiment and a new campaign is usually the honest choice. If you are correcting a description, say so.</p>
          <input className="mt2" style={{ width: '100%' }} value={why} onChange={(e) => setWhy(e.target.value)} placeholder="reason (goes on the record)" />
        </Banner>
      )}
      <div className="row mt3">
        <button className="primary" disabled={!changed.length || (needWhy && !why.trim()) || !!busy}
                onClick={() => run('saving', () => post('/api/setup/info', { updates: Object.fromEntries(changed.map((k) => [k, v[k]])), reason: why }).then(() => { setWhy(''); return onSaved() })).catch(() => {})}>Save</button>
        {changed.length > 0 && <button className="ghost" onClick={() => { setV(d.info); setWhy('') }}>Undo changes</button>}
      </div>
      <Err>{err}</Err>
    </div>
  )
}

export default function Setup({ st, reload }) {
  const [d, setD] = useState(null)
  const load = () => get('/api/setup').then(setD)
  useEffect(() => { load() }, [])
  if (!d) return <main><Skeleton rows={5} /></main>
  const saved = () => Promise.all([load(), reload()])
  return (
    <main>
      <div className="pagehead">
        <div><h1>Setup</h1><p className="sub mb0">{d.info.name} · created {String(d.created_at).slice(0, 10)} · <span className="mono" style={{ fontSize: 12 }}>{d.folder}</span></p></div>
      </div>
      <Model llm={st.llm} settings={d.settings} onSaved={saved} />
      <Benchmark llm={st.llm} campaign={d.folder} dep={`${st.llm?.deployment}|${JSON.stringify(d.settings)}`} onDone={saved} />
      <InstrumentSetup st={st} onSaved={saved} />
      <Facts d={d} onSaved={saved} />
      <div className="card">
        <div className="cardhead"><h3>Limits on the method</h3><span className="muted"><Icon name="lock" /> fixed when the campaign was created</span></div>
        <pre className="pre">{d.limits_text}</pre>
        <p className="muted mb0">This is the wording the model reads. A proposal outside these limits is sent back to it with the reason and is never shown as a method to run. To work inside different limits, start a new campaign.</p>
      </div>
      <div className="card flat">
        <div className="label">Campaign events</div>
        {d.history.map((h, i) => <div className="histline" key={i}><span className="when">{String(h.when).slice(0, 16).replace('T', ' ')}</span> <b>{h.event}</b> {h.detail}</div>)}
        <p className="muted mb0 mt2">Tokens per trace {kTok(d.settings.trace_tokens)} · the system prompt is on the Conversation tab.</p>
      </div>
    </main>
  )
}
