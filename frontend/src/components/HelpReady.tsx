import { age, fullWhen } from '../proposing'

/** A need_help ticket whose pull request changed: say what changed, as plain text. */
export function HelpReady({ ready }: { ready: { summary: string; at: string } }) {
  return (
    <div className="note note-ready">
      <p className="note-title">This may be ready to continue</p>
      <p className="note-text">
        {ready.summary}
        {ready.at !== '' && (
          <>
            {' '}
            <time dateTime={ready.at} title={fullWhen(ready.at)}>{age(ready.at) || ready.at}</time>
          </>
        )}
      </p>
    </div>
  )
}
