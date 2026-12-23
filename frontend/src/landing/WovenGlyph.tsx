import { useEffect, useRef } from 'react'
import { GLYPH_SIZE, glyphs, type GlyphName } from './glyphs'
import { warpCell, weftCell } from './loom'

export function WovenGlyph({ name, colors }: { name: GlyphName; colors: readonly [string, string] }) {
  const canvas = useRef<HTMLCanvasElement>(null)

  useEffect(() => {
    const el = canvas.current
    if (!el) return
    let frame = 0
    let observer: IntersectionObserver | undefined

    function draw(rows: number) {
      const ctx = el?.getContext('2d')
      if (!el || !ctx) return
      const cell = el.width / GLYPH_SIZE
      ctx.clearRect(0, 0, el.width, el.height)
      for (let y = 0; y < GLYPH_SIZE; y++) {
        for (let x = 0; x < GLYPH_SIZE; x++) {
          if (GLYPH_SIZE - y > rows) {
            ctx.fillStyle = 'rgba(29,29,31,.16)'
            ctx.fillRect((x + 0.4) * cell, y * cell, cell * 0.2, cell)
            continue
          }
          const hit = glyphs[name](x, y)
          if (hit) weftCell(ctx, x * cell, y * cell, cell + 0.5, cell + 0.5, colors[hit - 1]!)
          else warpCell(ctx, x * cell, y * cell, cell + 0.5, cell + 0.5, '#d2d2d7')
        }
      }
    }

    if (window.matchMedia('(prefers-reduced-motion: reduce)').matches) {
      draw(GLYPH_SIZE)
      return
    }
    draw(0)
    observer = new IntersectionObserver(([entry]) => {
      if (!entry?.isIntersecting) return
      observer?.disconnect()
      const start = performance.now()
      const step = (now: number) => {
        const k = Math.min(1, (now - start) / 1100)
        draw(Math.round(k * GLYPH_SIZE))
        if (k < 1) frame = requestAnimationFrame(step)
      }
      frame = requestAnimationFrame(step)
    }, { threshold: 0.4 })
    observer.observe(el)
    return () => {
      cancelAnimationFrame(frame)
      observer?.disconnect()
    }
  }, [name, colors])

  return <canvas ref={canvas} className="glyph" width={312} height={312} aria-hidden="true" />
}
