import React, { useCallback, useEffect, useState } from 'react'
import { get, post } from '../api'
import { useAsync, kTok } from '../hooks'
import Icon from '../components/Icon.jsx'
import { Banner, Busy, Err, Tag, Field } from '../components/ui.jsx'

export const INFO_FIELDS = [
  ['name', 'Campaign name', 'e.g. Oligolactide, C18, October'],
  ['sample', 'Sample', 'what is in the vial, concentration, solvent'],
  ['column', 'Column', 'chemistry, length × i.d., particle size'],
  ['mobile_phase_a', 'Mobile phase A', 'e.g. water + 0.1 % formic acid'],
  ['mobile_phase_b', 'Mobile phase B', 'e.g. acetonitrile + 0.1 % formic acid'],
  ['flow_rate', 'Flow rate', 'e.g. 0.4 mL/min'],
  ['detector', 'Detector', 'e.g. DAD at 220 nm'],
  ['instrument', 'Instrument', 'make and model; dwell volume if you know it'],
]
const fmtDate = (s) => (s ? String(s).slice(0, 10) : '')

function CampaignCard({ c, onOpen, onReveal, onArchive }) {
  return (
    <div className="card">
      <div className="cardhead">
        <h3>{c.name}</h3>
        <span className="muted">{fmtDate(c.created_at)}</span>
      </div>
      <p className="muted" style={{ marginTop: 0 }}>{[c.sample, c.column].filter(Boolean).join(' · ') || 'no sample or column stated'}</p>
      <div className="row mb4" style={{ gap: 8 }}>
        <Tag>{c.n_runs} of {c.budget} runs</Tag>
        {c.best && <Tag kind="rec" title={c.best_method}>best: run {c.best}{c.best_n_peaks != null ? `, ${c.best_n_peaks} peaks` : ''}</Tag>}
        {c.in_flight && <Tag kind="info">a run is in flight</Tag>}
        {c.finished && <Tag kind="pass">closed</Tag>}
        {c.archived && <Tag>archived</Tag>}
        <Tag title="tokens sent to and received from the model">{kTok(c.usage.prompt_tokens + c.usage.completion_tokens)} tokens</Tag>
      </div>
      <div className="row">
        <button className="primary" onClick={onOpen}>Open</button>
        <button className="ghost" onClick={onReveal}><Icon name="external" />Reveal folder</button>
        <button className="ghost" onClick={onArchive} title="Hides it from this list. Nothing is moved or deleted.">{c.archived ? 'Restore' : 'Archive'}</button>
      </div>
    </div>
  )
}

function Browser({ browse, go, onOpenCampaign, choosing, onChoose, busy }) {
  if (!browse) return null
  return (
    <div className="card">
      <div className="cardhead">
        <h3>{choosing ? 'Where should the campaign folder be created?' : 'Choose a folder'}</h3>
        <Busy label={busy} />
      </div>
      <div className="path"><Icon name="folder" /><b>{browse.path}</b></div>
      <div className="row mt3 mb2">
        <button onClick={() => go(browse.parent)}><Icon name="up" />Up one level</button>
        {browse.is_campaign && <button className="primary" onClick={() => onOpenCampaign(browse.path)}>Open this campaign</button>}
        {choosing && !browse.is_campaign && (
          <button className="primary" onClick={() => onChoose(browse.path)}><Icon name="check" />Create the campaign inside this folder</button>
        )}
        {choosing && browse.is_campaign && <span className="muted">This folder is already a campaign. Step up, or into another folder.</span>}
      </div>
      <div className="folders" role="list" aria-label="sub-folders">
        {browse.entries.map((e) => (
          <button key={e.path} role="listitem" className={e.campaign ? 'camp' : ''} onClick={() => go(e.path)}
                  aria-label={e.campaign ? `${e.name}, a campaign folder` : e.name}>
            <Icon name={e.campaign ? 'campaign' : 'folder'} /><span>{e.name}</span>
            {e.campaign && <Tag kind="info">campaign</Tag>}
          </button>
        ))}
        {!browse.entries.length && <span className="muted" style={{ padding: 8 }}>no sub-folders here</span>}
      </div>
    </div>
  )
}

