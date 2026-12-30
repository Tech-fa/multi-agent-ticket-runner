import { useEffect, useSyncExternalStore } from 'react'
import { APP_NAME } from './brand'
import { useQuery } from '@tanstack/react-query'
import { api, getSession, publicGet } from './api'
import type { AgentsMe, MyInvitation, ProjectList, PublicProjectList } from './types'

/** True when the viewport is at most `query` (the phone layout uses 52rem). */
export function useNarrow(query = '(max-width: 52rem)'): boolean {
  return useSyncExternalStore(
    (onStoreChange) => {
      const mq = window.matchMedia(query)
      mq.addEventListener('change', onStoreChange)
      return () => mq.removeEventListener('change', onStoreChange)
    },
    () => window.matchMedia(query).matches,
    () => false,
  )
}

/** Phones, upright or on their side: the whole board page scrolls, not each column. style.css uses the same query. */
export const PAGE_SCROLL_QUERY = '(max-width: 52rem), (max-height: 30rem) and (pointer: coarse)'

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

/** Public boards, for the side bar. Needs no login. */
export function usePublicProjects() {
  return useQuery({
    queryKey: ['public-projects'],
    queryFn: () => publicGet<PublicProjectList>('/api/public/projects'),
    retry: false,
  })
}

/** The signed-in person's open invitations. The admin has none: they see every project. */
export function useMyInvitations(enabled: boolean) {
  return useQuery({
    queryKey: ['my-invitations'],
    queryFn: () => api.get<{ invitations: MyInvitation[] }>('/api/invitations'),
    enabled,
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
