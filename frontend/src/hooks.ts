import { useEffect } from 'react'
import { APP_NAME } from './brand'
import { useQuery } from '@tanstack/react-query'
import { api, getSession } from './api'
import type { AgentsMe, ProjectList } from './types'

/** Who is signed in, their role and their project memberships. */
export function useSession() {
  return useQuery({ queryKey: ['session'], queryFn: getSession, staleTime: 30_000 })
}

export function useProjects() {
  return useQuery({
    queryKey: ['projects'],
    queryFn: () => api.get<ProjectList>('/api/projects'),
  })
}

/** This person's `trun work` loops. Poll while a screen is waiting for the agent to connect. */
export function useMyAgent(poll = false) {
  return useQuery({
    queryKey: ['agents-me'],
    queryFn: () => api.get<AgentsMe>('/api/agents/me'),
    refetchInterval: poll ? 3000 : 10_000,
  })
}

export function useTitle(title: string): void {
  useEffect(() => {
    document.title = title === '' ? APP_NAME : title + ' · ' + APP_NAME
  }, [title])
}
