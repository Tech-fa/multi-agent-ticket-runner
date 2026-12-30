// Project settings, split into sections with their own addresses. /projects/new still creates a project.

import { useEffect, useState, type FormEvent, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, Navigate, useLocation, useNavigate, useParams } from 'react-router-dom'
import { api, messageOf, seg } from '../api'
import { BudgetCard } from '../components/Budget'
import { ConfirmDialog, RejectJoinDialog } from '../components/ConfirmDialog'
import { ContributionsCard } from '../components/Contributions'
import { DesignCard } from '../components/Design'
import { Avatar, Shell } from '../components/Shell'
import { useSession, useTitle } from '../hooks'
import { useFlash } from '../flashContext'
import type { ExportFile, GitHubView, Invitation, JoinRequest, Member, Project, ProjectDetail, ProjectDocument, Sharing, SkillContent } from '../types'
import { useRun } from '../useRun'
import { GitHubAccess } from '../components/GitHubAccess'
import { useDesign } from '../design'
import { NewProjectForm } from './NewProject'

const SECTIONS = [
  { id: 'general', label: 'General' },
  { id: 'members', label: 'Members' },
  { id: 'contributions', label: 'Contributions' },
  { id: 'budget', label: 'Budget' },
  { id: 'github', label: 'GitHub' },
  { id: 'design', label: 'Design' },
  { id: 'instructions', label: 'Agent instructions' },
  { id: 'advanced', label: 'Advanced' },
] as const

type SettingsSection = (typeof SECTIONS)[number]['id']

/** Old in-page hashes, including the board's /settings#members and /settings#design. */
const HASH_SECTION: Record<string, SettingsSection> = {
  settings: 'general',
  sharing: 'general',
  members: 'members',
  contributions: 'contributions',
  budget: 'budget',
  github: 'github',
  design: 'design',
  documents: 'instructions',
  skills: 'instructions',
  instructions: 'instructions',
  export: 'advanced',
  style: 'advanced',
  checkout: 'advanced',
  advanced: 'advanced',
}

function sectionPath(projectId: number, section: SettingsSection): string {
  return section === 'general' ? `/projects/${projectId}/settings` : `/projects/${projectId}/settings/${section}`
}

function parseSection(raw: string | undefined): SettingsSection | null {
  if (raw === undefined || raw === '' || raw === 'general') {
    return 'general'
  }
  return SECTIONS.some((s) => s.id === raw) ? (raw as SettingsSection) : null
}

export function SettingsPage() {
  const projectId = Number(useParams().id ?? 0)
  const isNew = !(projectId > 0)
  const sectionParam = useParams().section
  const location = useLocation()
  const navigate = useNavigate()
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
  const section = parseSection(sectionParam)
  const requests = useQuery({
    queryKey: ['requests', projectId],
    queryFn: () => api.get<{ requests: JoinRequest[] }>(`/api/projects/${projectId}/requests`),
    enabled: !isNew && canEdit,
  })
  const joinCount = requests.data?.requests.length ?? 0

  useEffect(() => {
    if (isNew || !location.hash.startsWith('#')) {
      return
    }
    const mapped = HASH_SECTION[decodeURIComponent(location.hash.slice(1))]
    if (mapped) {
      navigate(sectionPath(projectId, mapped), { replace: true })
    }
  }, [isNew, location.hash, navigate, projectId])

  if (isNew) {
    return (
      <Shell projectId={0} section="new" ownFlash>
        <main className="page">
          <h1>New project</h1>
          <PageFlash />
          <NewProjectForm />
        </main>
      </Shell>
    )
  }

  if (section === null) {
    return <Navigate to={sectionPath(projectId, 'general')} replace />
  }

  if (sectionParam === 'general') {
    return <Navigate to={sectionPath(projectId, 'general')} replace />
  }

  return (
    <Shell projectId={projectId} section="settings" ownFlash>
      <main className="page settings-page">
        <h1>Settings</h1>
        <PageFlash />
        {detail.data && !canEdit && (
          <p className="hint">You are a member of this project. Owners change these settings. Sections you can read are shown read-only, except Budget, which is yours to set.</p>
        )}
        {!detail.isPending && detail.isError && <p className="error" role="alert">{messageOf(detail.error)}</p>}
        {detail.isPending && <p className="hint">Loading…</p>}
        {detail.data && (
          <div className="settings-layout">
            <nav className="settings-nav" aria-label="Settings sections">
              {SECTIONS.map((item) => (
                <Link
                  key={item.id}
                  to={sectionPath(projectId, item.id)}
                  aria-current={section === item.id ? 'page' : undefined}
                >
                  {item.label}
                  {item.id === 'members' && joinCount > 0 && (
                    <span className="tab-badge" aria-label={joinCount === 1 ? '1 join request' : joinCount + ' join requests'}>{joinCount}</span>
                  )}
                </Link>
              ))}
            </nav>
            <div className="settings-section">
              {section === 'general' && (
                <>
                  <ProjectForm
                    key={'p' + detail.data.project.id + detail.data.project.updated_at}
                    project={detail.data.project}
                    readOnly={!canEdit}
                    isAdmin={isAdmin}
                  />
                  {canEdit && <SharingCard projectId={projectId} hidden={detail.data.project.hidden} />}
                </>
              )}
              {section === 'members' && <MemberList projectId={projectId} isAdmin={isAdmin} canEdit={canEdit} joinCount={joinCount} />}
              {section === 'contributions' && <ContributionsCard projectId={projectId} />}
              {section === 'budget' && <BudgetCard projectId={projectId} />}
              {section === 'github' && <GitHubPanel projectId={projectId} canEdit={canEdit} />}
              {section === 'design' && <DesignCard projectId={projectId} />}
              {section === 'instructions' && (
                <Documents projectId={projectId} documents={detail.data.documents} readOnly={!canEdit} />
              )}
              {section === 'advanced' && (
                <>
                  {canEdit && <ExportPanel projectId={projectId} />}
                  {isAdmin && (
                    <CheckoutForm
                      key={'c' + detail.data.project.id + detail.data.project.updated_at}
                      project={detail.data.project}
                      checkouts={detail.data.checkouts}
                    />
                  )}
                  <StylePage
                    key={'s' + detail.data.style.length}
                    projectId={projectId}
                    style={detail.data.style}
                    url={detail.data.style_page_url}
                    readOnly={!canEdit}
                  />
                  {isAdmin && <DeleteProject projectId={projectId} projectName={detail.data.project.name} />}
                </>
              )}
            </div>
          </div>
        )}
      </main>
    </Shell>
  )
}

