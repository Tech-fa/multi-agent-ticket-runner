import { useEffect, useLayoutEffect, useRef, useState } from 'react'
import { buildScene, drawLoom, type Agent, type LoomScene } from './loom'

type Props = {
  agents: Agent[]
  shares: number[]
  t: number
  label: string
  onReady: () => void
}

/** One loom. The cloth is drawn on a canvas; progress is painted from `t` without an inline style. */
export function LoomCanvas({ agents, shares, t, label, onReady }: Props) {
  const wrap = useRef<HTMLDivElement>(null)
  const canvas = useRef<HTMLCanvasElement>(null)
  const scene = useRef<LoomScene | null>(null)
  const ready = useRef(false)
  const last = useRef({ w: 0, h: 0, key: '' })
  const agentsRef = useRef(agents)
  const sharesRef = useRef(shares)
  const tRef = useRef(t)
  const onReadyRef = useRef(onReady)
  const [shown, setShown] = useState(false)

  useLayoutEffect(() => {
    agentsRef.current = agents
    sharesRef.current = shares
    tRef.current = t
    onReadyRef.current = onReady
  })

  function agentKey() {
    return agentsRef.current.map((agent) => agent.name).join(',') + ':' + sharesRef.current.join(',')
  }

  function draw() {
    const ctx = canvas.current?.getContext('2d')
    if (ctx && scene.current) drawLoom(ctx, scene.current, tRef.current)
  }

  function rebuild() {
    const el = canvas.current
    if (!el) return
    const w = el.clientWidth
    const h = el.clientHeight
    if (w < 40 || h < 40) return
    const key = agentKey()
    if (scene.current && w === last.current.w && h === last.current.h && key === last.current.key) {
      draw()
      return
    }
    const dpr = Math.min(2, window.devicePixelRatio || 1)
    el.width = Math.round(w * dpr)
    el.height = Math.round(h * dpr)
    scene.current = buildScene(w, h, dpr, agentsRef.current, sharesRef.current)
    last.current = { w, h, key }
    draw()
    if (!ready.current) {
      ready.current = true
      setShown(true)
      onReadyRef.current()
    }
  }

  useEffect(() => {
    const el = wrap.current
    if (!el) return
    const observer = new ResizeObserver(() => rebuild())
    observer.observe(el)
    let frame = requestAnimationFrame(() => {
      frame = requestAnimationFrame(rebuild)
    })
    return () => {
      cancelAnimationFrame(frame)
      observer.disconnect()
    }
  }, [])

  useEffect(() => {
    rebuild()
  }, [agents, shares])

  useEffect(() => {
    draw()
  }, [t])

  return (
    <div ref={wrap} className={shown ? 'loom-canvas ready' : 'loom-canvas'} aria-busy={!shown}>
      <canvas ref={canvas} role="img" aria-label={label} />
      {!shown && <p className="loom-loading" role="status">Loading the looms</p>}
    </div>
  )
}
