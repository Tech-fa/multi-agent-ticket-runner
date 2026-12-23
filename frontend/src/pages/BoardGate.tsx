// /projects/:id/board: the real board for members, the public board for everyone else when it is public.

import { useQuery } from '@tanstack/react-query'
import { useParams } from 'react-router-dom'
import { api } from '../api'
import { useSession } from '../hooks'
import type { ProjectList } from '../types'
import { BoardPage } from './Board'
import { PublicBoardPage, RequestJoinPage, UnavailableBoard } from './PublicBoard'

export function BoardGate() {
  const projectId = Number(useParams().id)
  const session = useSession()
  const signedIn = session.data?.signed_in === true
  const projects = useQuery({
    queryKey: ['projects'],
    queryFn: () => api.get<ProjectList>('/api/projects'),
    enabled: signedIn,
  })

  if (!(projectId > 0) || session.isPending) {
    return null
  }
  if (!signedIn) {
    return <PublicBoardPage projectId={projectId} />
  }
  if (projects.isPending) {
    return null
  }
  const mine = (projects.data?.projects ?? []).some((p) => p.id === projectId)
  if (mine) {
    return <BoardPage />
  }
  return <OutsiderBoard projectId={projectId} />
}

function OutsiderBoard({ projectId }: { projectId: number }) {
  const pub = useQuery({
    queryKey: ['public-board-open', projectId],
    queryFn: async () => {
      const res = await fetch(`/api/public/projects/${projectId}/board`, {
        credentials: 'same-origin',
        headers: { Accept: 'application/json' },
      })
      return res.ok
    },
    retry: false,
  })
  if (pub.isPending) {
    return null
  }
  if (pub.data === true) {
    return <PublicBoardPage projectId={projectId} />
  }
  if (pub.isError) {
    return <UnavailableBoard />
  }
  return <RequestJoinPage projectId={projectId} />
}
