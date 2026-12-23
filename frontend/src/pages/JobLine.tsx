// Who holds a ticket's job: avatar, login, agent, machine, heartbeat age.

import { Avatar } from '../components/Shell'
import { age, fullWhen } from '../proposing'
import type { JobPerson } from '../types'

/** trun beats every 60 s; past this the agent has probably stopped (the server takes the job back when the lease
 *  runs out, JOB_LEASE_SECONDS, 5 minutes by default). */
const STALE_BEAT_MS = 120_000

function beatIsStale(iso: string, now: number = Date.now()): boolean {
  const then = Date.parse(iso)
  return !Number.isNaN(then) && now - then > STALE_BEAT_MS
}

/** "alice is implementing · claude on mbp · heartbeat 2 minutes ago" for whoever holds the job. */
export function JobLine({ who, verb }: { who: JobPerson; verb: string }) {
  const beat = who.last_heartbeat !== '' ? age(who.last_heartbeat) : ''
  const stale = beat !== '' && beatIsStale(who.last_heartbeat)
  const lease = who.lease_expires_at !== '' ? ' The job goes back to the queue when its lease ends (' + fullWhen(who.lease_expires_at) + ').' : ''
  return (
    <p className={stale ? 'job-line stale' : 'job-line'}
       title={stale ? 'No heartbeat for over 2 minutes: the agent or its machine may have stopped.' + lease : undefined}>
      <Avatar user={who} />
      <span>
        <strong>{who.login}</strong> {verb}
        {who.agent !== '' && <> · {who.agent}{(who.model ?? '') !== '' && ' ' + who.model}</>}{who.machine !== '' && <> on {who.machine}</>}
        {beat !== '' && <> · <time dateTime={who.last_heartbeat} title={fullWhen(who.last_heartbeat)}>heartbeat {beat}</time></>}
        {stale && <> · <strong className="stale-flag">no heartbeat</strong></>}
      </span>
    </p>
  )
}
