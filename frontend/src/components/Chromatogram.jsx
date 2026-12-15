import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { Segmented } from './ui.jsx'
import { g } from '../hooks'

const PAD = { l: 58, r: 16, t: 18, b: 40 }
export const STATE = {
  resolved: { color: 'var(--clean)', label: 'resolved' },
  partial: { color: 'var(--shoulder)', label: 'partly resolved' },
  fused: { color: 'var(--onhump)', label: 'fused' },
}

function ticks(lo, hi, target) {
  const span = hi - lo
  if (!(span > 0)) return [lo]
  const raw = span / target
  const mag = Math.pow(10, Math.floor(Math.log10(raw)))
  const n = raw / mag
  const step = (n < 1.5 ? 1 : n < 3 ? 2 : n < 7 ? 5 : 10) * mag
  const out = []
  for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) out.push(Math.round(v / step) * step)
  return out
}

/* The state of a peak carries a SHAPE as well as a colour: circle = resolved,
   triangle = partly resolved, square = fused. */
export function Marker({ state, x, y, r = 3.6 }) {
  const common = { fill: 'var(--surface)', stroke: STATE[state]?.color || 'var(--ink-soft)', strokeWidth: 1.5 }
  if (state === 'partial') return <polygon points={`${x},${y - r * 1.15} ${x - r},${y + r * 0.8} ${x + r},${y + r * 0.8}`} {...common} />
  if (state === 'fused') return <rect x={x - r * 0.9} y={y - r * 0.9} width={r * 1.8} height={r * 1.8} {...common} />
  return <circle cx={x} cy={y} r={r} {...common} />
}

export function Legend({ reading }) {
  if (!reading) return null
  return (
    <div className="legend">
      {Object.entries(STATE).map(([k, s]) => (
        <span key={k}><svg width="13" height="13"><Marker state={k} x={6.5} y={6.5} r={4} /></svg>{s.label}</span>
      ))}
      <span><i style={{ background: 'var(--humpfill)', opacity: .45, borderRadius: 2, width: 14 }} />unresolved region</span>
      <span className="muted" style={{ fontSize: 11 }}>marks are where the model says the peaks are</span>
    </div>
  )
}

/**
 * The chromatogram as the detector wrote it: no baseline correction, no
 * smoothing. When the model has read the trace, its apexes are drawn on it and
 * its unresolved regions are shaded, so the analyst can see at a glance whether
 * the reading matches the trace. Drag across to zoom; double-click to reset.
 */
