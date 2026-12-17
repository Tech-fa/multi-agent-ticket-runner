// A project's design theme (docs/design.md): its API shapes and the query the board and the settings share.

import { useQuery } from '@tanstack/react-query'
import { api } from './api'

export type DesignStateName = 'missing' | 'pending' | 'ready' | 'skipped'

/** GET /api/projects/{id}/design */
export interface DesignState {
  state: DesignStateName
  path: string
  has_repo: boolean
  skipped: boolean
  ticket_key: string | null
  ticket_status: string | null
  /** The repository's design page, served sandboxed; null until it is read from the base branch. */
  html_url: string | null
  sha: string
  fetched_at: string
  request: { theme?: string; description?: string }
}

export interface DesignView {
  design: DesignState
  can_edit: boolean
}

/** GET /api/design-themes */
export interface DesignTheme {
  id: string
  name: string
  description: string
  preview_url: string
}

export function useDesign(projectId: number) {
  return useQuery({
    queryKey: ['project-design', projectId],
    queryFn: () => api.get<DesignView>(`/api/projects/${projectId}/design`),
    enabled: projectId > 0,
    refetchOnWindowFocus: false,
    // A pending design turns ready when its ticket is done: look again now and then.
    refetchInterval: (q) => (q.state.data?.design.state === 'pending' ? 30_000 : false),
  })
}

