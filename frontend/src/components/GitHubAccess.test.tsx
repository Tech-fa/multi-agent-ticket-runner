import { renderToStaticMarkup } from 'react-dom/server'
import { describe, expect, it } from 'vitest'
import { GitHubAccess } from './GitHubAccess'

const chip = (level: string, appMayWrite?: boolean) => renderToStaticMarkup(<GitHubAccess level={level} appMayWrite={appMayWrite} />)

describe('GitHubAccess', () => {
  it.each(['read', 'none'])('is neutral for "%s" when the App may write', (level) => {
    const html = chip(level, true)
    expect(html).toContain('class="chip chip-access"')
    expect(html).toContain('>Works through the GitHub App<')
    expect(html).toContain('only needed for work outside trun')
    expect(html).not.toContain('cannot')
  })

  it.each([false, undefined])('warns when the App may write is %s', (appMayWrite) => {
    expect(chip('read', appMayWrite)).toBe(
      '<span class="chip chip-access-missing" title="Can only read the repository: their agent cannot push. Add them as a collaborator with write access on GitHub.">Read only on GitHub</span>',
    )
    expect(chip('none', appMayWrite)).toBe(
      '<span class="chip chip-access-missing" title="Has no access to the repository: their agent cannot clone or push. Add them as a collaborator with write access on GitHub.">No GitHub access</span>',
    )
  })

  it.each([true, false, undefined])('keeps "write" and "unknown" when the App may write is %s', (appMayWrite) => {
    expect(chip('write', appMayWrite)).toBe('<span class="chip chip-access" title="Has write access to the repository.">Can push on GitHub</span>')
    expect(chip('unknown', appMayWrite)).toBe('<span class="chip chip-access" title="GitHub could not be asked just now.">GitHub access unknown</span>')
  })
})
