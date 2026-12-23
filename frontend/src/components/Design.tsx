// A project's design theme (docs/design.md): the Design card on project settings, the banner on the board, and the
// design state the board uses to show other to-do tickets waiting on the design ticket.

import { useState, type FormEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf } from '../api'
import { useDesign, type DesignState, type DesignStateName, type DesignTheme } from '../design'
import { useRun } from '../useRun'
import '../styles/design.css'

const DESCRIPTION_MIN = 10
const DESCRIPTION_MAX = 4000

/** The board's banner: an owner is asked to set up the design of a project with a repository and none yet. */
export function DesignBanner({ projectId, design, canEdit }: { projectId: number; design: DesignState; canEdit: boolean }) {
  if (design.state === 'missing' && design.has_repo) {
    return (
      <p className="banner design-banner" role="status">
        This project has no design theme yet. Agents build UI from <code>{design.path}</code> once it exists.{' '}
        {canEdit
          ? <Link className="button-link" to={`/projects/${projectId}/settings#design`}>Set up the design</Link>
          : <Link to={`/projects/${projectId}/settings#design`}>Propose a design to the owners</Link>}
      </p>
    )
  }
  if (design.state === 'pending' && design.ticket_key) {
    return (
      <p className="notice" role="status">
        The design ticket <Link to={`/projects/${projectId}/board#card-${encodeURIComponent(design.ticket_key)}`}>{design.ticket_key}</Link> goes first.
        Other tickets wait until it is done; reviews and drafts carry on.
      </p>
    )
  }
  return null
}

const STATE_TEXT: Record<DesignStateName, string> = {
  missing: 'No design yet.',
  pending: 'Waiting for the design ticket.',
  ready: 'Ready.',
  skipped: 'Skipped: this project has no UI.',
}

/** Project settings: the design's state, and (owners, or members as a proposal) a theme or a description. */
export function DesignCard({ projectId }: { projectId: number }) {
  const view = useDesign(projectId)
  const data = view.data

  return (
    <section className="editor" id="design">
      <h2>Design</h2>
      <p className="hint">One HTML page in the repository that is this project's look: colours, type, spacing and components. Every agent reads it before it builds UI. The server never writes to the repository: the page arrives in the pull request of a design ticket, which goes before every other ticket.</p>
      {view.isPending && <p className="hint">Loading…</p>}
      {view.isError && <p className="error" role="alert">{messageOf(view.error)}</p>}
      {data && <DesignBody projectId={projectId} design={data.design} canEdit={data.can_edit} />}
    </section>
  )
}

