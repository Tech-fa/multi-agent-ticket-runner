const GITHUB_PR = /^https:\/\/github\.com\/[A-Za-z0-9][A-Za-z0-9-]*\/[A-Za-z0-9._-]+\/pull\/([0-9]+)\/?$/

/** A pull request on github.com, or null. Anything else is not opened. */
export function githubPrHref(url: string): string | null {
  const text = url.trim()
  const match = GITHUB_PR.exec(text)
  if (match === null) {
    return null
  }
  return text.replace(/\/$/, '')
}

export function githubPrNumber(href: string): string {
  const match = GITHUB_PR.exec(href)
  return match === null ? href : match[1]
}