export default function Chromatogram({ data, reading, height = 300, title, truth }) {
  const wrapRef = useRef(null)
  const svgRef = useRef(null)
  const [w, setW] = useState(880)
  const [scale, setScale] = useState('linear')
  const [hover, setHover] = useState(null)
  const [drag, setDrag] = useState(null)
  const [zoom, setZoom] = useState(null)

  useEffect(() => {
    if (!wrapRef.current || typeof ResizeObserver === 'undefined') return
    const fit = () => setW(Math.max(wrapRef.current.clientWidth - 16, 320))
    const ro = new ResizeObserver(fit)
    ro.observe(wrapRef.current); fit()
    return () => ro.disconnect()
  }, [])
  useEffect(() => { setZoom(null) }, [data?.file, data?.run])

  const view = useMemo(() => {
    if (!data) return null
    const x0 = zoom ? zoom[0] : data.t[0], x1 = zoom ? zoom[1] : data.t[data.t.length - 1]
    let lo = Infinity, hi = -Infinity
    const idx = []
    for (let i = 0; i < data.t.length; i++) {
      if (data.t[i] < x0 || data.t[i] > x1) continue
      idx.push(i)
      if (data.y[i] < lo) lo = data.y[i]
      if (data.y[i] > hi) hi = data.y[i]
    }
    if (!(hi > lo)) { hi = lo + 1 }
    return { x0, x1, lo, hi, idx }
  }, [data, zoom])

  const iw = w - PAD.l - PAD.r, ih = height - PAD.t - PAD.b
  const toT = useCallback((ev) => {
    const r = svgRef.current.getBoundingClientRect()
    const sx = ((ev.clientX - r.left) / r.width) * w
    return Math.min(Math.max(view.x0 + ((sx - PAD.l) / iw) * (view.x1 - view.x0), view.x0), view.x1)
  }, [w, iw, view])

  if (!data || !view) return null
  const { x0, x1, lo, hi, idx } = view
  const sqrt = scale === 'sqrt'
  const ty = (v) => (sqrt ? Math.sqrt(Math.max(v - lo, 0)) : v - lo)
  const top = ty(hi) * 1.07 || 1
  const X = (t) => PAD.l + ((t - x0) / (x1 - x0)) * iw
  const Y = (v) => PAD.t + ih - (ty(v) / top) * ih
  const nearest = (t) => {
    let a = 0, b = data.t.length - 1
    while (b - a > 1) { const m = (a + b) >> 1; data.t[m] < t ? (a = m) : (b = m) }
    return Math.abs(data.t[a] - t) < Math.abs(data.t[b] - t) ? a : b
  }
  /* the apex the model named, snapped to the tallest sample within a small window of it */
  const apexY = (t) => {
    const i = nearest(t), win = Math.max(2, Math.round(data.t.length / 500))
    let m = data.y[i]
    for (let k = Math.max(0, i - win); k <= Math.min(data.t.length - 1, i + win); k++) m = Math.max(m, data.y[k])
    return m
  }
  const pts = idx.map((i) => `${X(data.t[i]).toFixed(1)},${Y(data.y[i]).toFixed(1)}`).join(' ')
  const xt = ticks(x0, x1, Math.max(4, Math.floor(iw / 90)))
  const yt = sqrt ? [] : ticks(lo, hi, 4)
  const peaks = (reading?.peaks || []).filter((p) => p.time_min >= x0 && p.time_min <= x1)
  const regions = (reading?.unresolved || []).filter((u) => u.to_min >= x0 && u.from_min <= x1)

  return (
    <div>
      <div className="tracehead">
        <span className="row" style={{ gap: 10 }}>
          {title}
          <span className="readout">{hover ? <>t <b>{g(hover.t, 3)}</b> min · signal <b>{Number(hover.y).toPrecision(5)}</b></> : zoom ? `${g(x0)} to ${g(x1)} min` : `${data.points} samples · ${g(data.t_start)} to ${g(data.t_end)} min`}</span>
        </span>
        <span className="row" style={{ gap: 8 }}>
          {zoom && <button className="sm ghost" onClick={() => setZoom(null)}>reset zoom</button>}
          <Segmented label="signal axis" value={scale} onChange={setScale}
                     options={[{ value: 'linear', label: 'linear' }, { value: 'sqrt', label: '√ small peaks' }]} />
        </span>
      </div>
      <div className="chart" ref={wrapRef}>
        <svg ref={svgRef} className="chart-svg" viewBox={`0 0 ${w} ${height}`} height={height} role="img"
             aria-label={`chromatogram, ${g(data.t_start)} to ${g(data.t_end)} minutes${reading ? `, ${reading.n_peaks} peaks in the model's reading` : ''}`}
             onPointerDown={(e) => { e.currentTarget.setPointerCapture(e.pointerId); const t = toT(e); setDrag([t, t]) }}
             onPointerMove={(e) => { const t = toT(e); setHover({ t, y: data.y[nearest(t)] }); if (drag) setDrag([drag[0], t]) }}
             onPointerUp={() => { if (drag) { const [a, b] = [Math.min(...drag), Math.max(...drag)]; if (b - a > (x1 - x0) * 0.015) setZoom([a, b]); setDrag(null) } }}
             onPointerLeave={() => setHover(null)} onDoubleClick={() => setZoom(null)}>
          {xt.map((v) => <g key={`x${v}`}>
            <line x1={X(v)} x2={X(v)} y1={PAD.t} y2={PAD.t + ih} stroke="var(--grid)" />
            <text x={X(v)} y={height - 20} textAnchor="middle" className="svgtext">{g(v, 2)}</text></g>)}
          {yt.map((v) => <g key={`y${v}`}>
            <line x1={PAD.l} x2={PAD.l + iw} y1={Y(v)} y2={Y(v)} stroke="var(--grid)" />
            <text x={PAD.l - 8} y={Y(v) + 3.5} textAnchor="end" className="svgtext">{Math.abs(v) >= 1e4 ? v.toExponential(1) : g(v, 2)}</text></g>)}
          <text x={PAD.l + iw / 2} y={height - 4} textAnchor="middle" className="svgtext">time (min)</text>
          <text x={12} y={PAD.t + ih / 2} textAnchor="middle" className="svgtext" transform={`rotate(-90 12 ${PAD.t + ih / 2})`}>{sqrt ? '√ signal' : 'signal'}</text>
          <line x1={PAD.l} x2={PAD.l + iw} y1={PAD.t + ih} y2={PAD.t + ih} stroke="var(--axis)" />
          <line x1={PAD.l} x2={PAD.l} y1={PAD.t} y2={PAD.t + ih} stroke="var(--axis)" />
          {regions.map((u, i) => {
            const a = X(Math.max(u.from_min, x0)), b = X(Math.min(u.to_min, x1))
            return <g key={`u${i}`}><rect x={a} y={PAD.t} width={Math.max(b - a, 2)} height={ih} fill="var(--humpfill)" opacity=".16" />
              <line x1={a} x2={b} y1={PAD.t + 1} y2={PAD.t + 1} stroke="var(--humpfill)" strokeWidth="2" /><title>{`unresolved ${g(u.from_min)} to ${g(u.to_min)} min: ${u.note}`}</title></g>
          })}
          <polyline points={pts} fill="none" stroke="var(--ink)" strokeOpacity=".82" strokeWidth="1.25" strokeLinejoin="round" />
          {peaks.map((p, i) => {
            const y = apexY(p.time_min)
            return <g key={`p${i}`}><line x1={X(p.time_min)} x2={X(p.time_min)} y1={Y(y) - 5} y2={Y(y) - 12} stroke={STATE[p.state]?.color} strokeWidth="1.2" />
              <Marker state={p.state} x={X(p.time_min)} y={Y(y) - 16} /><title>{`${g(p.time_min)} min, ${STATE[p.state]?.label}`}</title></g>
          })}
          {/* the benchmark knows what is in the trace: every band a short tick under the axis, a peak of its own a long one */}
          {(truth?.bands || []).filter((t) => t >= x0 && t <= x1).map((t, i) => (
            <line key={`tb${i}`} x1={X(t)} x2={X(t)} y1={PAD.t + ih + 1} y2={PAD.t + ih + 4} stroke="var(--ink-faint)" strokeWidth="1.2" />))}
          {(truth?.apexes || []).filter((t) => t >= x0 && t <= x1).map((t, i) => (
            <line key={`ta${i}`} x1={X(t)} x2={X(t)} y1={PAD.t + ih + 1} y2={PAD.t + ih + 8} stroke="var(--accent)" strokeWidth="1.6"><title>{`a peak of its own at ${g(t, 3)} min`}</title></line>))}
          {drag && <rect x={X(Math.min(...drag))} y={PAD.t} width={Math.abs(X(drag[1]) - X(drag[0]))} height={ih} fill="var(--accent)" opacity=".12" />}
          {hover && !drag && <line x1={X(hover.t)} x2={X(hover.t)} y1={PAD.t} y2={PAD.t + ih} stroke="var(--accent)" strokeDasharray="3 3" />}
        </svg>
      </div>
    </div>
  )
}
