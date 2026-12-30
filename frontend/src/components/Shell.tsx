// The signed-in shell (src/chrome.php): the project list on the left, the project tabs across the top.
// Below 52rem the side menu becomes a slim top bar; the menu button opens the full menu over the page.

import { useEffect, useRef, useState, type MouseEvent, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link, useLocation, useNavigate } from 'react-router-dom'
import { api, logout } from '../api'
import { useMyInvitations, useNarrow, useProjects, usePublicProjects, useSession } from '../hooks'
import { AppBrand } from './AppBrand'
import { APP_NAME, LOGO_SRC } from '../brand'
import { FlashMessages } from '../flash'
import { useFlash } from '../flashContext'
import type { JoinRequest, Project, User } from '../types'

interface SideProject {
  id: number
  name: string
  hue: number
  initials: string
}

type Section = 'board' | 'knowledge' | 'requirements' | 'proposals' | 'settings' | 'new' | 'join' | 'profile' | 'connect' | 'my-proposals' | 'admin' | 'device' | 'usage' | ''

const PAGE_TITLES: Record<Section, string> = {
  board: '',
  knowledge: '',
  requirements: '',
  proposals: '',
  settings: '',
  new: 'New project',
  join: 'Your projects',
  profile: 'Profile',
  connect: 'Connect your agent',
  'my-proposals': 'My proposals',
  admin: 'Admin',
  device: 'Approve a device',
  usage: 'Usage',
  '': 'Get started',
}

interface ShellProps {
  projectId?: number
  section: Section
  actions?: ReactNode
  children: ReactNode
  /** The page renders the flash itself (inside its own layout). */
  ownFlash?: boolean
}