/* ── the new-campaign wizard ─────────────────────────────────────────── */
const STEPS = ['Folder', 'Campaign', 'What you know', 'Limits', 'Plan', 'Review']
const RANGES = [
  ['start_b', 'Starting %B', '%B', 'Where the gradient may begin. Keep the lower end at what the column tolerates (many C18 phases collapse below 2 to 5 % organic).'],
  ['end_b', 'Final %B', '%B', 'Where the gradient may end. Cap it if a buffer precipitates at high organic.'],
  ['duration_min', 'Gradient length', 'min', 'The time of the last node. Wash and re-equilibration come after it and are yours.'],
  ['temperature_c', 'Column temperature', '°C', 'Set both ends to the same value if the oven is fixed or there is none.'],
]

function Wizard({ opts, folder, onPickFolder, onCreate, busy, err }) {
  const [step, setStep] = useState(folder ? 1 : 0)
  const [info, setInfo] = useState({ ...Object.fromEntries(INFO_FIELDS.map(([k]) => [k, ''])), fixed_method: '', notes: '' })
  const [limits, setLimits] = useState(opts.limits)
  const [budget, setBudget] = useState(opts.budget)
  const [settings, setSettings] = useState(opts.settings)
  useEffect(() => { if (folder && step === 0) setStep(1) }, [folder])   // eslint-disable-line

  const setRange = (k, i, v) => setLimits({ ...limits, [k]: limits[k].map((x, j) => (j === i ? (v === '' ? '' : parseFloat(v)) : x)) })
  const limErr = {}
  RANGES.forEach(([k, label]) => {
    const [lo, hi] = limits[k]
    if (lo === '' || hi === '' || Number.isNaN(lo) || Number.isNaN(hi)) limErr[k] = 'both ends are needed'
    else if (lo > hi) limErr[k] = 'the lower end is above the upper end'
  })
  if (!limErr.start_b && (limits.start_b[0] < 0 || limits.end_b[1] > 100)) limErr.end_b = '%B must lie between 0 and 100'
  if (!limErr.duration_min && limits.duration_min[0] <= 0) limErr.duration_min = 'the shortest gradient must be longer than 0 min'
  const okStep = [!!folder, !!info.name.trim(), true, Object.keys(limErr).length === 0 && limits.max_segments >= 1,
                  budget >= 1 && settings.trace_tokens >= 2000, true]
  const canCreate = okStep.every(Boolean)
  const hours = (budget * ((+limits.duration_min[0] + +limits.duration_min[1]) / 2 + 8)) / 60
  const rng = (k, u) => (limits[k][0] === limits[k][1] ? `${limits[k][0]} ${u}` : `${limits[k][0]}–${limits[k][1]} ${u}`)

  return (
    <div className="card" id="new-campaign">
      <div className="cardhead"><h2 style={{ margin: 0 }}>New campaign</h2><Busy label={busy} /></div>
      <div className="wizard">
        <aside className="wrail">
          <ol className="wsteps" aria-label="steps">
            {STEPS.map((s, i) => {
              const done = i < step && okStep[i], bad = i < step && !okStep[i]
              return (
                <li key={s}>
                  <button type="button" aria-current={step === i ? 'step' : undefined} className={done ? 'ok' : bad ? 'bad' : ''} onClick={() => setStep(i)}>
                    <span className="dot">{done ? <Icon name="check" size={12} /> : bad ? '!' : i + 1}</span>{s}
                  </button>
                </li>
              )
            })}
          </ol>
          <div className="summary" aria-label="what will be created">
            <dl>
              <dt>folder</dt><dd style={{ wordBreak: 'break-all' }}>{folder || '—'}</dd>
              <dt>name</dt><dd>{info.name || '—'}</dd>
              <dt>limits</dt><dd>{rng('start_b', '')}→{rng('end_b', '%B')}, {rng('duration_min', 'min')}, {rng('temperature_c', '°C')}</dd>
              <dt>gradient</dt><dd>up to {limits.max_segments} {limits.max_segments === 1 ? 'segment' : 'segments'}</dd>
              <dt>plan</dt><dd>{budget} methods</dd>
            </dl>
          </div>
        </aside>

        <div>
          {step === 0 && (
            <div>
              <h3>Where the campaign lives</h3>
              <p className="muted">A campaign is a folder you choose the location of. The record, every uploaded trace and every exchange with the model live inside it as plain text, so it can be copied to another machine and opened intact. The campaign folder is created <b>inside</b> the folder you pick, named after the campaign.</p>
              {folder ? <div className="path"><Icon name="check" /><span>will be created inside <b>{folder}</b></span></div>
                      : <div className="path"><Icon name="folder" /><span>no folder chosen yet</span></div>}
              <div className="row mt3">
                <button className={folder ? '' : 'primary'} onClick={onPickFolder}><Icon name="folder" />{folder ? 'Choose a different folder…' : 'Choose a folder…'}</button>
              </div>
            </div>
          )}

          {step === 1 && (
            <div>
              <h3>What this campaign is</h3>
              <p className="muted">The model has never seen your bench. Everything here is sent to it with every request, word for word, and it is all it knows about the chemistry: the more exact, the better its first method. These facts say what the runs are measurements <i>of</i>, so changing one after runs are recorded needs a reason.</p>
              <div className="grid g2">
                {INFO_FIELDS.map(([k, label, ph]) => (
                  <Field key={k} label={label} help={k === 'name' ? 'names the folder' : ''}>
                    <input value={info[k]} placeholder={ph} onChange={(e) => setInfo({ ...info, [k]: e.target.value })} />
                  </Field>
                ))}
              </div>
              <Field label="Fixed parts of the method" className="mt3" help="Whatever you run around the gradient and do not want changed. The model is told it is fixed.">
                <input value={info.fixed_method} placeholder="e.g. 2 µL injection; after the gradient 3 min at 95 %B, then 5 min re-equilibration" onChange={(e) => setInfo({ ...info, fixed_method: e.target.value })} />
              </Field>
            </div>
          )}

          {step === 2 && (
            <div>
              <h3>What you know and what you want</h3>
              <p className="muted">In your own words. The model is told to trust this over its own guesses. You can add to it at any time on the Setup tab, and each run takes its own note as well.</p>
              <Field label="Notes for the model">
                <textarea rows={8} value={info.notes} onChange={(e) => setInfo({ ...info, notes: e.target.value })}
                          placeholder={'e.g.\nAbout 20 oligomers expected, a homologous series; the late ones are the hard part.\nThe peak near 1.1 min is the injection solvent, not sample.\nBackpressure limit 400 bar.\nI care most about the region the last scouting run left as one hump.'} />
              </Field>
              <Banner kind="INFO" eyebrow="how the objective is stated" title="The model is asked to maximise separation">
                <p>More components as their own peaks first, then deeper valleys between neighbours, fewer unresolved regions, sharper peaks, and only then a shorter run. There is no score: the model reads each export itself and you confirm each verdict.</p>
              </Banner>
            </div>
          )}

          {step === 3 && (
            <div>
              <h3>Limits on the method</h3>
              <p className="muted">The box the model works inside. A proposal outside it is never shown to you as a method to run; it goes back to the model with the reason. The limits are fixed when the campaign is created.</p>
              <div className="grid g2">
                {RANGES.map(([k, label, unit, help]) => (
                  <div className="ctrl" key={k}>
                    <div className="top"><label>{label}</label><span className="delta">{unit}</span></div>
                    <div className="inputrow">
                      <input type="number" aria-label={`${label} lower limit`} value={limits[k][0]} onChange={(e) => setRange(k, 0, e.target.value)} />
                      <span className="unit">to</span>
                      <input type="number" aria-label={`${label} upper limit`} value={limits[k][1]} onChange={(e) => setRange(k, 1, e.target.value)} />
                      <span className="unit">{unit}</span>
                    </div>
                    <div className="help muted" style={{ fontSize: 12.5 }}>{help}</div>
                    <Err>{limErr[k]}</Err>
                  </div>
                ))}
              </div>
              <div className="ctrl mt3">
                <div className="top"><label htmlFor="segs">Gradient segments</label><span className="delta">up to</span></div>
                <div className="inputrow">
                  <input id="segs" type="number" min={1} max={6} step={1} value={limits.max_segments} onChange={(e) => setLimits({ ...limits, max_segments: parseInt(e.target.value || '1', 10) })} />
                  <span className="unit">linear {limits.max_segments === 1 ? 'segment' : 'segments'}</span>
                </div>
                <div className="help muted" style={{ fontSize: 12.5 }}>1 is a plain ramp. More lets the model hold, step, or run a shallow stretch through a crowded region and a steep one through an empty one. %B may hold or rise along the gradient, never fall.</div>
              </div>
              <p className="muted mt3 mb0">Values are keyed in steps of {limits.step_b} %B, {limits.step_time} min and {limits.step_temp} °C.</p>
            </div>
          )}

          {step === 4 && (
            <div>
              <h3>The plan</h3>
              <div className="grid g2">
                <div className="ctrl">
                  <div className="top"><label htmlFor="budget">Run budget</label></div>
                  <div className="inputrow"><input id="budget" type="number" min={1} step={1} value={budget} onChange={(e) => setBudget(parseInt(e.target.value || '0', 10))} /><span className="unit">methods</span></div>
                  <div className="help muted" style={{ fontSize: 12.5 }}>The model is told how many are left and plans around it: it explores while the budget is large and refines as it runs down. About {hours.toFixed(0)} h of instrument time if each run takes its gradient plus 8 min. It can be extended later, with a reason.</div>
                </div>
                <div className="ctrl">
                  <div className="top"><label htmlFor="ttok">Tokens per trace</label></div>
                  <div className="inputrow"><input id="ttok" type="number" min={2000} step={1000} value={settings.trace_tokens} onChange={(e) => setSettings({ ...settings, trace_tokens: parseInt(e.target.value || '0', 10) })} /><span className="unit">tokens</span></div>
                  <div className="help muted" style={{ fontSize: 12.5 }}>An export under this size goes to the model exactly as written, which reads best. A longer one is thinned by averaging neighbouring samples until it fits. A 20 min run at 2.5 Hz is about 30 k tokens; a request carries at most two traces.</div>
                </div>
                <div className="ctrl">
                  <div className="top"><label htmlFor="effort">Reasoning effort</label></div>
                  <select id="effort" value={settings.reasoning_effort} onChange={(e) => setSettings({ ...settings, reasoning_effort: e.target.value })}>
                    {opts.efforts.map((x) => <option key={x} value={x}>{x || 'the deployment’s default'}</option>)}
                  </select>
                  <div className="help muted" style={{ fontSize: 12.5 }}>Leave it on the default unless your deployment needs it stated. Not every deployment accepts this setting.</div>
                </div>
              </div>
            </div>
          )}

          {step === 5 && (
            <div>
              <h3>Review</h3>
              <div className="detail">
                <dl>
                  <dt>folder</dt><dd className="mono" style={{ wordBreak: 'break-all' }}>{folder || '—'}</dd>
                  {INFO_FIELDS.map(([k, label]) => <React.Fragment key={k}><dt>{label}</dt><dd>{info[k] || <span className="muted">not stated</span>}</dd></React.Fragment>)}
                  <dt>fixed parts</dt><dd>{info.fixed_method || <span className="muted">not stated</span>}</dd>
                  <dt>notes</dt><dd style={{ whiteSpace: 'pre-wrap' }}>{info.notes || <span className="muted">none</span>}</dd>
                  <dt>limits</dt><dd>start {rng('start_b', '%B')}, final {rng('end_b', '%B')}, {rng('duration_min', 'min')}, {rng('temperature_c', '°C')}, up to {limits.max_segments} {limits.max_segments === 1 ? 'segment' : 'segments'}</dd>
                  <dt>plan</dt><dd>{budget} methods · up to {kTok(settings.trace_tokens)} tokens per trace · reasoning effort {settings.reasoning_effort || 'default'}</dd>
                </dl>
              </div>
              {!canCreate && <Banner kind="WATCH" eyebrow="not ready" title="Some steps need attention" className="mt3"><p>{STEPS.filter((_, i) => !okStep[i]).join(', ')}.</p></Banner>}
              <Err>{err}</Err>
            </div>
          )}

          <div className="wfoot">
            <button disabled={step === 0} onClick={() => setStep(step - 1)}>Back</button>
            {step < STEPS.length - 1
              ? <button className="primary" onClick={() => setStep(step + 1)}>Continue<Icon name="chev" /></button>
              : <button className="primary lg" disabled={!canCreate || !!busy} onClick={() => onCreate({ parent_dir: folder, info, limits, settings, budget })}><Icon name="flask" />Create campaign</button>}
          </div>
        </div>
      </div>
    </div>
  )
}

