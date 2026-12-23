// project.php: create a project, or edit its settings, skills and knowledge, style page, and delete it.

import { useEffect, useState, type FormEvent } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useNavigate, useParams } from 'react-router-dom'
import { api, messageOf, seg } from '../api'
import { BudgetCard } from '../components/Budget'
import { DesignCard } from '../components/Design'
import { Avatar, Shell } from '../components/Shell'
import { useSession, useTitle } from '../hooks'
import { useFlash } from '../flashContext'
import type { ExportFile, GitHubView, JoinRequest, Member, Project, ProjectDetail, ProjectDocument, Sharing, SkillContent } from '../types'
import { useRun } from '../useRun'
import { GitHubAccess } from '../components/GitHubAccess'
import { useDesign } from '../design'
import { NewProjectForm } from './NewProject'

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
  const hash = useLocation().hash
  const loaded = isNew || detail.data !== undefined
  // The board's Needs you rows and setup buttons land on #members and #design. Those sections
  // appear only after the project loads, and later cards keep shifting the page.
  useEffect(() => {
    if (!loaded || !hash.startsWith('#')) {
      return
    }
    const id = decodeURIComponent(hash.slice(1))
    const scroll = () => {
      document.getElementById(id)?.scrollIntoView({ block: 'start' })
    }
    scroll()
    const timers = [50, 200, 500].map((ms) => window.setTimeout(scroll, ms))
    return () => {
      for (const timer of timers) {
        window.clearTimeout(timer)
      }
    }
  }, [hash, loaded])

  return (
    <Shell projectId={isNew ? 0 : projectId} section={isNew ? 'new' : 'project'} ownFlash>
      <main className="page">
        <h1>{isNew ? 'New project' : 'Project settings'}</h1>
        <PageFlash />
        {!isNew && <p className="lede">A project is one GitHub repository and one board. Skills are instructions the agent follows. The knowledge hub is what the agent reads so it understands the project. Both are saved with the project and handed to the agent as files.</p>}
        {detail.data && !canEdit && <p className="hint">You are a member of this project. Its owners change these settings.</p>}
        {!isNew && detail.isPending && <p className="hint">Loading…</p>}
        {!isNew && detail.isError && <p className="error" role="alert">{messageOf(detail.error)}</p>}
        {isNew && <NewProjectForm />}
        {detail.data && (
          <>
            <ProjectForm key={'p' + detail.data.project.id + detail.data.project.updated_at} project={detail.data.project} checkouts={detail.data.checkouts} readOnly={!canEdit} isAdmin={isAdmin} />
            {canEdit && <SharingCard projectId={projectId} />}
            <BudgetCard projectId={projectId} />
            {canEdit && <MemberList projectId={projectId} isAdmin={isAdmin} />}
            <GitHubPanel projectId={projectId} canEdit={canEdit} />
            <DesignCard projectId={projectId} />
            {canEdit && <ExportPanel projectId={projectId} />}
            <Documents projectId={projectId} documents={detail.data.documents} readOnly={!canEdit} />
            <StylePage key={'s' + detail.data.style.length} projectId={projectId} style={detail.data.style} url={detail.data.style_page_url} readOnly={!canEdit} />
            {isAdmin && <DeleteProject projectId={projectId} />}
          </>
        )}
      </main>
    </Shell>
  )
}

/** Owners see who is in their project and decide who joins it. The admin sets roles on the Admin page. */
function MemberList({ projectId, isAdmin }: { projectId: number; isAdmin: boolean }) {
  const members = useQuery({
    queryKey: ['members', projectId],
    queryFn: () => api.get<{ members: Member[] }>(`/api/projects/${projectId}/members`),
  })
  const list = members.data?.members ?? []
  return (
    <section className="editor" id="members">
      <h2>Members</h2>
      <JoinRequests projectId={projectId} />
      {members.isError && <p className="error" role="alert">{messageOf(members.error)}</p>}
      {members.isSuccess && list.length === 0 && <p className="hint">No approved members yet.</p>}
      {list.length > 0 && (
        <ul className="rows member-list">
          {list.map((m) => (
            <li key={m.user.id}>
              <Avatar user={m.user} />
              <span className="grow"><strong>{m.user.login}</strong>{m.user.name !== '' && m.user.name !== m.user.login && <span className="hint"> · {m.user.name}</span>}</span>
              <span className="chip">{m.role}</span>
              <GitHubAccess level={m.github_access} />
              {m.since !== '' && <span className="hint">since <time dateTime={m.since}>{m.since.slice(0, 10)}</time></span>}
            </li>
          ))}
        </ul>
      )}
      <p className="hint">
        {isAdmin
          ? <>Approve people and change roles on the <Link to="/admin">Admin page</Link>.</>
          : 'You approve people who ask to join. The admin sets who is an owner.'}
      </p>
    </section>
  )
}

