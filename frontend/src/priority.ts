/** Saved priority values stay must / should / could; the web app shows these labels. */
export const PRIORITY_LABELS: Record<string, string> = {
  must: 'Must have',
  should: 'Should have',
  could: 'Could have',
}

export function priorityLabel(priority: string): string {
  return PRIORITY_LABELS[priority] ?? priority
}

export function priorityChoices(choices: Record<string, string>): Record<string, string> {
  return Object.fromEntries(Object.entries(choices).map(([value, label]) => [value, PRIORITY_LABELS[value] ?? label]))
}
