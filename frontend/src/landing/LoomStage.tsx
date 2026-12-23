import { useEffect, useMemo, useRef, useState } from 'react'
import { AGENTS, DAYS, DAYS_PER_LIMIT, JOB, WEEK, dayAt, sharesFor, spentAt } from './loom'
import { LoomCanvas } from './LoomCanvas'

const WORDS = ['', 'One', 'Two', 'Three', 'Four', 'Five', 'Six']
const MAX = AGENTS.length
const SECONDS_PER_DAY = 2.5
const SECONDS_PER_WAITING_DAY = 0.6

function prefersStill() {
  return window.matchMedia('(prefers-reduced-motion: reduce)').matches
}

/** The week bar fills with a CSS transform set from script, so the page needs no inline style. */
function DayMark({ name, on, progress }: { name: string; on: boolean; progress: number }) {
  const bar = useRef<HTMLElement>(null)
  useEffect(() => {
    if (bar.current) bar.current.style.transform = 'scaleX(' + progress + ')'
  }, [progress])
  return (
    <li className={on ? 'on' : undefined}>
      <span>{name.slice(0, 3)}</span>
      <i><b ref={bar} /></i>
    </li>
  )
}

export function LoomStage() {
  const [count, setCount] = useState(4)
  const [t, setT] = useState(0)
  const [playing, setPlaying] = useState(false)
  const [stageReady, setStageReady] = useState(false)
  const stage = useRef<HTMLDivElement>(null)
  const tRef = useRef(0)
  const playingRef = useRef(false)
  const visible = useRef(true)
  const frame = useRef(0)
  const last = useRef(0)
  const readyLooms = useRef(0)

  const solo = useMemo(() => AGENTS.slice(0, 1), [])
  const soloShares = useMemo(() => [JOB], [])
  const team = useMemo(() => AGENTS.slice(0, count), [count])
  const shares = useMemo(() => sharesFor(count), [count])

  const left = (share: number) => Math.round((1 - spentAt(t, share)) * 100)
  const soloLeft = left(JOB)
  const soloDone = Math.floor((1 / JOB) * 100)
  const teamDays = Math.max(...shares) * DAYS_PER_LIMIT
  const teamFinished = t >= teamDays
  const soloStopped = t >= DAYS_PER_LIMIT
  const ended = t >= WEEK
  const today = dayAt(t)

  function schedule(nextPlaying = playingRef.current) {
    cancelAnimationFrame(frame.current)
    if (nextPlaying && visible.current) frame.current = requestAnimationFrame(tick)
  }

  function tick(now: number) {
    const waiting = tRef.current >= DAYS_PER_LIMIT
    const dt = Math.min(0.05, (now - last.current) / 1000)
    last.current = now
    const next = Math.min(WEEK, tRef.current + dt / (waiting ? SECONDS_PER_WAITING_DAY : SECONDS_PER_DAY))
    tRef.current = next
    setT(next)
    if (next >= WEEK) {
      playingRef.current = false
      setPlaying(false)
      return
    }
    schedule(true)
  }

  function play() {
    if (!stageReady) return
    if (tRef.current >= WEEK) {
      tRef.current = 0
      setT(0)
    }
    playingRef.current = true
    setPlaying(true)
    last.current = performance.now()
    schedule(true)
  }

  function toggle() {
    if (!stageReady) return
    if (!playingRef.current) {
      play()
      return
    }
    playingRef.current = false
    setPlaying(false)
    schedule(false)
  }

  function loomReady() {
    readyLooms.current += 1
    if (readyLooms.current < 2) return
    setStageReady(true)
    if (prefersStill()) {
      tRef.current = WEEK
      setT(WEEK)
      return
    }
    playingRef.current = true
    setPlaying(true)
    last.current = performance.now()
    schedule(true)
  }

  function changeCount(value: number) {
    if (!stageReady) return
    const next = Math.max(2, Math.min(MAX, value))
    setCount(next)
    if (prefersStill()) return
    tRef.current = 0
    setT(0)
    playingRef.current = true
    setPlaying(true)
    last.current = performance.now()
    schedule(true)
  }

  useEffect(() => {
    const el = stage.current
    if (!el) return
    const observer = new IntersectionObserver(([entry]) => {
      visible.current = !!entry?.isIntersecting
      last.current = performance.now()
      schedule()
    })
    observer.observe(el)
    return () => {
      cancelAnimationFrame(frame.current)
      observer.disconnect()
    }
  }, [])

  const soloLabel = 'One agent weaves the job alone. It spends its whole weekly limit by Thursday and stops with about ' + soloDone + '% of the job done.'
  const teamLabel = WORDS[count] + ' agents weave the same job together. They finish on ' + DAYS[dayAt(teamDays)] + ' and each still has limit left.'
  const playLabel = !stageReady ? 'Loading' : playing ? 'Pause' : ended ? 'Replay' : 'Play'

  return (
    <div ref={stage} className="stage" aria-busy={!stageReady}>
      <div className="week">
        <button className="play" type="button" disabled={!stageReady} onClick={toggle}>
          <svg viewBox="0 0 16 16" aria-hidden="true">
            {playing ? <path d="M4 3h3v10H4zM9 3h3v10H9z" /> : ended ? <path d="M8 3a5 5 0 1 1-4.8 3.6l1.7.5A3.2 3.2 0 1 0 8 4.8V7L4.2 3.9 8 .8z" /> : <path d="M4 2.5v11l9-5.5z" />}
          </svg>
          {playLabel}
        </button>
        <ol className="days" aria-hidden="true">
          {DAYS.map((day, i) => (
            <DayMark key={day} name={day} on={i === today} progress={Math.max(0, Math.min(1, t - i))} />
          ))}
        </ol>
      </div>

      <div className="looms">
        <section className="loom">
          <div className="loom-head">
            <h2>One agent</h2>
          </div>
          <p className="meter">Weekly limit left</p>
          <ul className="spools" aria-hidden="true">
            <li>
              <span className="who">{solo[0]!.name}</span>
              <strong>{soloLeft}%</strong>
            </li>
          </ul>
          <LoomCanvas agents={solo} shares={soloShares} t={t} label={soloLabel} onReady={loomReady} />
          <p className={soloStopped ? 'verdict show' : 'verdict'}>
            <strong>Limit gone on Thursday.</strong> <span>The job waits for Monday.</span>
          </p>
        </section>

        <section className="loom">
          <div className="loom-head">
            <h2>{WORDS[count]} agents</h2>
            <div className="stepper" role="group" aria-label="Number of agents">
              <button type="button" aria-label="One agent fewer" disabled={!stageReady || count <= 2} onClick={() => changeCount(count - 1)}>
                <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M3 7h10v2H3z" /></svg>
              </button>
              <button type="button" aria-label="One agent more" disabled={!stageReady || count >= MAX} onClick={() => changeCount(count + 1)}>
                <svg viewBox="0 0 16 16" aria-hidden="true"><path d="M7 3h2v4h4v2H9v4H7V9H3V7h4z" /></svg>
              </button>
            </div>
          </div>
          <p className="meter">Weekly limit left</p>
          <ul className={count > 4 ? 'spools many' : 'spools'} aria-hidden="true">
            {team.map((agent, i) => (
              <li key={agent.name}>
                <span className="who">{agent.name}</span>
                <strong>{left(shares[i]!)}%</strong>
              </li>
            ))}
          </ul>
          <LoomCanvas agents={team} shares={shares} t={t} label={teamLabel} onReady={loomReady} />
          <p className={teamFinished ? 'verdict show' : 'verdict'}>
            <strong>Done on {DAYS[dayAt(teamDays)]}.</strong> <span>Everyone has limit left.</span>
          </p>
        </section>
      </div>
    </div>
  )
}
