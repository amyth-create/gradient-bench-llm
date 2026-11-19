import React, { useEffect, useState } from 'react'
import { get } from '../api'
import { g, kTok } from '../hooks'
import { Tag, Tile, Skeleton, Disclose } from '../components/ui.jsx'

const TASK = { propose: 'propose a method', read: 'read a trace' }

function Call({ c, open }) {
  const u = c.usage || {}
  const bad = c.error || (c.outcome && c.outcome !== 'accepted')
  return (
    <details className="call" open={open}>
      <summary>
        <span className="row" style={{ gap: 10 }}>
          <Tag kind={c.task === 'read' ? 'info' : 'rec'}>{TASK[c.task] || c.task}</Tag>
          <b>run {c.run}</b>{c.attempt > 1 && <span className="muted">attempt {c.attempt}</span>}
          {bad ? <Tag kind="watch">{c.error ? 'failed' : 'sent back'}</Tag> : null}
        </span>
        <span className="muted mono" style={{ fontSize: 12 }}>
          {u.prompt_tokens != null ? `${kTok(u.prompt_tokens)} in · ${kTok(u.completion_tokens)} out · ${g(u.latency_s, 0)} s · ` : ''}{String(c.when).slice(0, 16).replace('T', ' ')}
        </span>
      </summary>
      {c.error && <p className="err">{c.error}</p>}
      {c.outcome && c.outcome !== 'accepted' && <p className="small"><b>Not used:</b> {c.outcome.replace(/^rejected: /, '')}</p>}
      {(c.traces || []).length > 0 && (
        <p className="muted small">Exports in this request: {c.traces.map((t) => `run ${t.run} (${t.mode === 'verbatim' ? 'as written' : `thinned to ${t.rows} lines`}, about ${kTok(t.tokens_est)} tokens)`).join('; ')}.</p>
      )}
      <div className="grid g2">
        <div><div className="label">sent to the model</div><pre className="pre">{c.user}</pre></div>
        <div><div className="label">the model answered</div><pre className="pre">{c.response ? JSON.stringify(c.response, null, 2) : '—'}</pre></div>
      </div>
    </details>
  )
}

export default function Conversation({ st }) {
  const [data, setData] = useState(null)
  useEffect(() => { get('/api/transcript').then(setData).catch(() => {}) }, [st.campaign.usage.calls])
  if (!data) return <main><Skeleton rows={4} /></main>
  const u = data.usage
  const calls = [...data.calls].reverse()
  return (
    <main>
      <div className="pagehead">
        <div><h1>Conversation</h1>
          <p className="sub mb0">Every request to the model and every answer, newest first. Each request is built fresh from the campaign folder: there is no hidden chat history, so what you read here is all the model was told.</p></div>
      </div>
      <div className="tiles mb4">
        <Tile label="model calls" value={u.calls} />
        <Tile label="tokens in" value={kTok(u.prompt_tokens)} note="mostly the exports" />
        <Tile label="tokens out" value={kTok(u.completion_tokens)} note="includes the model’s reasoning" />
        <Tile label="model time" value={u.seconds >= 90 ? g(u.seconds / 60, 1) : g(u.seconds, 0)} unit={u.seconds >= 90 ? 'min' : 's'} />
      </div>
      <div className="card">
        <Disclose summary="The instructions the model works under (the system prompt, sent first in every request)">
          <pre className="pre tall">{data.system_prompt}</pre>
          <p className="muted mb0">This is <code>system_prompt.txt</code> in the campaign folder, copied when the campaign was created. Editing that file changes what this campaign sends from the next request on.</p>
        </Disclose>
      </div>
      {calls.length === 0 && <div className="card"><h3>Nothing has been asked yet</h3><p className="mb0">The first request goes out when you ask for the first method on the Run tab.</p></div>}
      {calls.length > 0 && (
        <div className="card">
          <p className="muted" style={{ marginTop: 0 }}>Where a request carried an export, the export is shown as a pointer to its file in <code>traces/</code> rather than repeated here.</p>
          {calls.map((c, i) => <Call key={`${c.when}-${i}`} c={c} open={i === 0} />)}
        </div>
      )}
    </main>
  )
}
