import { describe, expect, it } from 'vitest'
import { renderKnowledgeMarkdown } from './knowledgeMarkdown'

const opts = { projectId: 7, folder: 'docs/knowledge/', pagePath: 'docs/knowledge/tickets.md' }

describe('knowledge Markdown safety', () => {
  it('shows none of a script, an onerror attribute, or a javascript: link', () => {
    const source = [
      '# Tickets',
      '',
      '<script>alert(1)</script>',
      '',
      '<img src="x" onerror="alert(1)">',
      '',
      '[click me](javascript:alert(1))',
      '',
      'Safe [docs](https://example.com/docs) and [other page](notifications.md).',
    ].join('\n')
    const html = renderKnowledgeMarkdown(source, opts)
    expect(html.toLowerCase()).not.toContain('<script')
    expect(html.toLowerCase()).not.toContain('onerror')
    expect(html.toLowerCase()).not.toContain('javascript:')
    expect(html).toContain('https://example.com/docs')
    expect(html).toContain('/projects/7/knowledge/docs/knowledge/notifications.md')
  })

  it('drops images from other servers and keeps a relative image', () => {
    const html = renderKnowledgeMarkdown('![remote](https://evil.example/x.png)\n\n![local](diagram.png)\n', opts)
    expect(html).not.toContain('https://evil.example/x.png')
    expect(html).toContain('src="diagram.png"')
  })
})