function ReadOnlyNote({ show }: { show: boolean }) {
  if (!show) {
    return null
  }
  return <p className="settings-readonly" role="status">Read-only</p>
}

/** Owners see who is in their project and decide who joins it. Members see the list. The admin sets roles on the Admin page. */
function MemberList({ projectId, isAdmin, canEdit, joinCount }: { projectId: number; isAdmin: boolean; canEdit: boolean; joinCount: number }) {
  const members = useQuery({
    queryKey: ['members', projectId],
    queryFn: () => api.get<{ members: Member[] }>(`/api/projects/${projectId}/members`),
  })
  const list = members.data?.members ?? []
  return (
    <section className="editor" id="members">
      <h2>
        Members
        {joinCount > 0 && <span className="tab-badge" aria-label={joinCount === 1 ? '1 join request' : joinCount + ' join requests'}>{joinCount}</span>}
      </h2>
      {!canEdit && <ReadOnlyNote show />}
      {canEdit && <JoinRequests projectId={projectId} />}
      {members.isError && <p className="error" role="alert">{messageOf(members.error)}</p>}
      {members.isSuccess && list.length === 0 && <p className="hint">No approved members yet.</p>}
      {list.length > 0 && (
        <ul className="rows member-list">
          {list.map((m) => (
            <li key={m.user.id}>
              <Avatar user={m.user} />
              <span className="grow"><strong>{m.user.login}</strong>{m.user.name !== '' && m.user.name !== m.user.login && <span className="hint"> · {m.user.name}</span>}</span>
              <span className="chip">{m.role}</span>
              <GitHubAccess level={m.github_access} appMayWrite={m.app_may_write} />
              {m.since !== '' && <span className="hint">since <time dateTime={m.since}>{m.since.slice(0, 10)}</time></span>}
            </li>
          ))}
        </ul>
      )}
      {canEdit && <Invitations projectId={projectId} />}
      <p className="hint">
        {isAdmin
          ? <>Approve people and change roles on the <Link to="/admin">Admin page</Link>.</>
          : canEdit
            ? 'You approve people who ask to join, and invite others. The admin sets who is an owner.'
            : 'The owners approve people who ask to join. The admin sets who is an owner.'}
      </p>
    </section>
  )
}

