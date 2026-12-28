import { CopyCommand } from './CopyCommand'
import { Linkified } from './Linkified'
import { parseHelpSteps } from '../helpSteps'

/** Steps first, then the attempt history folded. Commands are text with a copy button. */
export function NeedHelp({ steps, note, compact }: { steps: string; note: string; compact?: boolean }) {
  const hasSteps = steps.trim() !== ''
  const parsed = hasSteps ? parseHelpSteps(steps) : null

  return (
    <div className={'need-help' + (compact ? ' need-help-compact' : '')}>
      {parsed && (
        <div className="note note-blocked">
          <p className="note-title">What you need to do</p>
          {parsed.blocking !== '' && <p className="note-text">{parsed.blocking}</p>}
          {parsed.parts.map((part, i) => (
            part.kind === 'command'
              ? <CopyCommand key={i} command={part.command} />
              : <p key={i} className="note-text need-help-step">{part.text}</p>
          ))}
        </div>
      )}
      {note !== '' && (
        hasSteps ? (
          <details className="need-help-history">
            <summary>Attempt history</summary>
            <p className="note-text"><Linkified text={note} /></p>
          </details>
        ) : (
          <div className="note note-blocked">
            <p className="note-title">Needs human</p>
            <p className="note-text"><Linkified text={note} /></p>
          </div>
        )
      )}
    </div>
  )
}
