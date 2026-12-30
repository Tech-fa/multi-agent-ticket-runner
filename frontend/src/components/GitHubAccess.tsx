// A person's access to a project's GitHub repository (services/repo_access.py on the server). When the project's
// GitHub App may write, jobs use the App's token and the person's own access is not used. When it may only read,
// agents push with their person's own GitHub login, so someone without write access must be added on GitHub.

interface Label { text: string; title: string; warn: boolean }

const LABELS: Record<string, Label> = {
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

const THROUGH_APP: Label = {
  text: 'Works through the GitHub App',
  title: "Their agent works through the project's GitHub App. Their own GitHub access is only needed for work outside trun.",
  warn: false,
}

export function GitHubAccess({ level, appMayWrite = false }: { level?: string; appMayWrite?: boolean }) {
  const label = appMayWrite && (level === 'read' || level === 'none') ? THROUGH_APP : LABELS[level ?? '']
  if (label === undefined) return null
  return <span className={label.warn ? 'chip chip-access-missing' : 'chip chip-access'} title={label.title}>{label.text}</span>
}