/** Requests to join this project, for its owners to decide. */
function JoinRequests({ projectId }: { projectId: number }) {
  const requests = useQuery({
    queryKey: ['requests', projectId],
    queryFn: () => api.get<{ requests: JoinRequest[] }>(`/api/projects/${projectId}/requests`),
  })
  const { run, busy } = useRun()
  const list = requests.data?.requests ?? []
  if (requests.isError) return <p className="error" role="alert">{messageOf(requests.error)}</p>
  if (list.length === 0) return null
  const decide = (id: number, verb: 'approve' | 'reject') =>
    run(() => api.post(`/api/projects/${projectId}/requests/${id}/${verb}`, {}))
  return (
    <>
      <h3>Asking to join</h3>
      <ul className="rows member-list">
        {list.map((r) => (
          <li key={r.id}>
            <Avatar user={r.user} />
            <span className="grow">
              <strong>{r.user.login}</strong> <GitHubAccess level={r.github_access} />
              {(r.github_access === 'read' || r.github_access === 'none') && (
                <><br /><span className="hint">Add {r.user.login} to {r.github_repo} with write access on GitHub, or their agent gets no work.</span></>
              )}
              {r.note !== '' && <><br /><span className="pre-line">{r.note}</span></>}
            </span>
            <button type="button" disabled={busy} onClick={() => void decide(r.id, 'approve')}>Approve</button>
            <button type="button" className="danger" disabled={busy} onClick={() => void decide(r.id, 'reject')}>Reject</button>
          </li>
        ))}
      </ul>
      <h3>Members</h3>
    </>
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

function ProjectForm({ project, checkouts = [], readOnly = false, isAdmin = false }: { project?: Project; checkouts?: ProjectDetail['checkouts']; readOnly?: boolean; isAdmin?: boolean }) {
  const [fields, setFields] = useState({
    name: project?.name ?? '',
    key_prefix: project?.key_prefix ?? 'T',
    directory: project?.directory ?? '',
    base_branch: project?.base_branch ?? 'main',
    checkout_skill: project?.checkout_skill ?? '',
    cypress_directory: project?.cypress_directory ?? '',
    needs_design: project?.needs_design ?? true,
    human_interview: project?.human_interview ?? false,
    testing_branch: project?.testing_branch ?? '',
    github_repo: project?.github_repo ?? '',
    review_threshold: String(project?.review_threshold ?? 3),
  })
  const { run, busy } = useRun()
  const navigate = useNavigate()
  const flash = useFlash()
  const set = (name: keyof typeof fields) => (e: { target: { value: string } }) => setFields((f) => ({ ...f, [name]: e.target.value }))
  // Directory, checkout skill and Cypress directory are for a checkout on the server, from before agents worked
  // on their own computers. A GitHub project never uses them, so they stay folded away unless already in use.
  const legacyInUse = fields.directory !== '' || fields.checkout_skill !== '' || fields.cypress_directory !== ''

  async function submit(event: FormEvent) {
    event.preventDefault()
    const body = { ...fields, review_threshold: Number(fields.review_threshold) }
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
      <h2>{project === undefined ? 'Create' : 'Repository and board'}</h2>
      <form className="edit" onSubmit={(e) => void submit(e)}>
        <fieldset className="plain" disabled={readOnly}>
        <div className="editor-grid">
          <label htmlFor="name">Name
            <input id="name" maxLength={80} required value={fields.name} onChange={set('name')} />
          </label>
          <label htmlFor="prefix">Ticket prefix
            <input id="prefix" maxLength={10} value={fields.key_prefix} onChange={set('key_prefix')} />
          </label>
          <label className="span-2" htmlFor="github-repo">GitHub repository
            <input id="github-repo" placeholder="owner/name" value={fields.github_repo} onChange={set('github_repo')} />
          </label>
          <label htmlFor="base">Base branch
            <input id="base" value={fields.base_branch} onChange={set('base_branch')} />
          </label>
          <label htmlFor="review-threshold">Review threshold
            <input id="review-threshold" type="number" min={1} max={50} required value={fields.review_threshold} onChange={set('review_threshold')} />
          </label>
          <label className="check span-2" htmlFor="needs-design">
            <input id="needs-design" type="checkbox" checked={fields.needs_design} onChange={(e) => setFields((f) => ({ ...f, needs_design: e.target.checked }))} />
            This project has a UI and starts with a design theme
          </label>
          <label className="check span-2" htmlFor="human-interview">
            <input id="human-interview" type="checkbox" checked={fields.human_interview}
              onChange={(e) => setFields((f) => ({ ...f, human_interview: e.target.checked }))} />
            Allow human interview: agents open pull requests against a testing branch before merging to the base branch
          </label>
          {fields.human_interview && (
            <label className="span-2" htmlFor="testing-branch">Testing branch
              <input id="testing-branch" required value={fields.testing_branch} onChange={set('testing_branch')} placeholder="testing" />
            </label>
          )}
        </div>
        {isAdmin && <details className="spec" open={legacyInUse && fields.github_repo === ''}>
          <summary>Legacy: a checkout on the server{fields.github_repo === '' ? '' : ' (not used: this project has a GitHub repository)'}</summary>
          <p className="hint">Only for a project with no GitHub repository, run by an agent on the server itself. Projects linked to GitHub leave these empty: each person&apos;s agent works in its own checkout.</p>
          <div className="editor-grid">
            <label className="span-2" htmlFor="directory">Directory
              <input id="directory" placeholder="/path/to/checkout" value={fields.directory} onChange={set('directory')} />
            </label>
            <label className="span-2" htmlFor="checkout-skill">Checkout skill
              <input id="checkout-skill" placeholder=".cursor/skills/project/SKILL.md" value={fields.checkout_skill} onChange={set('checkout_skill')} />
            </label>
            <label className="span-2" htmlFor="cypress-directory">Cypress tests directory
              <input id="cypress-directory" placeholder="/path/to/project-cypress (optional)" value={fields.cypress_directory} onChange={set('cypress_directory')} />
            </label>
          </div>
          <p className="hint">The directory is the checkout the agent edits. The checkout skill is a path inside that directory. Leave it empty to skip the check that the branch changes it.</p>
          {checkouts.map((c) => (
            <p key={c.field} className={c.problem === '' ? 'hint' : 'banner'}>
              {c.label}: {c.problem === '' ? 'pull requests go to ' + c.host + ', with the token in its origin URL.' : 'it ' + c.problem + '.'}
            </p>
          ))}
          <p className="hint">Pull requests go to the host of each checkout&apos;s origin remote, GitHub or Bitbucket, with the token that origin URL carries. Set it with <code>git remote set-url origin https://x-token-auth:TOKEN@bitbucket.org/WORKSPACE/REPO.git</code> or <code>https://x-access-token:TOKEN@github.com/OWNER/REPO.git</code>.</p>
          <p className="hint">The Cypress tests directory is a separate checkout, outside the project directory. When it is set, every ticket that can be fully tested in a browser gets Cypress specs written from its requirements, and the report runs them before the ticket can go to review.</p>
        </details>}
        </fieldset>
        {!isAdmin && <p className="hint">You need write access to the repository on GitHub: the server checks it with GitHub before it links the project. Everyone who joins needs write access too, since their agent pushes with their own GitHub login.</p>}
        <p className="hint">The GitHub repository is <code>owner/name</code>. The server reads it through its GitHub App, which must be installed on it, and never writes to it. The review threshold is how many pull requests may wait for review before agents review first.</p>
        <p className="hint">With a design theme, the first ticket is the design (a starter theme or one written from your description, under Design below), and other tickets wait until it is merged. Untick it for projects with no UI, such as an API or a library.</p>
        {!readOnly && <button type="submit" disabled={busy}>{project === undefined ? 'Create project' : 'Save'}</button>}
      </form>
    </section>
  )
}

function SharingCard({ projectId }: { projectId: number }) {
  const sharing = useQuery({
    queryKey: ['sharing', projectId],
    queryFn: () => api.get<Sharing>(`/api/projects/${projectId}/sharing`),
  })
  const { run, busy } = useRun()
  const data = sharing.data
  const publicUrl = data?.public_url || (typeof window !== 'undefined' ? window.location.origin + `/projects/${projectId}/board` : '')

  async function copy(text: string) {
    try {
      await navigator.clipboard.writeText(text)
    } catch {
      // The address is still on the page to copy by hand.
    }
  }

  return (
    <section className="editor" id="sharing">
      <h2>Public board</h2>
      {sharing.isError && <p className="error" role="alert">{messageOf(sharing.error)}</p>}
      {data && (
        <>
          <label className="check" htmlFor="public-board">
            <input
              id="public-board"
              type="checkbox"
              checked={data.public_board}
              disabled={busy}
              onChange={(e) => void run(() => api.put(`/api/projects/${projectId}/public-board`, { enabled: e.target.checked }))}
            />
            Public board
          </label>
          {data.public_board && (
            <p className="share-row">
              <code>{data.public_url || publicUrl}</code>
              <button type="button" className="secondary" onClick={() => void copy(data.public_url || publicUrl)}>Copy</button>
            </p>
          )}
          <p className="hint">Visitors see the project name, the column names and counts, and each ticket&apos;s key, title and priority.</p>
          <h2>Share a view-only link</h2>
          {data.share_url === '' ? (
            <button type="button" disabled={busy} onClick={() => void run(() => api.post(`/api/projects/${projectId}/share-link`))}>Create link</button>
          ) : (
            <>
              <p className="share-row">
                <code>{data.share_url}</code>
                <button type="button" className="secondary" onClick={() => void copy(data.share_url)}>Copy</button>
              </p>
              <p className="share-actions">
                <button type="button" disabled={busy} onClick={() => void run(() => api.post(`/api/projects/${projectId}/share-link/replace`))}>Replace link</button>
                <button type="button" className="danger" disabled={busy} onClick={() => void run(() => api.del(`/api/projects/${projectId}/share-link`))}>Turn off</button>
              </p>
            </>
          )}
        </>
      )}
    </section>
  )
}

function when(iso: string): string {
  if (iso === '') {
    return 'never'
  }
  const date = new Date(iso)
  return Number.isNaN(date.getTime()) ? iso : date.toLocaleString()
}

function GitHubPanel({ projectId, canEdit }: { projectId: number; canEdit: boolean }) {
  const view = useQuery({
    queryKey: ['project-github', projectId],
    queryFn: () => api.get<GitHubView>(`/api/projects/${projectId}/github`),
    refetchOnWindowFocus: false,
  })
  const { run, busy } = useRun()
  const [open, setOpen] = useState('')
  const data = view.data

  return (
    <section className="editor" id="github">
      <h2>GitHub</h2>
      {view.isPending && <p className="hint">Loading…</p>}
      {view.isError && <p className="error" role="alert">{messageOf(view.error)}</p>}
      {data && (
        <>
          {data.github_repo === '' ? (
            <p className="hint">No GitHub repository yet. {canEdit ? 'Set it above.' : 'An owner sets it.'}</p>
          ) : (
            <p>
              <a href={'https://github.com/' + data.github_repo} target="_blank" rel="noopener noreferrer">{data.github_repo}</a>
              {data.default_branch !== '' && <span className="hint"> (default branch {data.default_branch}; work starts from {data.base_branch})</span>}
            </p>
          )}
          {!data.app_configured && <p className="banner">The GitHub App is not configured on this server. See docs/github-app.md.</p>}
          {data.app_configured && data.github_repo !== '' && !data.installed && (
            <p className="banner">
              The GitHub App is not installed on {data.github_repo}.{' '}
              {data.install_url !== '' && <a href={data.install_url} target="_blank" rel="noopener noreferrer">Install the GitHub App</a>}
            </p>
          )}
          {data.github_repo !== '' && (
            <>
              <h3>ticket-runner.yml</h3>
              <p className="hint">
                Last checked: {when(data.config.checked_at)}
                {data.config.sha !== '' ? ' · blob ' + data.config.sha.slice(0, 10) : ' · no file in the repository, so the defaults apply'}
              </p>
              {data.config.error !== '' && <pre className="evidence config-error" role="alert">{data.config.error}</pre>}
              {data.config.warnings.map((w) => <p key={w} className="hint">{w}</p>)}
              {data.config.json !== null && <pre className="evidence">{JSON.stringify(data.config.json, null, 2)}</pre>}
              {canEdit && (
                <p><button type="button" className="secondary" disabled={busy} onClick={() => void run(() => api.post(`/api/projects/${projectId}/github/refresh`))}>Refresh</button></p>
              )}
              <h3>Skills</h3>
              <p className="hint">Read-only copies of the skill files ticket-runner.yml names, from the base branch. Agents change them in their pull requests.</p>
              {data.skills.length === 0 && <p className="hint">No skill files found.</p>}
              <ul className="skill-list">
                {data.skills.map((s) => (
                  <li key={s.path}>
                    <button type="button" className="link" aria-expanded={open === s.path} onClick={() => setOpen(open === s.path ? '' : s.path)}>{s.path}</button>
                    <span className="hint"> {s.kind === 'always' ? 'always' : 'when relevant'} · {Math.max(1, Math.round(s.size / 1024))} KB</span>
                    {open === s.path && <SkillViewer projectId={projectId} path={s.path} />}
                  </li>
                ))}
              </ul>
            </>
          )}
        </>
      )}
    </section>
  )
}

function SkillViewer({ projectId, path }: { projectId: number; path: string }) {
  const skill = useQuery({
    queryKey: ['project-skill', projectId, path],
    queryFn: () => api.get<SkillContent>(`/api/projects/${projectId}/skills/${path.split('/').map(seg).join('/')}`),
    refetchOnWindowFocus: false,
  })
  if (skill.isPending) {
    return <p className="hint">Loading…</p>
  }
  if (skill.isError) {
    return <p className="error" role="alert">{messageOf(skill.error)}</p>
  }
  // Shown as text: the markdown is never turned into HTML.
  return <pre className="evidence skill-text">{skill.data.content}</pre>
}

function ExportPanel({ projectId }: { projectId: number }) {
  const [files, setFiles] = useState<ExportFile[] | null>(null)
  const { run, busy } = useRun()

  async function preview() {
    const result = await run(() => api.get<{ files: ExportFile[] }>(`/api/projects/${projectId}/export`))
    if (result !== undefined) {
      setFiles(result.files)
    }
  }

  return (
    <section className="editor" id="export">
      <h2>Export to repo</h2>
      <p className="hint">The skills, knowledge hub and style page held here, as files to add to the repository, plus a first ticket-runner.yml built from these settings. The server never writes to GitHub: commit them in a pull request (a later <code>trun export</code> does this).</p>
      <p>
        <a className="button-link" href={`/api/projects/${projectId}/export?format=zip`} download>Download zip</a>{' '}
        <button type="button" className="secondary" disabled={busy} onClick={() => void preview()}>Preview files</button>
      </p>
      {files !== null && files.map((f) => (
        <details key={f.path} className="spec">
          <summary>{f.path}</summary>
          <pre className="evidence skill-text">{f.content}</pre>
        </details>
      ))}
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
  const design = useDesign(projectId).data?.design
  const repoPage = design?.state === 'ready' && design.html_url ? design.html_url : ''

  if (repoPage !== '' && design) {
    // The repository's design page is this project's look; the stored style page is only the fallback.
    return (
      <section className="editor" id="style">
        <h2>Style page</h2>
        <p className="hint">This project's look is the repository's design page, <code>{design.path}</code>, read from the base branch. Agents change it in pull requests.</p>
        <p><a href={repoPage} target="_blank" rel="noopener noreferrer">Open the design page in a new tab</a></p>
        {/* The page's own scripts run, with an opaque origin: it cannot reach this app. */}
        <iframe className="style-preview" title="Design page" src={repoPage} sandbox="allow-scripts"></iframe>
        {style !== '' && <p className="hint">The style page stored here is no longer used for this project. Remove it, or keep it for reference.</p>}
        {!readOnly && style !== '' && (
          <form className="delete" onSubmit={(e) => { e.preventDefault(); void run(() => api.del(`/api/projects/${projectId}/style`)) }}>
            <label className="check"><input type="checkbox" required checked={confirm} onChange={(e) => setConfirm(e.target.checked)} /> Remove the stored style page</label>
            <button type="submit" className="danger" disabled={busy}>Remove style page</button>
          </form>
        )}
      </section>
    )
  }

  return (
    <section className="editor" id="style">
      <h2>Style page <span className="hint">(optional)</span></h2>
      <p className="hint">For a project without a GitHub repository. With one, the design page in the repository (Design above) is the look instead. One HTML page that shows how this project looks: colours, type, spacing, components and screen layouts. The agent reads it before it builds any UI and makes its work match. Edit it here; every ticket started after you save uses the new version. Leave it empty if the project has no UI.</p>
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
