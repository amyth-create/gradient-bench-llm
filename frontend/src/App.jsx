import React, { useCallback, useEffect, useLayoutEffect, useRef, useState } from 'react'
import { get } from './api'
import { useAnnouncements, useLocal, useTheme, kTok } from './hooks'
import Icon from './components/Icon.jsx'
import { Light, Meter } from './components/ui.jsx'
import Campaign from './tabs/Campaign.jsx'
import Run from './tabs/Run.jsx'
import Results from './tabs/Results.jsx'
import Conversation from './tabs/Conversation.jsx'
import Setup from './tabs/Setup.jsx'

const TABS = [
  ['Campaign', 'Open or create a campaign'],
  ['Run', 'The four-step loop'],
  ['Results', 'Every run and the best so far'],
  ['Conversation', 'What the model was asked and what it answered'],
  ['Setup', 'The campaign’s facts, limits and model settings'],
]

/* The mark: two peaks pulled apart under a rising gradient line. */
function Mark({ height = 26 }) {
  return (
    <svg className="mark" viewBox="0 0 160 112" height={height} width={(height * 160) / 112} aria-hidden="true" focusable="false">
      <rect x="1" y="1" width="158" height="110" rx="14" fill="var(--surface)" stroke="var(--rule)" strokeWidth="2" />
      <g fill="none" strokeLinecap="round" strokeLinejoin="round">
        <path d="M24 88C40 88 44 86 49 66C53 50 55 42 59 42C63 42 65 50 69 66C73 84 77 88 83 88C89 88 92 80 96 60C99 46 101 38 105 38C109 38 111 46 114 60C118 82 122 88 136 88"
              stroke="var(--ink)" strokeOpacity="0.78" strokeWidth="6" />
        <path d="M26 30L134 14" stroke="var(--shoulder)" strokeWidth="5" />
      </g>
    </svg>
  )
}

export function modelLamp(llm) {
  if (!llm) return { v: '', text: 'model' }
  if (llm.demo) return { v: 'WATCH', text: 'offline demo, not a model', title: 'Started with --demo: a stand-in answers instead of a model.' }
  if (!llm.configured) return { v: 'WATCH', text: 'model not set up', title: llm.reason }
  return { v: 'PASS', text: `model ${llm.deployment}`, title: `${llm.endpoint} · settings in ${llm.env_file}` }
}

