/**
 * The loom: a weekly limit is a spool of thread, the job is a cloth.
 *
 * The numbers are an illustration, and they add up: the job costs JOB weekly limits in total however many
 * agents share it, and every agent spends its limit at the same speed.
 */
export const JOB = 1.4 // weekly limits the whole job costs
export const DAYS_PER_LIMIT = 4 // days one agent takes to spend a full weekly limit
export const WEEK = 7
export const DAYS = ['Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday', 'Sunday']

export type Agent = { name: string; color: string }

export const AGENTS: Agent[] = [
  { name: 'You', color: '#ff4f2e' },
  { name: 'Ana', color: '#ffb81c' },
  { name: 'Sam', color: '#ff9fc0' },
  { name: 'Kai', color: '#17b67d' },
  { name: 'Noor', color: '#6ec3ff' },
  { name: 'Lee', color: '#8d2a63' },
]

const WEIGHTS = [1.12, 1.0, 0.93, 1.05, 0.9, 1.0]

/** Each agent's part of the job, in weekly limits. They sum to JOB. */
export function sharesFor(count: number): number[] {
  const weights = WEIGHTS.slice(0, count)
  const total = weights.reduce((a, b) => a + b, 0)
  return weights.map((w) => (JOB * w) / total)
}

/** The part of a weekly limit an agent has spent after `t` days, given its share of the job. */
export function spentAt(t: number, share: number): number {
  return Math.max(0, Math.min(t / DAYS_PER_LIMIT, share, 1))
}

/** The day (0-6) on which moment `t` falls; a moment exactly at midnight belongs to the day that ends. */
export function dayAt(t: number): number {
  return Math.max(0, Math.min(WEEK - 1, Math.ceil(t) - 1))
}

export const WARP = '#fff4e6'

type Ctx = CanvasRenderingContext2D

export function weftCell(ctx: Ctx, x: number, y: number, w: number, h: number, color: string) {
  ctx.fillStyle = color
  ctx.fillRect(x, y, w, h)
  ctx.fillStyle = 'rgba(255,255,255,.26)'
  ctx.fillRect(x, y + h * 0.14, w, h * 0.2)
  ctx.fillStyle = 'rgba(20,10,50,.24)'
  ctx.fillRect(x, y + h * 0.82, w, h * 0.18)
  ctx.fillStyle = 'rgba(20,10,50,.1)'
  ctx.fillRect(x + w * 0.88, y, w * 0.12, h)
}

export function warpCell(ctx: Ctx, x: number, y: number, w: number, h: number, color = WARP) {
  ctx.fillStyle = color
  ctx.fillRect(x, y, w, h)
  ctx.fillStyle = 'rgba(20,10,50,.16)'
  ctx.fillRect(x + w * 0.8, y, w * 0.2, h)
  ctx.fillStyle = 'rgba(20,10,50,.07)'
  ctx.fillRect(x, y + h * 0.88, w, h * 0.12)
}

function distanceToSegment(px: number, py: number, ax: number, ay: number, bx: number, by: number) {
  const dx = bx - ax
  const dy = by - ay
  const k = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy)))
  return Math.hypot(px - ax - k * dx, py - ay - k * dy)
}

/** Whether the weft shows at a cell. x and y are pixels, y measured up from the cloth's first row. */
function weftShows(col: number, row: number, rows: number, x: number, y: number, w: number, h: number) {
  // Solid bands at both ends: a finished cloth has a top edge, an unfinished one visibly does not.
  if (row < 2 || row === 3 || row >= rows - 2 || row === rows - 4) return true
  const sx = Math.min(w, h * 1.45)
  const at = (px: number, py: number): [number, number] => [w / 2 + px * sx, h * py]
  const [ax, ay] = at(-0.34, 0.47)
  const [bx, by] = at(-0.1, 0.2)
  const [cx, cy] = at(0.34, 0.82)
  const thick = Math.min(sx * 0.075, h * 0.1)
  if (distanceToSegment(x, y, ax, ay, bx, by) < thick || distanceToSegment(x, y, bx, by, cx, cy) < thick) return true
  // The ground: a diamond twill, mostly warp.
  const zig = Math.abs((row % 12) - 6)
  return (col + zig) % 4 === 0 || (col - zig + 48) % 12 === 0
}

function makeCanvas(w: number, h: number, dpr: number) {
  const canvas = document.createElement('canvas')
  canvas.width = Math.max(1, Math.round(w * dpr))
  canvas.height = Math.max(1, Math.round(h * dpr))
  const ctx = canvas.getContext('2d')!
  ctx.scale(dpr, dpr)
  return { canvas, ctx }
}

