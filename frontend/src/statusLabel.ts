/** Words shown for a stored ticket status. `need_help` and `human_approval` sit in Needs human. */
export function statusLabel(status: string): string {
  if (status === 'need_help' || status === 'human_approval') {
    return 'Needs human'
  }
  if (status === 'waiting_for_owner') {
    return 'Needs human'
  }
  return status.replace(/_/g, ' ')
}