export function Shell({ projectId = 0, section, actions, children, ownFlash = false }: ShellProps) {
  const projects = useProjects()
  const publicProjects = usePublicProjects()
  const session = useSession()
  const user = session.data?.user ?? null
  const isAdmin = user?.role === 'admin'
  const invited = useMyInvitations(user !== null && !isAdmin).data?.invitations.length ?? 0
  const mine = projects.data?.projects ?? []
  const extras = (publicProjects.data?.projects ?? []).filter((p) => !mine.some((item) => item.id === p.id))
  const list: SideProject[] = [...mine, ...extras].sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id)
  const member: Project | undefined = mine.find((p) => p.id === projectId)
  const project: SideProject | undefined = list.find((p) => p.id === projectId)
  const navigate = useNavigate()
  const location = useLocation()
  const queryClient = useQueryClient()
  const flash = useFlash()
  const narrow = useNarrow()
  const [menuOpen, setMenuOpen] = useState(false)
  const menuBtn = useRef<HTMLButtonElement>(null)
  const tabsNav = useRef<HTMLElement>(null)

  useEffect(() => {
    document.body.className = 'app'
  }, [])

  useEffect(() => {
    setMenuOpen(false)
  }, [location.pathname, location.search])

  useEffect(() => {
    if (!narrow) {
      setMenuOpen(false)
    }
  }, [narrow])

  useEffect(() => {
    if (!menuOpen) {
      return
    }
    function onKey(event: KeyboardEvent) {
      if (event.key === 'Escape') {
        setMenuOpen(false)
        menuBtn.current?.focus()
      }
    }
    window.addEventListener('keydown', onKey)
    return () => window.removeEventListener('keydown', onKey)
  }, [menuOpen])

  async function signOut() {
    try {
      await logout()
    } catch (e) {
      flash.showError(e)
      return
    }
    queryClient.clear()
    navigate('/login')
  }

  const isOwner = (session.data?.memberships ?? []).some((m) => m.status === 'approved' && m.role === 'owner')
  const missingNotify = Boolean(session.data?.email_enabled) && (isAdmin || isOwner) && session.data?.has_notify_address === false
  const pending = member?.pending_proposals ?? 0
  const joinRequests = useQuery({
    queryKey: ['requests', projectId],
    queryFn: () => api.get<{ requests: JoinRequest[] }>(`/api/projects/${projectId}/requests`),
    enabled: projectId > 0 && Boolean(member?.can_edit),
  })
  const joinCount = joinRequests.data?.requests.length ?? 0
  const tabs: [Section, string, string][] = member
    ? [
        ['board', 'Board', `/projects/${projectId}/board`],
        ['knowledge', 'Knowledge', `/projects/${projectId}/knowledge`],
        ['requirements', 'Requirements', `/projects/${projectId}/requirements`],
        ...(member.can_edit ? [['proposals', 'Proposals', `/projects/${projectId}/proposals`] as [Section, string, string]] : []),
        ['settings', 'Settings', `/projects/${projectId}/settings`],
      ]
    : []

  // On a phone the tabs are one line that scrolls sideways: keep the current one in view.
  const tabCount = tabs.length
  useEffect(() => {
    const nav = tabsNav.current
    const current = nav?.querySelector<HTMLElement>('[aria-current="page"]')
    if (nav && current) {
      nav.scrollLeft += current.getBoundingClientRect().left - nav.getBoundingClientRect().left - (nav.clientWidth - current.offsetWidth) / 2
    }
  }, [section, narrow, tabCount])

  function closeMenu() {
    setMenuOpen(false)
  }

  function onMenuClick(event: MouseEvent<HTMLElement>) {
    if (event.target instanceof Element && event.target.closest('a, button')) {
      closeMenu()
    }
  }

  return (
    <div className={'shell' + (menuOpen ? ' menu-open' : '')}>
      <header className="app-header">
        <Link className="app-header-brand" to="/" aria-label={APP_NAME}>
          <AppBrand logoSize={22} />
        </Link>
      </header>
      <header className="mobile-bar">
        <Link className="mobile-bar-brand" to="/" aria-label={APP_NAME}>
          <img src={LOGO_SRC} alt="" width={28} height={28} />
        </Link>
        <p className="mobile-bar-project">{project?.name ?? (PAGE_TITLES[section] || APP_NAME)}</p>
        <button
          ref={menuBtn}
          type="button"
          className="menu-btn"
          aria-label="Menu"
          aria-expanded={menuOpen}
          aria-controls="app-menu"
          onClick={() => setMenuOpen((open) => !open)}
        >
          <span className="menu-btn-bars" aria-hidden="true"></span>
        </button>
      </header>
      {menuOpen && <button type="button" className="menu-backdrop" aria-label="Close menu" onClick={closeMenu} />}
      <aside className="sidenav" id="app-menu" hidden={narrow && !menuOpen} onClick={narrow ? onMenuClick : undefined}>
        <Link className="sidenav-brand" to="/"><AppBrand /></Link>
        <p className="sidenav-kicker" id="projects-label">Projects</p>
        <nav className="sidenav-scroll" aria-labelledby="projects-label">
          {projects.isSuccess && publicProjects.isSuccess && list.length === 0 && <p className="sidenav-empty">{isAdmin || !user ? 'No projects yet' : 'No project yet'}</p>}
          {list.map((item) => (
            <Link
              key={item.id}
              className="project-item"
              to={`/projects/${item.id}/board`}
              title={item.name}
              aria-current={item.id === projectId ? 'page' : undefined}
            >
              <span className="project-mark" data-hue={item.hue}>{item.initials}</span>
              <span className="project-label">{item.name}</span>
            </Link>
          ))}
          {isAdmin ? (
            <Link className="project-item" to="/projects/new" aria-current={section === 'new' ? 'page' : undefined}>
              <span className="project-mark project-mark-add" aria-hidden="true">+</span>
              <span className="project-label">Create project</span>
            </Link>
          ) : user && (
            <>
              <Link className="project-item" to="/join" aria-current={section === 'join' ? 'page' : undefined}>
                <span className="project-mark project-mark-add" aria-hidden="true">+</span>
                <span className="project-label">
                  Join a project
                  {invited > 0 && <span className="tab-badge" aria-label={invited === 1 ? '1 invitation' : invited + ' invitations'}>{invited}</span>}
                </span>
              </Link>
              <Link className="project-item" to="/projects/new" aria-current={section === 'new' ? 'page' : undefined}>
                <span className="project-mark project-mark-add" aria-hidden="true">+</span>
                <span className="project-label">Create project</span>
              </Link>
            </>
          )}
        </nav>
        <div className="sidenav-foot">
          {user && (
            <div className="sidenav-user" title={user.name !== '' ? user.name : user.login}>
              <Avatar user={user} />
              <span className="who">{user.login}</span>
            </div>
          )}
          <Link className="sidenav-link" to="/connect" aria-current={section === 'connect' ? 'page' : undefined}>Connect your agent</Link>
          <Link className="sidenav-link" to="/profile" aria-current={section === 'profile' ? 'page' : undefined}>Profile</Link>
          <Link className="sidenav-link" to="/me/proposals" aria-current={section === 'my-proposals' ? 'page' : undefined}>My proposals</Link>
          <Link className="sidenav-link" to="/usage" aria-current={section === 'usage' ? 'page' : undefined}>Usage</Link>
          {isAdmin && <Link className="sidenav-link" to="/admin" aria-current={section === 'admin' ? 'page' : undefined}>Admin</Link>}
          <button type="button" className="text" onClick={() => void signOut()}>Sign out</button>
          {session.data?.version && <p className="sidenav-version">v{session.data.version}</p>}
        </div>
      </aside>
      <div className="workspace">
        <header className={tabs.length > 0 ? 'topbar' : 'topbar topbar-plain' + (!actions ? ' topbar-empty' : '')}>
          <div className="topbar-lead">
            <p className="project-heading">{project?.name ?? (PAGE_TITLES[section] || APP_NAME)}</p>
            {tabs.length > 0 && (
              <nav className="tabs" aria-label="Project" ref={tabsNav}>
                {tabs.map(([key, label, to]) => (
                  <Link key={key} to={to} aria-current={section === key ? 'page' : undefined}>
                    {label}
                    {key === 'proposals' && pending > 0 && <span className="tab-badge" aria-label={pending + ' pending'}>{pending}</span>}
                    {key === 'settings' && joinCount > 0 && <span className="tab-badge" aria-label={joinCount === 1 ? '1 join request' : joinCount + ' join requests'}>{joinCount}</span>}
                  </Link>
                ))}
              </nav>
            )}
          </div>
          {actions && <div className="topbar-actions">{actions}</div>}
        </header>
        <div className="workspace-body">
          {!ownFlash && <FlashMessages />}
          {missingNotify && (
            <p className="banner" role="status">
              Notifications cannot reach you: there is no email address on your account. <Link to="/profile">Add one on your profile</Link>.
            </p>
          )}
          {children}
        </div>
      </div>
    </div>
  )
}

/** The GitHub avatar, or the first letter when there is none (the break-glass login). */
export function Avatar({ user }: { user: Pick<User, 'login' | 'avatar_url'> }) {
  if (user.avatar_url.startsWith('https://avatars.githubusercontent.com/')) {
    return <img className="avatar" src={user.avatar_url} alt="" width={24} height={24} />
  }
  return <span className="avatar avatar-fallback" aria-hidden="true">{user.login.slice(0, 1).toUpperCase()}</span>
}
