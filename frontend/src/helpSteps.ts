/** Parse "What you need to do" into text and copyable commands. Commands never run by themselves. */

export type HelpPart = { kind: 'text'; text: string } | { kind: 'command'; command: string }

const FENCE = /^```/

export function parseHelpSteps(steps: string): { blocking: string; parts: HelpPart[] } {
  const text = steps.replace(/\r\n/g, '\n').replace(/\r/g, '\n')
  const lines = text.split('\n')
  const blocking = (lines[0] ?? '').trim()
  const rest = lines.slice(1).join('\n').replace(/^\n+/, '')
  return { blocking, parts: splitParts(rest) }
}

function splitParts(text: string): HelpPart[] {
  if (text.trim() === '') {
    return []
  }
  const parts: HelpPart[] = []
  const lines = text.split('\n')
  let buf: string[] = []
  let i = 0

  const flush = () => {
    const piece = buf.join('\n').replace(/^\n+/, '').replace(/\n+$/, '')
    if (piece !== '') {
      parts.push({ kind: 'text', text: piece })
    }
    buf = []
  }

  while (i < lines.length) {
    const line = lines[i]
    if (FENCE.test(line.trim())) {
      flush()
      i += 1
      const cmd: string[] = []
      while (i < lines.length && !FENCE.test(lines[i].trim())) {
        cmd.push(lines[i])
        i += 1
      }
      if (i < lines.length) {
        i += 1
      }
      const command = cmd.join('\n').trim()
      if (command !== '') {
        parts.push({ kind: 'command', command })
      }
      continue
    }
    const dollar = line.match(/^\s*\$\s+(.+)$/)
    if (dollar) {
      flush()
      parts.push({ kind: 'command', command: dollar[1] })
      i += 1
      continue
    }
    buf.push(line)
    i += 1
  }
  flush()
  return parts
}

export function suggestedReply(helpReply: string | undefined): string {
  return (helpReply ?? '').trim()
}
