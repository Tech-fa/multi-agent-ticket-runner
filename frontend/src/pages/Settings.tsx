// project.php: create a project, or edit its settings, skills and knowledge, style page, and delete it.

import { useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Navigate, useNavigate, useParams } from 'react-router-dom'
import { api, messageOf } from '../api'
import { Shell } from '../components/Shell'
import { useSession, useTitle } from '../hooks'
import { useFlash } from '../flashContext'
import type { Project, ProjectDetail, ProjectDocument } from '../types'
import { useRun } from '../useRun'

export function SettingsPage() {
  const projectId = Number(useParams().id ?? 0)
  const isNew = !(projectId > 0)
  const detail = useQuery({
    queryKey: ['project', projectId],
    queryFn: () => api.get<ProjectDetail>(`/api/projects/${projectId}`),
    enabled: !isNew,
    refetchOnWindowFocus: false,
  })
  const session = useSession()
  useTitle(isNew ? 'New project' : detail.data?.project.name ?? '')
  const canEdit = detail.data?.project.can_edit ?? false
  const isAdmin = session.data?.user?.role === 'admin'

  if (isNew && session.data && !isAdmin) {
    // Only the admin creates projects.
    return <Navigate to="/" replace />
  }

  return (
    <Shell projectId={isNew ? 0 : projectId} section={isNew ? 'new' : 'project'} ownFlash>
      <main className="page">
        <h1>{isNew ? 'New project' : 'Project settings'}</h1>
        <PageFlash />
        <p className="lede">A project is one directory and one board. Skills are instructions the agent follows. The knowledge hub is what the agent reads so it understands the project. Both are saved with the project and handed to the agent as files.</p>
        {detail.data && !canEdit && <p className="hint">You are a member of this project. Its owners change these settings.</p>}
        {!isNew && detail.isPending && <p className="hint">Loading…</p>}
        {!isNew && detail.isError && <p className="error" role="alert">{messageOf(detail.error)}</p>}
        {isNew && <ProjectForm key="new" />}
        {detail.data && (
          <>
            <ProjectForm key={'p' + detail.data.project.id + detail.data.project.updated_at} project={detail.data.project} checkouts={detail.data.checkouts} readOnly={!canEdit} />
            <Documents projectId={projectId} documents={detail.data.documents} readOnly={!canEdit} />
            <StylePage key={'s' + detail.data.style.length} projectId={projectId} style={detail.data.style} url={detail.data.style_page_url} readOnly={!canEdit} />
            {isAdmin && <DeleteProject projectId={projectId} />}
          </>
        )}
      </main>
    </Shell>
  )
}

function PageFlash() {
  const { notice, error } = useFlash()
  return (
    <>
      {error !== '' && <p className="error" role="alert">{error}</p>}
      {notice !== '' && <p className="notice" role="status">{notice}</p>}
    </>
  )
}

