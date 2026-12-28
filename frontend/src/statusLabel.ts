/** Words shown for a stored ticket status. `need_help` is Needs human; blocked is only a dependency wait. */
export function statusLabel(status: string): string {
  if (status === 'need_help') {
    return 'Needs human'
  }
  if (status === 'waiting_for_owner') {
    return 'Waiting for GitHub approval'
  }
  return status.replace(/_/g, ' ')
}
