/** Design-theme setup banner: dismissed stays dismissed for this person and project in this browser. */

const PREFIX = 'trun.designBanner.dismissed.'

function key(userId: number, projectId: number): string {
  return PREFIX + userId + '.' + projectId
}

export function designBannerDismissed(userId: number, projectId: number): boolean {
  try {
    return localStorage.getItem(key(userId, projectId)) === '1'
  } catch {
    return false
  }
}

export function dismissDesignBanner(userId: number, projectId: number): void {
  try {
    localStorage.setItem(key(userId, projectId), '1')
  } catch {
    // Private mode: the banner can still be hidden for this visit by the caller.
  }
}