function ProjectForm({ project, checkouts = [], readOnly = false }: { project?: Project; checkouts?: ProjectDetail['checkouts']; readOnly?: boolean }) {
  const [fields, setFields] = useState({
    name: project?.name ?? '',
    key_prefix: project?.key_prefix ?? 'T',
    directory: project?.directory ?? '',
    base_branch: project?.base_branch ?? 'main',
    checkout_skill: project?.checkout_skill ?? '',
    cypress_directory: project?.cypress_directory ?? '',
    parallel: String(project?.parallel ?? 1),
    auto_approve: project?.auto_approve ?? false,
  })
  const { run, busy } = useRun()
  const navigate = useNavigate()
  const flash = useFlash()
  const set = (name: keyof typeof fields) => (e: { target: { value: string } }) => setFields((f) => ({ ...f, [name]: e.target.value }))

  async function submit(event: FormEvent) {
    event.preventDefault()
    const body = { ...fields, parallel: Number(fields.parallel) }
    if (project === undefined) {
      const result = await run(() => api.post<{ project: Project; notice: string }>('/api/projects', body))
      if (result !== undefined) {
        flash.showNotice(result.notice)
        navigate(`/projects/${result.project.id}/board`)
      }
      return
    }
    await run(() => api.put(`/api/projects/${project.id}`, body))
  }

  return (
    <section className="editor" id="settings">
      <h2>{project === undefined ? 'Create' : 'Directory and board'}</h2>
      <form className="edit" onSubmit={(e) => void submit(e)}>
        <fieldset className="plain" disabled={readOnly}>
        <div className="editor-grid">
          <label htmlFor="name">Name
            <input id="name" maxLength={80} required value={fields.name} onChange={set('name')} />
          </label>
          <label htmlFor="prefix">Ticket prefix
            <input id="prefix" maxLength={10} value={fields.key_prefix} onChange={set('key_prefix')} />
          </label>
          <label className="span-2" htmlFor="directory">Directory
            <input id="directory" placeholder="/path/to/checkout" value={fields.directory} onChange={set('directory')} />
          </label>
          <label htmlFor="base">Base branch
            <input id="base" value={fields.base_branch} onChange={set('base_branch')} />
          </label>
          <label htmlFor="checkout-skill">Checkout skill
            <input id="checkout-skill" placeholder=".cursor/skills/project/SKILL.md" value={fields.checkout_skill} onChange={set('checkout_skill')} />
          </label>
          <label className="span-2" htmlFor="cypress-directory">Cypress tests directory
            <input id="cypress-directory" placeholder="/path/to/project-cypress (optional)" value={fields.cypress_directory} onChange={set('cypress_directory')} />
          </label>
          <label htmlFor="parallel-limit">Tickets at a time
            <input id="parallel-limit" type="number" min={1} max={8} required value={fields.parallel} onChange={set('parallel')} />
          </label>
          <label className="check span-2" htmlFor="auto-approve">
            <input id="auto-approve" type="checkbox" checked={fields.auto_approve} onChange={(e) => setFields((f) => ({ ...f, auto_approve: e.target.checked }))} />
            Auto-approve finished tickets
          </label>
        </div>
        </fieldset>
        <p className="hint">The directory is the checkout the agent edits. The checkout skill is a path inside that directory. Leave it empty to skip the check that the branch changes it. The agent still reads the skills and knowledge below.</p>
        <p className="hint">Auto-approve merges a ticket's pull request as soon as its checks pass, and marks the ticket done. Leave it off and the ticket waits in review until the pull request is approved.</p>
        <p className="hint">Tickets at a time is how many of this project's tickets can run together. Each one works in its own worktree. When the ticket is done, that branch is merged into the project directory and the worktree is removed. A ticket still waits until every dependency is done.</p>
        {checkouts.map((c) => (
          <p key={c.field} className={c.problem === '' ? 'hint' : 'banner'}>
            {c.label}: {c.problem === '' ? 'pull requests go to ' + c.host + ', with the token in its origin URL.' : 'it ' + c.problem + '.'}
          </p>
        ))}
        <p className="hint">Pull requests go to the host of each checkout's origin remote, GitHub or Bitbucket, with the token that origin URL carries. Set it with <code>git remote set-url origin https://x-token-auth:TOKEN@bitbucket.org/WORKSPACE/REPO.git</code> or <code>https://x-access-token:TOKEN@github.com/OWNER/REPO.git</code>.</p>
        <p className="hint">The Cypress tests directory is a separate checkout, outside the project directory. When it is set, every ticket that can be fully tested in a browser gets Cypress specs written from its requirements, and the report runs them before the ticket can go to review. Leave it empty to skip Cypress for this project.</p>
        {!readOnly && <button type="submit" disabled={busy}>{project === undefined ? 'Create project' : 'Save'}</button>}
      </form>
    </section>
  )
}

function Documents({ projectId, documents, readOnly }: { projectId: number; documents: ProjectDocument[]; readOnly: boolean }) {
  return (
    <section className="editor" id="documents">
      <h2>Skills and knowledge</h2>
      {documents.length === 0 && <p className="hint">No documents yet.</p>}
      {readOnly
        ? documents.map((doc) => (
            <details key={doc.id} className="spec">
              <summary>{doc.title} <span className="hint">({doc.role === 'skill' ? 'Skill' : 'Knowledge'})</span></summary>
              <pre className="evidence">{doc.body}</pre>
            </details>
          ))
        : documents.map((doc) => <DocumentForm key={doc.id + doc.updated_at} projectId={projectId} doc={doc} />)}
      {!readOnly && (
        <>
          <h2>Add a document</h2>
          <DocumentForm key={'new' + documents.length} projectId={projectId} />
        </>
      )}
    </section>
  )
}

