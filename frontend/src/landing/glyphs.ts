/** Small woven pictures, 26 cells a side. Each returns the thread for a cell: 0 is bare warp, 1 and 2 are colours. */
export type Glyph = (x: number, y: number) => 0 | 1 | 2
export const GLYPH_SIZE = 26

const near = (px: number, py: number, ax: number, ay: number, bx: number, by: number) => {
  const dx = bx - ax
  const dy = by - ay
  const k = Math.max(0, Math.min(1, ((px - ax) * dx + (py - ay) * dy) / (dx * dx + dy * dy || 1)))
  return Math.hypot(px - ax - k * dx, py - ay - k * dy)
}

export const glyphs = {
  // Three tickets cut from one block.
  split: (x, y) => {
    if (x < 3 || x > 22) return 0
    if (y >= 3 && y <= 8) return 1
    if (y >= 10 && y <= 15) return 2
    if (y >= 17 && y <= 22) return 1
    return 0
  },
  // A terminal prompt.
  prompt: (x, y) => {
    if (near(x, y, 5, 6, 12, 12.5) < 1.9 || near(x, y, 12, 12.5, 5, 19) < 1.9) return 1
    return x >= 14 && x <= 21 && y >= 18 && y <= 20 ? 2 : 0
  },
  // Two agents looking at the same thing.
  review: (x, y) => {
    const a = Math.hypot(x - 9, y - 12.5) < 7
    const b = Math.hypot(x - 16, y - 12.5) < 7
    if (a && b) return (x + y) % 2 ? 1 : 2
    return a ? 1 : b ? 2 : 0
  },
  // A branch leaves the main line and comes back to it.
  merge: (x, y) => {
    if (Math.hypot(x - 7, y - 5) < 3.4 || Math.hypot(x - 7, y - 20) < 3.4 || near(x, y, 7, 5, 7, 20) < 1.2) return 1
    return Math.hypot(x - 19, y - 12.5) < 3.4 || near(x, y, 19, 12.5, 8, 19) < 1.2 || near(x, y, 19, 12.5, 8, 6) < 1.2 ? 2 : 0
  },
} satisfies Record<string, Glyph>

export type GlyphName = keyof typeof glyphs
