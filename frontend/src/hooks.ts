import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api, getSession } from './api'
import type { ProjectList } from './types'

/** Who is signed in, their role and their project memberships. */
export function useSession() {
  return useQuery({ queryKey: ['session'], queryFn: getSession, staleTime: 30_000 })
}

export function useProjects() {
  return useQuery({
    queryKey: ['projects'],
    queryFn: () => api.get<ProjectList>('/api/projects'),
    // Keep the running dots honest while something runs.
    refetchInterval: (q) => (q.state.data?.projects.some((p) => p.runner !== 'off') ? 10_000 : false),
  })
}

export function useTitle(title: string): void {
  useEffect(() => {
    document.title = title === '' ? 'Ticket runner' : title + ' · Ticket runner'
  }, [title])
}
