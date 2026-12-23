/** Get started checklist: dismissed stays dismissed for this person in this browser. */

const PREFIX = 'trun.getStarted.dismissed.'

export function checklistDismissed(userId: number): boolean {
  try {
    return localStorage.getItem(PREFIX + userId) === '1'
  } catch {
    return false
  }
}

export function dismissChecklist(userId: number): void {
  try {
    localStorage.setItem(PREFIX + userId, '1')
  } catch {
    // Private mode: the checklist can still be hidden for this visit by the caller.
  }
}