/** Invite a person by GitHub username, and the invitations nobody answered yet. Owners and the admin only. */
function Invitations({ projectId }: { projectId: number }) {
  const invitations = useQuery({
    queryKey: ['invitations', projectId],
    queryFn: () => api.get<{ invitations: Invitation[] }>(`/api/projects/${projectId}/invitations`),
  })
  const [login, setLogin] = useState('')
  const { run, busy } = useRun()
  const list = invitations.data?.invitations ?? []

  async function submit(event: FormEvent) {
    event.preventDefault()
    const result = await run(() => api.post(`/api/projects/${projectId}/invitations`, { login }))
    if (result !== undefined) {
      setLogin('')
    }
  }

  return (
    <>
      <h3>Invite a person</h3>
      <form className="edit" onSubmit={(e) => void submit(e)}>
        <label htmlFor="invite-login">GitHub username
          <input id="invite-login" required maxLength={100} autoComplete="off" autoCapitalize="none" spellCheck={false} value={login} onChange={(e) => setLogin(e.target.value)} />
          <FieldHint>They join as a member when they accept. A member&apos;s agent downloads the project&apos;s code, also when the person has no access to the repository on GitHub.</FieldHint>
        </label>
        <button type="submit" disabled={busy || login.trim() === ''}>Invite</button>
      </form>
      {invitations.isError && <p className="error" role="alert">{messageOf(invitations.error)}</p>}
      {list.length > 0 && (
        <>
          <h3>Open invitations</h3>
          <ul className="rows member-list">
            {list.map((i) => (
              <li key={i.id}>
                <Avatar user={i} />
                <span className="grow">
                  <strong>{i.login}</strong>
                  <span className="hint"> · invited by {i.invited_by} on <time dateTime={i.created_at}>{i.created_at.slice(0, 10)}</time></span>
                  {!i.may_sign_in && (
                    <><br /><span className="hint">Not on this server&apos;s sign-in allowlist. The server&apos;s admin must add {i.login} before they can sign in.</span></>
                  )}
                </span>
                <button type="button" className="secondary" aria-label={'Cancel the invitation of ' + i.login} disabled={busy} onClick={() => void run(() => api.del(`/api/projects/${projectId}/invitations/${i.id}`))}>Cancel</button>
              </li>
            ))}
          </ul>
        </>
      )}
    </>
  )
}

/** Requests to join this project, for its owners to decide. */
function JoinRequests({ projectId }: { projectId: number }) {
  const requests = useQuery({
    queryKey: ['requests', projectId],
    queryFn: () => api.get<{ requests: JoinRequest[] }>(`/api/projects/${projectId}/requests`),
  })
  const list = requests.data?.requests ?? []
  if (requests.isError) return <p className="error" role="alert">{messageOf(requests.error)}</p>
  if (list.length === 0) return null
  return (
    <>
      <h3>Asking to join</h3>
      <ul className="rows member-list">
        {list.map((r) => <JoinRequestRow key={r.id} projectId={projectId} request={r} />)}
      </ul>
      <h3>Members</h3>
    </>
  )
}