export default function Campaign({ onOpen, llm }) {
  const { busy, err, run, setErr } = useAsync()
  const [list, setList] = useState(null)
  const [nArchived, setNArchived] = useState(0)
  const [showArchived, setShowArchived] = useState(false)
  const [browse, setBrowse] = useState(null)
  const [mode, setMode] = useState(null)          // null | 'open' | 'choose'
  const [creating, setCreating] = useState(false)
  const [folder, setFolder] = useState('')
  const [opts, setOpts] = useState(null)
  const [version, setVersion] = useState(null)

  const refresh = useCallback(() => get(`/api/campaigns${showArchived ? '?archived=1' : ''}`)
    .then((r) => { setList(r.campaigns || []); setNArchived(r.n_archived || 0) }), [showArchived])
  useEffect(() => { refresh() }, [refresh])
  useEffect(() => { get('/api/options').then(setOpts).catch(() => {}); get('/api/version').then(setVersion).catch(() => {}) }, [])

  const openCampaign = (path) => run('opening', () => post('/api/campaigns/open', { path }).then(onOpen)).catch(() => {})
  const go = (p) => run('reading folder', () => get(`/api/browse?path=${encodeURIComponent(p || '')}`).then(setBrowse)).catch(() => {})
  const startBrowse = (m) => { setMode(m); if (!browse) go('') }
  const createCampaign = (body) => run('creating', () => post('/api/campaigns/create', body).then(onOpen)).catch(() => {})
  const scroll = () => setTimeout(() => document.getElementById('new-campaign')?.scrollIntoView({ behavior: 'smooth', block: 'start' }), 50)

  return (
    <main>
      <div className="pagehead">
        <div>
          <h1>Campaigns</h1>
          <p className="sub mb0">A campaign develops one gradient method for one sample on one column. The model proposes each method and reads each chromatogram; you run the instrument and confirm what it saw. Everything a campaign records lives in a folder you choose.</p>
        </div>
        <div className="row">
          <button onClick={() => startBrowse('open')}><Icon name="folder" />Open a folder…</button>
          <button className="primary" onClick={() => { setCreating(!creating); setErr(null); if (!creating) scroll() }}>
            <Icon name={creating ? 'x' : 'plus'} />{creating ? 'Cancel' : 'New campaign'}
          </button>
        </div>
      </div>
      <div className="row mb4"><Busy label={busy} /><Err>{!creating && err}</Err></div>

      {llm && !llm.configured && (
        <Banner kind="WATCH" eyebrow="model" title="The model is not set up yet">
          <p>{llm.reason}</p>
        </Banner>
      )}

      {(mode === 'open' || (creating && mode === 'choose')) && (
        <Browser browse={browse} go={go} busy={busy} onOpenCampaign={openCampaign} choosing={mode === 'choose'}
                 onChoose={(p) => { setFolder(p); setMode(null); scroll() }} />
      )}

      {creating && opts && <Wizard opts={opts} folder={folder} busy={busy} err={err} onPickFolder={() => startBrowse('choose')} onCreate={createCampaign} />}

      {list === null && <div className="card"><div className="skel" style={{ height: 60 }} /></div>}
      {list && list.length === 0 && !creating && (
        <div className="card">
          <h3>Nothing here yet</h3>
          <p>Press <b>New campaign</b>, choose where its folder should live, describe the sample, the column and the mobile phase, and set the limits the model must stay inside. Then ask for the first method.</p>
          <p className="muted mb0">Already have a campaign folder from an earlier session or another machine? <b>Open a folder…</b> and step to it.</p>
        </div>
      )}
      {list && list.length > 0 && (
        <>
          <div className="row between mb2">
            <div className="label">Recent</div>
            {nArchived > 0 && <button className="ghost sm" onClick={() => setShowArchived(!showArchived)}>{showArchived ? 'Hide' : 'Show'} {nArchived} archived</button>}
          </div>
          <div className="grid g2">
            {list.map((c) => (
              <CampaignCard key={c.root} c={c} onOpen={() => openCampaign(c.root)}
                onReveal={() => run('revealing', () => post('/api/campaigns/reveal', { path: c.root })).catch(() => {})}
                onArchive={() => run(c.archived ? 'restoring' : 'archiving', () => post('/api/campaigns/archive', { path: c.root, archived: !c.archived }).then(refresh)).catch(() => {})} />
            ))}
          </div>
        </>
      )}
      {version && <p className="muted mt6 mb0" style={{ fontSize: 12 }}>Gradient LLM {version.version}</p>}
    </main>
  )
}
