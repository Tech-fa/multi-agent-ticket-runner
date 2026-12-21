// A person's access to a project's GitHub repository (services/repo_access.py on the server). Agents push with
// their person's own GitHub login, so someone without write access must be added on GitHub.

const LABELS: Record<string, { text: string; title: string; warn: boolean }> = {
  write: { text: 'Can push on GitHub', title: 'Has write access to the repository.', warn: false },
  read: {
    text: 'Read only on GitHub',
    title: 'Can only read the repository: their agent cannot push. Add them as a collaborator with write access on GitHub.',
    warn: true,
  },
  none: {
    text: 'No GitHub access',
    title: 'Has no access to the repository: their agent cannot clone or push. Add them as a collaborator with write access on GitHub.',
    warn: true,
  },
  unknown: { text: 'GitHub access unknown', title: 'GitHub could not be asked just now.', warn: false },
}

export function GitHubAccess({ level }: { level?: string }) {
  const label = LABELS[level ?? '']
  if (label === undefined) return null
  return <span className={label.warn ? 'chip chip-access-missing' : 'chip chip-access'} title={label.title}>{label.text}</span>
}
