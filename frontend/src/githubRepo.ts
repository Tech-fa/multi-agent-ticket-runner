/** Parse a GitHub repository field: owner/name, or a pasted github.com address. */

const REPO_RE = /^[A-Za-z0-9](?:[A-Za-z0-9-]{0,38})\/[A-Za-z0-9._-]{1,100}$/

export function parseGitHubRepo(value: string): string | null {
  let text = value.trim()
  if (text === '') {
    return null
  }
  text = text.replace(/^(?:https?:\/\/)?(?:www\.)?github\.com\//i, '')
  text = text.replace(/^git@github\.com:/i, '')
  text = text.split('?')[0].split('#')[0].replace(/\/+$/, '')
  const parts = text.split('/').filter((p) => p !== '')
  if (parts.length >= 2) {
    let name = parts[1]
    if (name.toLowerCase().endsWith('.git')) {
      name = name.slice(0, -4)
    }
    text = parts[0] + '/' + name
  } else if (text.toLowerCase().endsWith('.git')) {
    text = text.slice(0, -4)
  }
  if (!REPO_RE.test(text)) {
    return null
  }
  const repoName = text.split('/')[1]
  if (repoName === '.' || repoName === '..') {
    return null
  }
  return text
}

/** Name filled in from the repository: acme/shop → Shop. */
export function nameFromRepo(githubRepo: string): string {
  const name = githubRepo.split('/')[1] ?? ''
  if (name === '') {
    return ''
  }
  return name.charAt(0).toUpperCase() + name.slice(1)
}

/** Ticket prefix from the name: Shop → SH. A letter, then letters and digits, at most 10. */
export function prefixFromName(name: string): string {
  const cleaned = name.replace(/[^A-Za-z0-9]/g, '')
  const match = cleaned.match(/[A-Za-z][A-Za-z0-9]*/)
  if (match === null) {
    return 'T'
  }
  return match[0].slice(0, 2).toUpperCase()
}