type Panel = { x: number; w: number; color: string; share: number }

export type LoomScene = {
  w: number
  h: number
  dpr: number
  cloth: { x: number; y: number; w: number; h: number; rowH: number; colW: number; cols: number; rows: number }
  spool: { y: number; h: number }
  panels: Panel[]
  woven: HTMLCanvasElement
  bare: HTMLCanvasElement
}

export function buildScene(w: number, h: number, dpr: number, agents: Agent[], shares: number[]): LoomScene {
  const small = w < 300
  const spoolH = Math.min(small ? 46 : 84, h * 0.2)
  const drop = small ? 26 : 40
  const pad = small ? 4 : 14
  const clothW = w - pad * 2
  const clothY = 4 + spoolH + drop
  const clothH = h - clothY - 12
  const cols = Math.round(clothW / (small ? 4.5 : 7))
  const rows = Math.round(clothH / (small ? 4 : 6))
  const colW = clothW / cols
  const rowH = clothH / rows

  const total = shares.reduce((a, b) => a + b, 0)
  let used = 0
  let from = 0
  const panels = agents.map((agent, i) => {
    used += shares[i]!
    const to = i === agents.length - 1 ? cols : Math.round((used / total) * cols)
    const panel = { x: from * colW, w: (to - from) * colW, color: agent.color, share: shares[i]! }
    from = to
    return panel
  })

  const { canvas: woven, ctx } = makeCanvas(clothW, clothH, dpr)
  for (let row = 0; row < rows; row++) {
    const y = clothH - (row + 1) * rowH
    for (let col = 0; col < cols; col++) {
      const x = col * colW
      const mid = x + colW / 2
      const panel = panels.find((p) => mid < p.x + p.w) ?? panels[panels.length - 1]!
      const shows = weftShows(col, row, rows, mid, (row + 0.5) * rowH, clothW, clothH)
      if (shows) weftCell(ctx, x, y, colW + 0.4, rowH + 0.4, panel.color)
      else warpCell(ctx, x, y, colW + 0.4, rowH + 0.4)
    }
  }

  // The empty loom, drawn once: the warp, and faint behind it the drawing the weavers follow.
  const { canvas: bare, ctx: back } = makeCanvas(w, h, dpr)
  back.globalAlpha = 0.13
  back.drawImage(woven, pad, clothY, clothW, clothH)
  back.globalAlpha = 1
  back.fillStyle = 'rgba(255,244,230,.5)'
  for (let col = 0; col < cols; col++) {
    back.fillRect(pad + (col + 0.3) * colW, clothY - 3, Math.max(1, colW * 0.2), clothH + 3)
  }

  return {
    w, h, dpr, woven, bare, panels,
    cloth: { x: pad, y: clothY, w: clothW, h: clothH, rowH, colW, cols, rows },
    spool: { y: 4, h: spoolH },
  }
}

function drawSpool(ctx: Ctx, cx: number, y: number, w: number, h: number, left: number, color: string, turn: number) {
  const flange = Math.max(5, h * 0.11)
  const core = w * 0.24
  const top = y + flange
  const height = h - flange * 2
  ctx.fillStyle = '#d9c7ae'
  ctx.fillRect(cx - core / 2, top, core, height)
  ctx.fillStyle = 'rgba(20,10,50,.2)'
  ctx.fillRect(cx + core * 0.2, top, core * 0.3, height)

  if (left > 0.004) {
    // Thread on a spool fills an area, so the width goes with the square root.
    const body = core + (w * 0.86 - core) * Math.sqrt(left)
    ctx.save()
    ctx.beginPath()
    ctx.roundRect(cx - body / 2, top + 1, body, height - 2, Math.min(5, body * 0.1))
    ctx.clip()
    ctx.fillStyle = color
    ctx.fillRect(cx - body / 2, top, body, height)
    ctx.lineWidth = 1.1
    const step = Math.max(3, h * 0.05)
    const offset = (turn * step * 9) % step
    for (let ly = top - step * 2 + offset; ly < top + height + step; ly += step) {
      ctx.strokeStyle = 'rgba(20,10,50,.26)'
      ctx.beginPath()
      ctx.moveTo(cx - body / 2, ly)
      ctx.lineTo(cx + body / 2, ly + step * 0.8)
      ctx.stroke()
    }
    const shade = ctx.createLinearGradient(cx - body / 2, 0, cx + body / 2, 0)
    shade.addColorStop(0, 'rgba(20,10,50,.22)')
    shade.addColorStop(0.3, 'rgba(255,255,255,.28)')
    shade.addColorStop(0.6, 'rgba(255,255,255,0)')
    shade.addColorStop(1, 'rgba(20,10,50,.34)')
    ctx.fillStyle = shade
    ctx.fillRect(cx - body / 2, top, body, height)
    ctx.restore()
  }

  for (const fy of [y, y + h - flange]) {
    ctx.fillStyle = WARP
    ctx.beginPath()
    ctx.roundRect(cx - w / 2, fy, w, flange, flange / 2)
    ctx.fill()
    ctx.fillStyle = 'rgba(20,10,50,.16)'
    ctx.beginPath()
    ctx.roundRect(cx - w / 2, fy + flange * 0.6, w, flange * 0.4, flange / 4)
    ctx.fill()
  }
}

