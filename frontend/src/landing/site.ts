/** Copy from the T-run landing page. boardUrl is this server, wherever it is open. */
export const site = {
  name: 'T-run',
  maker: 'Tech FA',
  makerUrl: 'https://tech-fa.ca',
  repoUrl: 'https://github.com/Tech-fa/multi-agent-ticket-runner',
}

export function boardUrl(): string {
  return window.location.origin
}
