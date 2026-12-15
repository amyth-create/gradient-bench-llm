// One place that talks to Flask. A model call takes from seconds to minutes,
// so it runs as a job the page polls: the button is never dead and the label
// says what is happening.
const J = async (r) => {
  const body = await r.json().catch(() => ({ ok: false, error: r.statusText }))
  if (!r.ok || body.ok === false) throw new Error(body.error || `HTTP ${r.status}`)
  return body
}
export const get = (p) => fetch(p).then(J)
export const post = (p, body) =>
  fetch(p, { method: 'POST', headers: { 'Content-Type': 'application/json' },
             body: JSON.stringify(body || {}) }).then(J)

export async function upload(file) {
  const fd = new FormData()
  fd.append('file', file)
  return fetch('/api/upload', { method: 'POST', body: fd }).then(J)
}

export async function runJob(path, body, onProgress) {
  const { job } = await post(path, body)
  const t0 = Date.now()
  for (;;) {
    await new Promise((r) => setTimeout(r, 400))
    const s = (await get(`/api/jobs/${job.id}`)).job
    if (onProgress) onProgress(`${s.progress || job.label} · ${Math.round((Date.now() - t0) / 1000)} s`)
    if (s.state === 'done') return s.result
    if (s.state === 'error') throw new Error(String(s.error || 'failed').replace(/^(RuntimeError|ValueError|InstrumentError): /, ''))
  }
}