function DesignBody({ projectId, design, canEdit }: { projectId: number; design: DesignState; canEdit: boolean }) {
  const { run, busy } = useRun()
  const [changing, setChanging] = useState(false)
  const base = `/api/projects/${projectId}/design`

  return (
    <>
      <p>
        <span className={'chip design-state design-' + design.state}>{design.state}</span>{' '}
        {STATE_TEXT[design.state]} <span className="hint">Path: <code>{design.path}</code></span>
      </p>
      {design.ticket_key && (
        <p className="hint">
          Design ticket: <Link to={`/projects/${projectId}/board#card-${encodeURIComponent(design.ticket_key)}`}>{design.ticket_key}</Link>
          {design.ticket_status && ' (' + design.ticket_status.replace(/_/g, ' ') + ')'}
          {design.request.theme && <> · starter theme <code>{design.request.theme}</code></>}
        </p>
      )}
      {design.state === 'pending' && design.request.description && (
        <details className="spec"><summary>The described look</summary><p className="design-description">{design.request.description}</p></details>
      )}
      {design.state === 'ready' && design.html_url && (
        <p><a href={design.html_url} target="_blank" rel="noopener noreferrer">Open the design page in a new tab</a> · it is shown under Style page below.</p>
      )}
      {design.state === 'ready' && !design.html_url && (
        <p className="hint">The design ticket is done. The page shows here once the server reads <code>{design.path}</code> from the base branch (Refresh under GitHub).</p>
      )}
      {!design.has_repo && <p className="hint">Set the project's GitHub repository first: the design page is a file in it. Until then the style page below is used.</p>}
      {design.has_repo && design.state !== 'pending' && (canEdit || design.state === 'missing') && (
        design.state === 'missing' || changing
          ? <DesignForm projectId={projectId} canEdit={canEdit} onDone={() => setChanging(false)} />
          : design.state === 'ready' && canEdit && (design.ticket_status === null || design.ticket_status === 'done')
            && <p><button type="button" className="secondary" onClick={() => setChanging(true)}>Change the design</button></p>
      )}
      {canEdit && design.has_repo && (
        <p>
          {design.skipped
            ? <button type="button" className="secondary" disabled={busy} onClick={() => void run(() => api.del(`${base}/skip`))}>Use a design after all</button>
            : design.state !== 'ready' && <button type="button" className="ghost" disabled={busy} onClick={() => void run(() => api.post(`${base}/skip`))}>Skip: this project has no UI</button>}
        </p>
      )}
    </>
  )
}

function DesignForm({ projectId, canEdit, onDone }: { projectId: number; canEdit: boolean; onDone: () => void }) {
  const themes = useQuery({
    queryKey: ['design-themes'],
    queryFn: () => api.get<{ themes: DesignTheme[] }>('/api/design-themes'),
    staleTime: Infinity,
  })
  const [mode, setMode] = useState<'describe' | 'theme'>('describe')
  const [theme, setTheme] = useState('')
  const [description, setDescription] = useState('')
  const { run, busy } = useRun()
  const list = themes.data?.themes ?? []
  const chosen = list.find((t) => t.id === theme) ?? list[0]
  const length = description.trim().length
  const ready = mode === 'theme' ? chosen !== undefined : length >= DESCRIPTION_MIN && length <= DESCRIPTION_MAX

  async function submit(event: FormEvent) {
    event.preventDefault()
    const body = mode === 'theme' ? { theme: chosen?.id } : { description }
    const result = await run(() => api.post(`/api/projects/${projectId}/design`, body))
    if (result !== undefined) {
      onDone()
    }
  }

  return (
    <form className="edit design-form" onSubmit={(e) => void submit(e)}>
      <fieldset className="plain">
        <legend className="visually-hidden">Where the design comes from</legend>
        <label className="check"><input type="radio" name="design-mode" checked={mode === 'describe'} onChange={() => setMode('describe')} /> Describe the look: an agent writes the page</label>
        <label className="check"><input type="radio" name="design-mode" checked={mode === 'theme'} onChange={() => setMode('theme')} /> Start from a starter theme</label>
      </fieldset>
      {mode === 'describe' ? (
        <label htmlFor="design-description">Describe the look
          <textarea
            id="design-description"
            rows={6}
            maxLength={DESCRIPTION_MAX}
            placeholder="Calm and professional. White background, deep green accent, rounded corners, a friendly sans-serif, roomy tables."
            value={description}
            onChange={(e) => setDescription(e.target.value)}
          />
          <span className="hint">{length} of {DESCRIPTION_MAX} characters (at least {DESCRIPTION_MIN}). Colours, mood, type, density, brands it should feel like.</span>
        </label>
      ) : (
        <>
          {themes.isError && <p className="error" role="alert">{messageOf(themes.error)}</p>}
          <div className="design-themes" role="radiogroup" aria-label="Starter themes">
            {list.map((t) => (
              <label key={t.id} className={'design-theme' + (chosen?.id === t.id ? ' chosen' : '')}>
                <input type="radio" name="design-theme" value={t.id} checked={chosen?.id === t.id} onChange={() => setTheme(t.id)} />
                <strong>{t.name}</strong>
                <span className="hint">{t.description}</span>
              </label>
            ))}
          </div>
          {chosen && (
            <iframe key={chosen.id} className="style-preview design-preview" title={chosen.name + ' preview'} src={chosen.preview_url} sandbox="allow-scripts"></iframe>
          )}
        </>
      )}
      <p className="hint">This creates the design ticket at the top of the to-do column. Until it is done, no other ticket of this project is implemented.{!canEdit && ' You are a member: this goes to the owners as a proposal.'}</p>
      <button type="submit" disabled={busy || !ready}>{canEdit ? 'Create the design ticket' : 'Propose this design'}</button>
    </form>
  )
}