function thread(ctx: Ctx, color: string, width: number, path: () => void) {
  ctx.lineCap = 'round'
  ctx.beginPath()
  path()
  ctx.strokeStyle = 'rgba(8,12,60,.45)'
  ctx.lineWidth = width + 2
  ctx.stroke()
  ctx.beginPath()
  path()
  ctx.strokeStyle = color
  ctx.lineWidth = width
  ctx.stroke()
}

/** Draw the loom `t` days into the week. */
export function drawLoom(ctx: Ctx, scene: LoomScene, t: number) {
  const { w, h, dpr, cloth, spool, panels, woven, bare } = scene
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0)
  ctx.clearRect(0, 0, w, h)
  const small = w < 300

  ctx.drawImage(bare, 0, 0, w, h)

  const slot = w / panels.length
  const spoolW = Math.min(slot * 0.74, spool.h * 1.02)
  const threadW = small ? 1.8 : 2.6

  panels.forEach((panel, i) => {
    const spent = spentAt(t, panel.share)
    const progress = Math.min(1, spent / panel.share)
    const rowsDone = Math.floor(progress * cloth.rows + 1e-6)
    const doneH = rowsDone * cloth.rowH
    const px = cloth.x + panel.x
    if (doneH > 0) {
      ctx.drawImage(
        woven,
        panel.x * dpr, (cloth.h - doneH) * dpr, panel.w * dpr, doneH * dpr,
        px, cloth.y + cloth.h - doneH, panel.w, doneH,
      )
    }
    const fell = cloth.y + cloth.h - doneH
    const cx = slot * (i + 0.5)
    const running = t > 0 && progress < 1 && spent < 1
    const empty = spent >= 1 && progress < 1

    drawSpool(ctx, cx, spool.y, spoolW, spool.h, 1 - spent, panel.color, spent * 14)

    if (running) {
      const phase = (t * 2.1 + i * 0.37) % 2
      const k = phase < 1 ? phase : 2 - phase
      const eased = 0.5 - Math.cos(k * Math.PI) / 2
      const len = Math.min(small ? 18 : 40, panel.w * 0.5)
      const sx = px + len / 2 + eased * (panel.w - len)
      const sy = fell - (small ? 4 : 7)
      const fromY = spool.y + spool.h - 2
      thread(ctx, panel.color, threadW, () => {
        ctx.moveTo(cx, fromY)
        ctx.bezierCurveTo(cx, fromY + (sy - fromY) * 0.55, sx, sy - (sy - fromY) * 0.4, sx, sy)
      })
      const sh = small ? 6 : 11
      ctx.fillStyle = WARP
      ctx.beginPath()
      ctx.moveTo(sx - len / 2, sy)
      ctx.quadraticCurveTo(sx, sy - sh, sx + len / 2, sy)
      ctx.quadraticCurveTo(sx, sy + sh, sx - len / 2, sy)
      ctx.fill()
      ctx.fillStyle = panel.color
      ctx.beginPath()
      ctx.ellipse(sx, sy, len * 0.2, sh * 0.27, 0, 0, Math.PI * 2)
      ctx.fill()
    }

    if (empty) {
      // The thread ran out: its loose end hangs over the last row.
      const ex = px + panel.w * 0.74
      const d = small ? 0.5 : 1
      thread(ctx, panel.color, threadW, () => {
        ctx.moveTo(ex - 60 * d, fell + 2)
        ctx.bezierCurveTo(ex - 20 * d, fell - 34 * d, ex + 14 * d, fell - 26 * d, ex + 6 * d, fell - 6 * d)
        ctx.bezierCurveTo(ex, fell + 16 * d, ex + 34 * d, fell + 22 * d, ex + 44 * d, fell + 46 * d)
      })
    }
  })

  for (const y of [cloth.y - 7, cloth.y + cloth.h]) {
    ctx.fillStyle = WARP
    ctx.beginPath()
    ctx.roundRect(0, y, w, 8, 4)
    ctx.fill()
  }
}
