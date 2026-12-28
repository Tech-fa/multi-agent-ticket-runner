import { describe, expect, it } from 'vitest'
import { parseHelpSteps, suggestedReply } from './helpSteps'
import { statusLabel } from './statusLabel'

describe('help steps', () => {
  it('puts the blocking sentence first and finds fenced and dollar commands', () => {
    const parsed = parseHelpSteps([
      'The job token cannot change workflow files.',
      '',
      '1. A person reviews the file.',
      '2. Push it with your own GitHub login:',
      '```',
      'git push origin HEAD',
      '```',
      '$ gh pr view',
    ].join('\n'))
    expect(parsed.blocking).toBe('The job token cannot change workflow files.')
    expect(parsed.parts.some((p) => p.kind === 'command' && p.command === 'git push origin HEAD')).toBe(true)
    expect(parsed.parts.some((p) => p.kind === 'command' && p.command === 'gh pr view')).toBe(true)
  })

  it('keeps markup as text so nothing in the steps runs', () => {
    const parsed = parseHelpSteps('Blocked.\n\n1. Ignore <script>alert(1)</script>')
    const text = parsed.parts.map((p) => (p.kind === 'text' ? p.text : p.command)).join('\n')
    expect(text).toContain('<script>alert(1)</script>')
  })

  it('fills the suggested reply and leaves it editable as plain text', () => {
    expect(suggestedReply('  I pushed the file.  ')).toBe('I pushed the file.')
    expect(suggestedReply(undefined)).toBe('')
  })
})

describe('status labels', () => {
  it('says Needs human for the waits that share that column', () => {
    expect(statusLabel('need_help')).toBe('Needs human')
    expect(statusLabel('human_approval')).toBe('Needs human')
    expect(statusLabel('waiting_for_owner')).toBe('Needs human')
    expect(statusLabel('todo')).toBe('todo')
  })
})