function Bar({ st, llm, tab, setTab, theme, setTheme }) {
  const c = st?.campaign, b = st?.budget
  const nav = useRef(null), ind = useRef(null)

  useLayoutEffect(() => {
    const n = nav.current, i = ind.current
    if (!n || !i) return
    const move = () => {
      const el = n.querySelector('button[aria-selected="true"]')
      if (!el) { i.style.width = '0px'; return }
      i.style.width = `${el.offsetWidth}px`
      i.style.transform = `translateX(${el.offsetLeft}px)`
      if (!n.dataset.ready) requestAnimationFrame(() => { n.dataset.ready = '1' })
    }
    move()
    const ro = new ResizeObserver(move)
    ro.observe(n)
    Array.from(n.querySelectorAll('button')).forEach((el) => ro.observe(el))
    if (document.fonts?.ready) document.fonts.ready.then(move).catch(() => {})
    return () => ro.disconnect()
  }, [tab, !!c])

  /* WAI-ARIA tabs: roving tabindex, arrow keys, Home/End. */
  const onKey = (e) => {
    const enabled = TABS.map(([t]) => t).filter((t) => t === 'Campaign' || c)
    const i = enabled.indexOf(tab)
    let next = null
    if (e.key === 'ArrowRight') next = enabled[(i + 1) % enabled.length]
    if (e.key === 'ArrowLeft') next = enabled[(i - 1 + enabled.length) % enabled.length]
    if (e.key === 'Home') next = enabled[0]
    if (e.key === 'End') next = enabled[enabled.length - 1]
    if (next) { e.preventDefault(); setTab(next); requestAnimationFrame(() => nav.current?.querySelector('button[aria-selected="true"]')?.focus()) }
  }

  const themeNext = { system: 'light', light: 'dark', dark: 'system' }
  const themeIcon = { system: 'system', light: 'sun', dark: 'moon' }
  const lamp = modelLamp(llm)
  const u = c?.usage
  return (
    <header className="appchrome">
      <div className="bar">
        <span className="brand"><Mark />Gradient LLM</span>
        {c && <>
          <span className="campaign" title={c.name}>{c.name}</span>
          <span className="stats">
            {b && <span className="stat" title={b.reason}>runs <b>{b.used}/{b.limit}</b> <Meter b={b} />{b.finished ? ' closed' : ''}</span>}
            <span className="stat p4" title={c.best_method || ''}>best <b>{c.best ? `run ${c.best}` : '—'}</b>{c.best_n_peaks != null ? ` · ${c.best_n_peaks} peaks` : ''}</span>
            <span className="stat p3" title={`${u.calls} model calls, ${u.prompt_tokens} tokens in, ${u.completion_tokens} out`}>tokens <b>{kTok(u.prompt_tokens + u.completion_tokens)}</b></span>
          </span>
        </>}
        <span className="spacer" />
        <Light v={lamp.v} title={lamp.title}>{lamp.text}</Light>
        <span className="tools">
          <button className="ghost sm" onClick={() => setTheme(themeNext[theme])} title={`Theme: ${theme}. Click to change.`} aria-label={`theme ${theme}`}>
            <Icon name={themeIcon[theme]} /><span>{theme}</span>
          </button>
        </span>
      </div>
      <nav className="tabs" ref={nav} role="tablist" aria-label="Gradient LLM" onKeyDown={onKey}>
        {TABS.map(([t, desc]) => (
          <button key={t} role="tab" id={`tab-${t}`} aria-selected={tab === t} aria-controls={`panel-${t}`}
                  tabIndex={tab === t ? 0 : -1} onClick={() => setTab(t)} title={desc}
                  disabled={t !== 'Campaign' && !c}>{t}</button>
        ))}
        <span className="tab-ind" ref={ind} aria-hidden="true" />
      </nav>
    </header>
  )
}

/* Tab CONTENT swaps in 0ms; the stagger runs once per panel, on first visit. */
function TabPanel({ name, seen, children }) {
  const first = !seen.current.has(name)
  const [entered, setEntered] = useState(!first)
  useEffect(() => {
    if (!first) return
    seen.current.add(name)
    const r = requestAnimationFrame(() => setEntered(true))
    return () => cancelAnimationFrame(r)
  }, [name])          // eslint-disable-line react-hooks/exhaustive-deps
  return (
    <div className={`tabpanel${entered ? ' entered' : ''}`} role="tabpanel" id={`panel-${name}`}
         aria-labelledby={`tab-${name}`} {...(first ? { 'data-enter': '' } : {})}>
      {children}
    </div>
  )
}

function Live() {
  const msg = useAnnouncements()
  return <div className="sr-only live" aria-live="polite" aria-atomic="true">{msg}</div>
}

export default function App() {
  const [st, setSt] = useState(null)
  const [llm, setLlm] = useState(null)
  const [tab, setTab] = useLocal('gl.tab', 'Campaign')
  const [theme, setTheme] = useTheme()
  const seen = useRef(new Set())

  const reload = useCallback(() => get('/api/state').then((r) => {
    setLlm(r.llm); setSt(r.no_campaign ? null : r); return r
  }), [])
  useEffect(() => { reload().then((r) => { if (r?.no_campaign) setTab('Campaign') }) }, [reload])   // eslint-disable-line
  const onOpen = () => reload().then(() => setTab('Run'))
  const active = (st || tab === 'Campaign') ? tab : 'Campaign'

  return (
    <>
      <Live />
      <Bar st={st} llm={llm} tab={active} setTab={setTab} theme={theme} setTheme={setTheme} />
      <TabPanel name={active} seen={seen} key={active}>
        {active === 'Campaign' && <Campaign onOpen={onOpen} st={st} llm={llm} />}
        {active === 'Run' && st && <Run st={st} reload={reload} setTab={setTab} />}
        {active === 'Results' && st && <Results st={st} reload={reload} />}
        {active === 'Conversation' && st && <Conversation st={st} />}
        {active === 'Setup' && st && <Setup st={st} reload={reload} />}
      </TabPanel>
    </>
  )
}