function DocumentForm({ projectId, doc }: { projectId: number; doc?: ProjectDocument }) {
  const [title, setTitle] = useState(doc?.title ?? '')
  const [role, setRole] = useState<string>(doc?.role ?? 'skill')
  const [body, setBody] = useState(doc?.body ?? '')
  const [confirm, setConfirm] = useState(false)
  const { run, busy } = useRun()
  const id = doc ? String(doc.id) : 'new'

  function save(event: FormEvent) {
    event.preventDefault()
    const payload = { title, role, body }
    void run(() => (doc ? api.put(`/api/projects/${projectId}/documents/${doc.id}`, payload) : api.post(`/api/projects/${projectId}/documents`, payload)))
  }

  return (
    <>
      <form className={doc ? 'edit doc' : 'edit'} onSubmit={save}>
        <div className="editor-grid">
          <label htmlFor={'title-' + id}>Title
            <input id={'title-' + id} maxLength={120} required value={title} onChange={(e) => setTitle(e.target.value)} />
          </label>
          <label htmlFor={'role-' + id}>Kind
            <select id={'role-' + id} value={role} onChange={(e) => setRole(e.target.value)}>
              <option value="skill">Skill</option>
              <option value="knowledge">Knowledge</option>
            </select>
          </label>
          <label className="span-2" htmlFor={'body-' + id}>Text
            <textarea id={'body-' + id} rows={doc ? 12 : 8} value={body} onChange={(e) => setBody(e.target.value)} />
          </label>
        </div>
        <button type="submit" disabled={busy}>{doc ? 'Save document' : 'Add document'}</button>
      </form>
      {doc && (
        <form
          className="delete"
          onSubmit={(e) => { e.preventDefault(); void run(() => api.del(`/api/projects/${projectId}/documents/${doc.id}`, { confirm: 'yes' })) }}
        >
          <label className="check"><input type="checkbox" required checked={confirm} onChange={(e) => setConfirm(e.target.checked)} /> Delete {doc.title}</label>
          <button type="submit" className="danger" disabled={busy}>Delete document</button>
        </form>
      )}
    </>
  )
}

function StylePage({ projectId, style, url, readOnly }: { projectId: number; style: string; url: string; readOnly: boolean }) {
  const [text, setText] = useState(style)
  const [confirm, setConfirm] = useState(false)
  const { run, busy } = useRun()

  return (
    <section className="editor" id="style">
      <h2>Style page <span className="hint">(optional)</span></h2>
      <p className="hint">One HTML page that shows how this project looks: colours, type, spacing, components and screen layouts. The agent reads it before it builds any UI and makes its work match. Edit it here; every ticket started after you save uses the new version. Leave it empty if the project has no UI.</p>
      {style !== '' && url !== '' && (
        <>
          <p><a href={url} target="_blank" rel="noopener noreferrer">Open the style page in a new tab</a></p>
          {/* The page's own scripts run, with an opaque origin: it cannot reach this app. */}
          <iframe className="style-preview" title="Style page preview" src={url} sandbox="allow-scripts"></iframe>
        </>
      )}
      {readOnly && style === '' && <p className="hint">This project has no style page.</p>}
      {!readOnly && <form className="edit" onSubmit={(e) => { e.preventDefault(); void run(() => api.put(`/api/projects/${projectId}/style`, { style: text })) }}>
        <label htmlFor="style-body">HTML
          <textarea id="style-body" rows={16} spellCheck={false} className="code" value={text} onChange={(e) => setText(e.target.value)} />
        </label>
        <button type="submit" disabled={busy}>Save style page</button>
      </form>}
      {!readOnly && style !== '' && (
        <form className="delete" onSubmit={(e) => { e.preventDefault(); void run(() => api.del(`/api/projects/${projectId}/style`)) }}>
          <label className="check"><input type="checkbox" required checked={confirm} onChange={(e) => setConfirm(e.target.checked)} /> Remove the style page</label>
          <button type="submit" className="danger" disabled={busy}>Remove style page</button>
        </form>
      )}
    </section>
  )
}

function DeleteProject({ projectId }: { projectId: number }) {
  const [confirm, setConfirm] = useState(false)
  const [busy, setBusy] = useState(false)
  const navigate = useNavigate()
  const client = useQueryClient()
  const flash = useFlash()

  async function remove(event: FormEvent) {
    event.preventDefault()
    setBusy(true)
    try {
      const result = await api.del<{ notice: string }>(`/api/projects/${projectId}`, { confirm: 'yes' })
      flash.showNotice(result.notice)
      // The project is gone: leave its page, then drop its queries rather than refetch them.
      await client.invalidateQueries({ queryKey: ['projects'] })
      navigate('/')
      client.removeQueries({ queryKey: ['project', projectId] })
      client.removeQueries({ queryKey: ['board', projectId] })
    } catch (e) {
      flash.showError(e)
      setBusy(false)
    }
  }

  return (
    <section className="editor">
      <h2>Delete project</h2>
      <p className="hint">You can delete a project after its tickets are gone, and not while one is in progress.</p>
      <form className="delete" onSubmit={(e) => void remove(e)}>
        <label className="check"><input type="checkbox" required checked={confirm} onChange={(e) => setConfirm(e.target.checked)} /> Delete this project</label>
        <button type="submit" className="danger" disabled={busy}>Delete this project</button>
      </form>
    </section>
  )
}
