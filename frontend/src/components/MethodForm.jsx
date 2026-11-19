import React, { useMemo } from 'react'
import Icon from './Icon.jsx'
import { GradientPlot } from './ui.jsx'

export const blankMethod = (limits) => ({
  gradient: [{ time_min: 0, pct_b: limits.start_b[0] <= 5 && 5 <= limits.start_b[1] ? 5 : limits.start_b[0] },
             { time_min: Math.min(Math.max(20, limits.duration_min[0]), limits.duration_min[1]),
               pct_b: Math.min(95, limits.end_b[1]) }],
  temperature_c: Math.min(Math.max(40, limits.temperature_c[0]), limits.temperature_c[1]),
})

/* The same rules the server enforces, said before the request rather than after. */
export function methodErrors(m, limits) {
  const e = []
  const gr = m.gradient
  if (gr.some((n) => n.time_min === '' || n.pct_b === '' || Number.isNaN(+n.time_min) || Number.isNaN(+n.pct_b))) return ['every node needs a time and a %B']
  if (+gr[0].time_min !== 0) e.push('the first node must be at 0 min')
  for (let i = 1; i < gr.length; i++) {
    if (+gr[i].time_min - +gr[i - 1].time_min < limits.step_time) e.push(`node ${i + 1} must be at least ${limits.step_time} min after node ${i}`)
    if (+gr[i].pct_b < +gr[i - 1].pct_b) e.push(`%B falls at node ${i + 1}; it may hold or rise, not fall`)
  }
  const s = +gr[0].pct_b, en = +gr[gr.length - 1].pct_b, d = +gr[gr.length - 1].time_min, T = +m.temperature_c
  if (s < limits.start_b[0] || s > limits.start_b[1]) e.push(`start %B must be ${limits.start_b[0]} to ${limits.start_b[1]}`)
  if (en < limits.end_b[0] || en > limits.end_b[1]) e.push(`final %B must be ${limits.end_b[0]} to ${limits.end_b[1]}`)
  if (d < limits.duration_min[0] || d > limits.duration_min[1]) e.push(`gradient length must be ${limits.duration_min[0]} to ${limits.duration_min[1]} min`)
  if (m.temperature_c === '' || T < limits.temperature_c[0] || T > limits.temperature_c[1]) e.push(`temperature must be ${limits.temperature_c[0]} to ${limits.temperature_c[1]} °C`)
  return e
}

export default function MethodForm({ value, onChange, limits }) {
  const gr = value.gradient
  const errors = useMemo(() => methodErrors(value, limits), [value, limits])
  const num = (v) => (v === '' ? '' : parseFloat(v))
  const setNode = (i, k, v) => onChange({ ...value, gradient: gr.map((n, j) => (j === i ? { ...n, [k]: num(v) } : n)) })
  const addNode = () => {
    const a = gr[gr.length - 2], b = gr[gr.length - 1]
    const mid = { time_min: Math.round(((+a.time_min + +b.time_min) / 2) / limits.step_time) * limits.step_time,
                  pct_b: Math.round((+a.pct_b + +b.pct_b) / 2) }
    onChange({ ...value, gradient: [...gr.slice(0, -1), mid, b] })
  }
  const dropNode = (i) => onChange({ ...value, gradient: gr.filter((_, j) => j !== i) })
  return (
    <div className="grid g2">
      <div>
        <div className="tablewrap">
          <table>
            <thead><tr><th className="l">node</th><th className="l">time (min)</th><th className="l">%B</th><th /></tr></thead>
            <tbody>
              {gr.map((n, i) => (
                <tr key={i}>
                  <td className="l">{i === 0 ? 'start' : i === gr.length - 1 ? 'end' : i}</td>
                  <td className="l"><input type="number" aria-label={`node ${i + 1} time`} value={n.time_min} step={limits.step_time} min={0} disabled={i === 0}
                                             onChange={(e) => setNode(i, 'time_min', e.target.value)} style={{ width: 96 }} /></td>
                  <td className="l"><input type="number" aria-label={`node ${i + 1} percent B`} value={n.pct_b} step={limits.step_b} min={0} max={100}
                                             onChange={(e) => setNode(i, 'pct_b', e.target.value)} style={{ width: 96 }} /></td>
                  <td>{i > 0 && i < gr.length - 1 && <button className="sm ghost" onClick={() => dropNode(i)} aria-label={`remove node ${i + 1}`}><Icon name="x" /></button>}</td>
                </tr>
              ))}
              <tr><td className="l" colSpan={2}>column temperature</td>
                <td className="l" colSpan={2}><span className="inputrow"><input type="number" aria-label="column temperature" value={value.temperature_c} step={limits.step_temp}
                  onChange={(e) => onChange({ ...value, temperature_c: num(e.target.value) })} style={{ width: 96 }} /><span className="unit">°C</span></span></td></tr>
            </tbody>
          </table>
        </div>
        <div className="row mt2">
          <button className="sm" disabled={gr.length - 1 >= limits.max_segments} onClick={addNode}><Icon name="plus" />Add a node</button>
          <span className="muted" style={{ fontSize: 12.5 }}>{gr.length - 1} of {limits.max_segments} {limits.max_segments === 1 ? 'segment' : 'segments'}</span>
        </div>
        {errors.length > 0 && <ul className="errlist">{errors.map((x) => <li key={x}>{x}</li>)}</ul>}
      </div>
      <div className="detail"><GradientPlot nodes={gr} limits={limits} /></div>
    </div>
  )
}
