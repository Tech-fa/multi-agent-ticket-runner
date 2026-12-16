import { useEffect } from 'react'
import { useQuery } from '@tanstack/react-query'
import { api } from './api'
import type { ProjectList } from './types'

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