function JoinRequestRow({ projectId, request }: { projectId: number; request: JoinRequest }) {
  const { run, busy } = useRun()
  const flash = useFlash()
  const client = useQueryClient()
  const [confirmReject, setConfirmReject] = useState(false)
  return (
    <li>
      <Avatar user={request.user} />
      <span className="grow">
        <strong>{request.user.login}</strong> <GitHubAccess level={request.github_access} appMayWrite={request.app_may_write} />
        {!request.app_may_write && (request.github_access === 'read' || request.github_access === 'none') && (
          <><br /><span className="hint">Add {request.user.login} to {request.github_repo} with write access on GitHub, or their agent gets no work.</span></>
        )}
        {request.note !== '' && <><br /><span className="pre-line">{request.note}</span></>}
      </span>
      <button type="button" disabled={busy} onClick={() => void run(() => api.post(`/api/projects/${projectId}/requests/${request.id}/approve`, {}))}>Approve</button>
      <button type="button" className="danger" disabled={busy} onClick={() => setConfirmReject(true)}>Reject</button>
      {confirmReject && (
        <RejectJoinDialog
          login={request.user.login}
          projectName={request.project_name}
          onClose={() => setConfirmReject(false)}
          onReject={async (reason) => {
            const result = await api.post<{ notice: string }>(`/api/projects/${projectId}/requests/${request.id}/reject`, { note: reason })
            flash.showNotice(result.notice)
            await client.invalidateQueries()
          }}
        />
      )}
    </li>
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

function FieldHint({ children }: { children: ReactNode }) {
  return <span className="hint">{children}</span>
}

function ProjectForm({ project, checkouts = [], readOnly = false, isAdmin = false }: { project?: Project; checkouts?: ProjectDetail['checkouts']; readOnly?: boolean; isAdmin?: boolean }) {
  const creating = project === undefined
  const [fields, setFields] = useState({
    name: project?.name ?? '',
    key_prefix: project?.key_prefix ?? 'T',
    directory: project?.directory ?? '',
    base_branch: project?.base_branch ?? 'main',
    checkout_skill: project?.checkout_skill ?? '',
    cypress_directory: project?.cypress_directory ?? '',
    needs_design: project?.needs_design ?? true,
    agents_direct: project?.agents_direct ?? false,
    human_interview: project?.human_interview ?? false,
    hidden: project?.hidden ?? false,
    testing_branch: project?.testing_branch ?? '',
    github_repo: project?.github_repo ?? '',
    review_threshold: String(project?.review_threshold ?? 3),
  })
  const { run, busy } = useRun()
  const navigate = useNavigate()
  const flash = useFlash()
  const set = (name: keyof typeof fields) => (e: { target: { value: string } }) => setFields((f) => ({ ...f, [name]: e.target.value }))
  const legacyInUse = fields.directory !== '' || fields.checkout_skill !== '' || fields.cypress_directory !== ''

  async function submit(event: FormEvent) {
    event.preventDefault()
    const general = {
      name: fields.name,
      key_prefix: fields.key_prefix,
      github_repo: fields.github_repo,
      base_branch: fields.base_branch,
      review_threshold: Number(fields.review_threshold),
      needs_design: fields.needs_design,
      agents_direct: fields.agents_direct,
      human_interview: fields.human_interview,
      testing_branch: fields.testing_branch,
    }
    if (project === undefined) {
      const body = isAdmin
        ? { ...general, directory: fields.directory, checkout_skill: fields.checkout_skill, cypress_directory: fields.cypress_directory }
        : general
      const result = await run(() => api.post<{ project: Project; notice: string }>('/api/projects', body))
      if (result !== undefined) {
        flash.showNotice(result.notice)
        navigate(`/projects/${result.project.id}/board`)
      }
      return
    }
    // Sent only when it was changed here, so a page opened earlier cannot show a project that was hidden since.
    await run(() => api.put(`/api/projects/${project.id}`, fields.hidden === project.hidden ? general : { ...general, hidden: fields.hidden }))
  }

  return (
    <section className="editor" id="settings">
      <h2>{creating ? 'Create' : 'General'}</h2>
      <ReadOnlyNote show={readOnly} />
      <form className="edit" onSubmit={(e) => void submit(e)}>
        <fieldset className="plain" disabled={readOnly}>
        <div className="editor-grid">
          <label htmlFor="name">Name
            <input id="name" maxLength={80} required value={fields.name} onChange={set('name')} />
          </label>
          <label htmlFor="prefix">Ticket prefix
            <input id="prefix" maxLength={10} value={fields.key_prefix} onChange={set('key_prefix')} />
            <FieldHint>A letter, then letters and digits. Tickets are numbered from this, like SH-1.</FieldHint>
          </label>
          <label className="span-2" htmlFor="github-repo">GitHub repository
            <input id="github-repo" placeholder="owner/name" value={fields.github_repo} onChange={set('github_repo')} />
            <FieldHint>
              The repository is <code>owner/name</code>. The server reads it through its GitHub App, which must be installed on it. Jobs get a short-lived token for this repository when the App may write.
              {!isAdmin && ' You need write access: the server checks it with GitHub before it links the project.'}
            </FieldHint>
          </label>
          <label htmlFor="base">Base branch
            <input id="base" value={fields.base_branch} onChange={set('base_branch')} />
            <FieldHint>Pull requests target this branch. Work starts from it.</FieldHint>
          </label>
          <label htmlFor="review-threshold">Start reviewing when this many pull requests wait
            <input id="review-threshold" type="number" min={1} max={50} required value={fields.review_threshold} onChange={set('review_threshold')} />
            <FieldHint>How many pull requests may wait for review before agents review first.</FieldHint>
          </label>
          <div className="span-2">
            <label className="check" htmlFor="needs-design">
              <input id="needs-design" type="checkbox" checked={fields.needs_design} onChange={(e) => setFields((f) => ({ ...f, needs_design: e.target.checked }))} />
              This project has a UI and starts with a design theme
            </label>
            <FieldHint>With a design theme, the first ticket is the design, and other tickets wait until it is merged. Untick it for projects with no UI, such as an API or a library.</FieldHint>
          </div>
          {!creating && (
            <div className="span-2">
              <label className="check" htmlFor="agents-direct">
                <input id="agents-direct" type="checkbox" checked={fields.agents_direct} onChange={(e) => setFields((f) => ({ ...f, agents_direct: e.target.checked }))} />
                Owners&apos; agents may change tickets directly
              </label>
              <FieldHint>Off by default. In a project with more than one member, a ticket or requirement written with a trun token is a proposal until an owner approves it in the browser. Turn this on to let owners&apos; agents apply those changes at once.</FieldHint>
            </div>
          )}
          <div className="span-2">
            <label className="check" htmlFor="human-interview">
              <input id="human-interview" type="checkbox" checked={fields.human_interview}
                onChange={(e) => setFields((f) => ({ ...f, human_interview: e.target.checked }))} />
              Test on a separate branch before merging
            </label>
            <FieldHint>When this is on, people try the testing branch before work lands on the base branch.</FieldHint>
          </div>
          {fields.human_interview && (
            <label className="span-2" htmlFor="testing-branch">Testing branch
              <input id="testing-branch" required value={fields.testing_branch} onChange={set('testing_branch')} placeholder="testing" />
              <FieldHint>The branch agents open pull requests against while this is on.</FieldHint>
            </label>
          )}
          {project !== undefined && (
            <div className="span-2">
              <label className="check" htmlFor="hidden">
                <input id="hidden" type="checkbox" checked={fields.hidden} onChange={(e) => setFields((f) => ({ ...f, hidden: e.target.checked }))} />
                Hide this project
              </label>
              <FieldHint>Only its members, the people you invite and the server&apos;s admin can see that it exists. Nobody can ask to join it.</FieldHint>
              {fields.hidden && !readOnly && <HideEffects projectId={project.id} saved={project.hidden} />}
            </div>
          )}
        </div>
        {creating && isAdmin && <details className="spec" open={legacyInUse && fields.github_repo === ''}>
          <summary>Legacy: a checkout on the server{fields.github_repo === '' ? '' : ' (not used: this project has a GitHub repository)'}</summary>
          <p className="hint">Only for a project with no GitHub repository, run by an agent on the server itself. Projects linked to GitHub leave these empty: each person&apos;s agent works in its own checkout.</p>
          <div className="editor-grid">
            <label className="span-2" htmlFor="directory">Directory
              <input id="directory" placeholder="/path/to/checkout" value={fields.directory} onChange={set('directory')} />
              <FieldHint>The checkout the agent edits.</FieldHint>
            </label>
            <label className="span-2" htmlFor="checkout-skill">Checkout skill
              <input id="checkout-skill" placeholder="AGENTS.md" value={fields.checkout_skill} onChange={set('checkout_skill')} />
              <FieldHint>A path inside that directory. Leave it empty to skip the check that the branch changes it.</FieldHint>
            </label>
            <label className="span-2" htmlFor="cypress-directory">Cypress tests directory
              <input id="cypress-directory" placeholder="/path/to/project-cypress (optional)" value={fields.cypress_directory} onChange={set('cypress_directory')} />
              <FieldHint>A separate checkout, outside the project directory. When it is set, browser tickets get Cypress specs, and the report runs them before review.</FieldHint>
            </label>
          </div>
          {checkouts.map((c) => (
            <p key={c.field} className={c.problem === '' ? 'hint' : 'banner'}>
              {c.label}: {c.problem === '' ? 'pull requests go to ' + c.host + ', with the token in its origin URL.' : 'it ' + c.problem + '.'}
            </p>
          ))}
        </details>}
        </fieldset>
        {!readOnly && <button type="submit" disabled={busy}>{creating ? 'Create project' : 'Save'}</button>}
      </form>
    </section>
  )
}

/** What hiding does to the public board and the share link, shown before it is saved. */
function HideEffects({ projectId, saved }: { projectId: number; saved: boolean }) {
  const sharing = useQuery({
    queryKey: ['sharing', projectId],
    queryFn: () => api.get<Sharing>(`/api/projects/${projectId}/sharing`),
  })
  const { run, busy } = useRun()
  return (
    <>
      {!saved && (
        <p className="banner" role="status">
          {sharing.data?.public_board
            ? 'The public board is on. Saving turns it off.'
            : 'A hidden project cannot have a public board.'}
        </p>
      )}
      {(sharing.data?.share_url ?? '') !== '' && (
        <div className="banner">
          <p>This project has a view-only share link. It keeps working while the project is hidden: anyone with the link can read the board.</p>
          <p><button type="button" className="secondary" disabled={busy} onClick={() => void run(() => api.del(`/api/projects/${projectId}/share-link`))}>Turn off the share link</button></p>
        </div>
      )}
    </>
  )
}

function CheckoutForm({ project, checkouts }: { project: Project; checkouts: ProjectDetail['checkouts'] }) {
  const [fields, setFields] = useState({
    directory: project.directory,
    checkout_skill: project.checkout_skill,
    cypress_directory: project.cypress_directory,
  })
  const { run, busy } = useRun()
  const set = (name: keyof typeof fields) => (e: { target: { value: string } }) => setFields((f) => ({ ...f, [name]: e.target.value }))
  const legacyInUse = fields.directory !== '' || fields.checkout_skill !== '' || fields.cypress_directory !== ''

  async function submit(event: FormEvent) {
    event.preventDefault()
    await run(() => api.put(`/api/projects/${project.id}`, {
      directory: fields.directory,
      checkout_skill: fields.checkout_skill,
      cypress_directory: fields.cypress_directory,
    }))
  }

  return (
    <section className="editor" id="checkout">
      <h2>Server checkout</h2>
      <form className="edit" onSubmit={(e) => void submit(e)}>
        <details className="spec" open={legacyInUse && project.github_repo === ''}>
          <summary>Legacy: a checkout on the server{project.github_repo === '' ? '' : ' (not used: this project has a GitHub repository)'}</summary>
          <p className="hint">Only for a project with no GitHub repository, run by an agent on the server itself. Projects linked to GitHub leave these empty: each person&apos;s agent works in its own checkout.</p>
          <div className="editor-grid">
            <label className="span-2" htmlFor="directory">Directory
              <input id="directory" placeholder="/path/to/checkout" value={fields.directory} onChange={set('directory')} />
              <FieldHint>The checkout the agent edits.</FieldHint>
            </label>
            <label className="span-2" htmlFor="checkout-skill">Checkout skill
              <input id="checkout-skill" placeholder="AGENTS.md" value={fields.checkout_skill} onChange={set('checkout_skill')} />
              <FieldHint>A path inside that directory. Leave it empty to skip the check that the branch changes it.</FieldHint>
            </label>
            <label className="span-2" htmlFor="cypress-directory">Cypress tests directory
              <input id="cypress-directory" placeholder="/path/to/project-cypress (optional)" value={fields.cypress_directory} onChange={set('cypress_directory')} />
              <FieldHint>A separate checkout, outside the project directory. When it is set, browser tickets get Cypress specs, and the report runs them before review.</FieldHint>
            </label>
          </div>
          {checkouts.map((c) => (
            <p key={c.field} className={c.problem === '' ? 'hint' : 'banner'}>
              {c.label}: {c.problem === '' ? 'pull requests go to ' + c.host + ', with the token in its origin URL.' : 'it ' + c.problem + '.'}
            </p>
          ))}
          <p className="hint">Pull requests go to the host of each checkout&apos;s origin remote, GitHub or Bitbucket, with the token that origin URL carries. Set it with <code>git remote set-url origin https://x-token-auth:TOKEN@bitbucket.org/WORKSPACE/REPO.git</code> or <code>https://x-access-token:TOKEN@github.com/OWNER/REPO.git</code>.</p>
        </details>
        <button type="submit" disabled={busy}>Save</button>
      </form>
    </section>
  )
}

function SharingCard({ projectId, hidden }: { projectId: number; hidden: boolean }) {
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
              disabled={busy || hidden}
              onChange={(e) => void run(() => api.put(`/api/projects/${projectId}/public-board`, { enabled: e.target.checked }))}
            />
            Public board
          </label>
          <p className="hint">Visitors see the project name, the column names and counts, and each ticket&apos;s key, title and priority.</p>
          {hidden && <p className="hint">This project is hidden, so it cannot have a public board.</p>}
          {data.public_board && (
            <p className="share-row">
              <code>{data.public_url || publicUrl}</code>
              <button type="button" className="secondary" onClick={() => void copy(data.public_url || publicUrl)}>Copy</button>
            </p>
          )}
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
      <ReadOnlyNote show={!canEdit} />
      {view.isPending && <p className="hint">Loading…</p>}
      {view.isError && <p className="error" role="alert">{messageOf(view.error)}</p>}
      {data && (
        <>
          {data.github_repo === '' ? (
            <p className="hint">No GitHub repository yet. {canEdit ? <Link to={sectionPath(projectId, 'general')}>Set it in General</Link> : 'An owner sets it.'}</p>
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
          {data.app_configured && data.installed && data.github_repo !== '' && data.app_may_write && (
            <p className="hint">Agents use a short-lived token for this repository.</p>
          )}
          {data.app_configured && data.installed && data.github_repo !== '' && !data.app_may_write && (
            <p className="hint">
              Agents use each person's own GitHub token. On GitHub, open the App installation for {data.github_repo} and
              set Contents and Pull requests to Read and write, then accept the new permissions.
            </p>
          )}
          {data.github_repo !== '' && data.knowledge?.missing && (
            <div className="banner">
              <p>Agents have no description of this project.</p>
              {canEdit && data.knowledge.can_add && (
                <p>
                  <button type="button" disabled={busy} onClick={() => void run(() => api.post(`/api/projects/${projectId}/knowledge-ticket`))}>
                    Have an agent write down how this project works
                  </button>
                </p>
              )}
            </div>
          )}
          {data.github_repo !== '' && (
            <>
              <h3>ticket-runner.yml</h3>
              <p className="hint">
                Last checked: {when(data.config.checked_at)}
                {data.config.sha !== '' ? ' · blob ' + data.config.sha.slice(0, 10) : ''}
              </p>
              {data.config.defaults && data.config.error === '' && (
                <p className="hint">Using ticket runner&apos;s defaults</p>
              )}
              {data.config.error !== '' && <pre className="evidence config-error" role="alert">{data.config.error}</pre>}
              {data.config.warnings.map((w) => <p key={w} className="hint">{w}</p>)}
              {data.config.json !== null && (
                <ConfigInEffect config={data.config.json} fromFile={data.config.from_file ?? []} />
              )}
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

function ConfigInEffect({ config, fromFile }: { config: Record<string, unknown>; fromFile: string[] }) {
  const named = new Set(fromFile)
  return (
    <ul className="skill-list">
      {Object.entries(config).map(([key, value]) => (
        <li key={key}>
          <code>{key}</code>
          <span className="hint"> {named.has(key) ? 'from the file' : 'default'}</span>
          <pre className="evidence">{JSON.stringify(value, null, 2)}</pre>
        </li>
      ))}
    </ul>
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
      <p className="hint">The knowledge layout, saved documents that differ from the defaults, and <code>ticket-runner.yml</code> only when a setting differs. The server does not commit them: put them in a pull request (<code>trun export</code> does this, and never overwrites a file).</p>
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
  const github = useQuery({
    queryKey: ['project-github', projectId],
    queryFn: () => api.get<GitHubView>(`/api/projects/${projectId}/github`),
    refetchOnWindowFocus: false,
  })
  const repo = github.data?.github_repo ?? ''
  const branch = github.data?.base_branch || 'main'
  return (
    <section className="editor" id="documents">
      <h2>Agent instructions</h2>
      <ReadOnlyNote show={readOnly} />
      <p className="hint">The repository is the one place for instructions and knowledge. Agents read the files below from the base branch. Documents saved on this page are not handed to them.</p>
      <h3>Files agents read</h3>
      {github.isPending && <p className="hint">Loading…</p>}
      {github.data && github.data.skills.length === 0 && <p className="hint">No skill files found.</p>}
      <ul className="skill-list">
        {(github.data?.skills ?? []).map((s) => (
          <li key={s.path}>
            <code>{s.path}</code>
            <span className="hint"> {s.kind === 'always' ? 'always' : 'when relevant'}</span>
            {repo !== '' && (
              <>
                {' '}
                <a href={'https://github.com/' + repo + '/edit/' + encodeURIComponent(branch) + '/' + s.path.split('/').map(encodeURIComponent).join('/')} target="_blank" rel="noopener noreferrer">Edit on GitHub</a>
              </>
            )}
          </li>
        ))}
      </ul>
      <h3>Saved on the server</h3>
      {documents.length === 0 && <p className="hint">No saved documents.</p>}
      {documents.map((doc) => (
        <details key={doc.id} className="spec">
          <summary>
            {doc.title} <span className="hint">({doc.role === 'skill' ? 'Skill' : 'Knowledge'}) · Agents do not read this</span>
          </summary>
          <pre className="evidence">{doc.body}</pre>
          {doc.can_move && (
            <p className="hint">
              This differs from the default the server used to create. <code>trun export --project {projectId}</code> puts it
              {doc.role === 'knowledge' ? ' under docs/knowledge/' : " in AGENTS.md's linked pages"}.
            </p>
          )}
        </details>
      ))}
    </section>
  )
}

function StylePage({ projectId, style, url, readOnly }: { projectId: number; style: string; url: string; readOnly: boolean }) {
  const [text, setText] = useState(style)
  const [confirmRemove, setConfirmRemove] = useState(false)
  const { run, busy } = useRun()
  const flash = useFlash()
  const client = useQueryClient()
  const design = useDesign(projectId).data?.design
  const repoPage = design?.state === 'ready' && design.html_url ? design.html_url : ''
  const removeStyle = async () => {
    const result = await api.del<{ notice: string }>(`/api/projects/${projectId}/style`)
    flash.showNotice(result.notice)
    await client.invalidateQueries()
  }

  if (repoPage !== '' && design) {
    return (
      <section className="editor" id="style">
        <h2>Style page</h2>
        <ReadOnlyNote show={readOnly} />
        <p className="hint">This project's look is the repository's design page, <code>{design.path}</code>, read from the base branch. Agents change it in pull requests.</p>
        <p><a href={repoPage} target="_blank" rel="noopener noreferrer">Open the design page in a new tab</a></p>
        <iframe className="style-preview" title="Design page" src={repoPage} sandbox="allow-scripts"></iframe>
        {style !== '' && <p className="hint">The style page stored here is no longer used for this project. Remove it, or keep it for reference.</p>}
        {!readOnly && style !== '' && (
          <p className="delete">
            <button type="button" className="danger" disabled={busy} onClick={() => setConfirmRemove(true)}>Remove style page</button>
          </p>
        )}
        {confirmRemove && (
          <ConfirmDialog
            title="Remove the stored style page?"
            confirmLabel="Remove style page"
            onClose={() => setConfirmRemove(false)}
            onConfirm={removeStyle}
          >
            <p>The style page stored here will be removed. This project already uses the repository&apos;s design page.</p>
          </ConfirmDialog>
        )}
      </section>
    )
  }

  return (
    <section className="editor" id="style">
      <h2>Style page <span className="hint">(optional)</span></h2>
      <ReadOnlyNote show={readOnly} />
      <p className="hint">For a project without a GitHub repository. With one, the design page in the repository is the look instead. One HTML page that shows how this project looks: colours, type, spacing, components and screen layouts. Leave it empty if the project has no UI.</p>
      {style !== '' && url !== '' && (
        <>
          <p><a href={url} target="_blank" rel="noopener noreferrer">Open the style page in a new tab</a></p>
          <iframe className="style-preview" title="Style page preview" src={url} sandbox="allow-scripts"></iframe>
        </>
      )}
      {readOnly && style === '' && <p className="hint">This project has no style page.</p>}
      {!readOnly && <form className="edit" onSubmit={(e) => { e.preventDefault(); void run(() => api.put(`/api/projects/${projectId}/style`, { style: text })) }}>
        <label htmlFor="style-body">HTML
          <textarea id="style-body" rows={16} spellCheck={false} className="code" value={text} onChange={(e) => setText(e.target.value)} />
          <FieldHint>The agent reads this page before it builds any UI and makes its work match. Every ticket started after you save uses the new version.</FieldHint>
        </label>
        <button type="submit" disabled={busy}>Save style page</button>
      </form>}
      {!readOnly && style !== '' && (
        <p className="delete">
          <button type="button" className="danger" disabled={busy} onClick={() => setConfirmRemove(true)}>Remove style page</button>
        </p>
      )}
      {confirmRemove && (
        <ConfirmDialog
          title="Remove the style page?"
          confirmLabel="Remove style page"
          onClose={() => setConfirmRemove(false)}
          onConfirm={removeStyle}
        >
          <p>The style page will be removed. Agents will no longer read it.</p>
        </ConfirmDialog>
      )}
    </section>
  )
}

function DeleteProject({ projectId, projectName }: { projectId: number; projectName: string }) {
  const [confirmDelete, setConfirmDelete] = useState(false)
  const [typed, setTyped] = useState('')
  const navigate = useNavigate()
  const client = useQueryClient()
  const flash = useFlash()

  return (
    <section className="editor">
      <h2>Delete project</h2>
      <p className="hint">You can delete a project after its tickets are gone, and not while one is in progress.</p>
      <p className="delete">
        <button type="button" className="danger" onClick={() => { setTyped(''); setConfirmDelete(true) }}>Delete this project</button>
      </p>
      {confirmDelete && (
        <ConfirmDialog
          title={`Delete ${projectName}?`}
          confirmLabel="Delete this project"
          confirmDisabled={typed !== projectName}
          onClose={() => setConfirmDelete(false)}
          onConfirm={async () => {
            const result = await api.del<{ notice: string }>(`/api/projects/${projectId}`, { confirm: 'yes' })
            flash.showNotice(result.notice)
            await client.invalidateQueries({ queryKey: ['projects'] })
            navigate('/')
            client.removeQueries({ queryKey: ['project', projectId] })
            client.removeQueries({ queryKey: ['board', projectId] })
          }}
        >
          <p><strong>{projectName}</strong> will be deleted. This cannot be undone.</p>
          <label htmlFor="delete-project-name">
            Type <strong>{projectName}</strong> to confirm
            <input
              id="delete-project-name"
              value={typed}
              onChange={(e) => setTyped(e.target.value)}
              autoComplete="off"
            />
          </label>
        </ConfirmDialog>
      )}
    </section>
  )
}
