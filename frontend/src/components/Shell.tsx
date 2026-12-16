// The signed-in shell (src/chrome.php): the project list on the left, the project tabs across the top.

import { useEffect, type ReactNode } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import { Link, useNavigate } from 'react-router-dom'
import { logout } from '../api'
import { useProjects } from '../hooks'
import { FlashMessages } from '../flash'
import { useFlash } from '../flashContext'
import type { Project } from '../types'

type Section = 'board' | 'map' | 'requirements' | 'project' | 'new' | ''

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
  const list = projects.data?.projects ?? []
  const project: Project | undefined = list.find((p) => p.id === projectId)
  const navigate = useNavigate()
  const queryClient = useQueryClient()
  const flash = useFlash()

  useEffect(() => {
    document.body.className = 'app'
  }, [])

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

  const tabs: [Section, string, string][] = projectId > 0
    ? [
        ['board', 'Board', `/projects/${projectId}/board`],
        ['map', 'Map', `/projects/${projectId}/map`],
        ['requirements', 'Requirements', `/projects/${projectId}/requirements`],
        ['project', 'Project', `/projects/${projectId}/settings`],
      ]
    : []

  return (
    <div className="shell">
      <aside className="sidenav">
        <Link className="sidenav-brand" to="/">Ticket runner</Link>
        <p className="sidenav-kicker" id="projects-label">Projects</p>
        <nav className="sidenav-scroll" aria-labelledby="projects-label">
          {projects.isSuccess && list.length === 0 && <p className="sidenav-empty">No projects yet</p>}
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
              {item.runner === 'on' && <span className="project-run" title="Running"></span>}
              {item.runner === 'stopping' && <span className="project-run project-run-stopping" title="Stopping"></span>}
            </Link>
          ))}
          <Link className="project-item" to="/projects/new" aria-current={section === 'new' ? 'page' : undefined}>
            <span className="project-mark project-mark-add" aria-hidden="true">+</span>
            <span className="project-label">Create project</span>
          </Link>
        </nav>
        <div className="sidenav-foot">
          <button type="button" className="text" onClick={() => void signOut()}>Log out</button>
        </div>
      </aside>
      <div className="workspace">
        <header className="topbar">
          <div className="topbar-lead">
            <p className="project-heading">{project?.name ?? 'Ticket runner'}</p>
            {tabs.length > 0 && (
              <nav className="tabs" aria-label="Project">
                {tabs.map(([key, label, to]) => (
                  <Link key={key} to={to} aria-current={section === key ? 'page' : undefined}>{label}</Link>
                ))}
              </nav>
            )}
          </div>
          {actions && <div className="topbar-actions">{actions}</div>}
        </header>
        <div className="workspace-body">
          {!ownFlash && <FlashMessages />}
          {children}
        </div>
      </div>
    </div>
  )
}
