import { useEffect } from 'react'
import { APP_NAME } from './brand'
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
  })
}

export function useTitle(title: string): void {
  useEffect(() => {
    document.title = title === '' ? APP_NAME : title + ' · ' + APP_NAME
  }, [title])
}
