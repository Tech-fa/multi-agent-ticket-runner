// chat.php: the agent conversation of one ticket.

import { useQuery } from '@tanstack/react-query'
import { Link, useParams } from 'react-router-dom'
import { ApiError, api, messageOf, seg } from '../api'
import { Shell } from '../components/Shell'
import { useTitle } from '../hooks'
import type { ChatData } from '../types'

const ROLES: Record<string, string> = { agent: 'Agent', you: 'You', tool: 'Tool', note: 'Note' }

export function ChatPage() {
  const key = useParams().key ?? ''
  const chat = useQuery({
    queryKey: ['chat', key],
    queryFn: () => api.get<ChatData>(`/api/tickets/${seg(key)}/chat`),
    // A running ticket's conversation grows.
    refetchInterval: (q) => (q.state.data?.ticket.status === 'in_progress' ? 10_000 : false),
  })
  useTitle(key + ' chat')
  const projectId = chat.data?.ticket.project_id ?? 0
  const back = projectId > 0 ? `/projects/${projectId}/board#card-${encodeURIComponent(key)}` : '/'
  const missing = chat.error instanceof ApiError && chat.error.status === 404

  return (
    <Shell projectId={projectId} section="board">
      <main className="page">
        <Link className="back-link" to={back}>Back to board</Link>
        {missing ? <h1>No such ticket</h1> : <h1>{key} chat</h1>}
        {chat.isPending && <p className="hint">Loading…</p>}
        {chat.isError && !missing && <p className="error" role="alert">{messageOf(chat.error)}</p>}
        {chat.data && (
          <>
            <p className="lede">{chat.data.ticket.summary}</p>
            {chat.data.entries.length === 0 ? (
              <p className="hint">No conversation yet.</p>
            ) : (
              <div className="chat">
                {chat.data.entries.map((entry, i) => (
                  <article key={i} className={'chat-turn chat-' + entry.role}>
                    <p className="chat-role">{ROLES[entry.role] ?? 'Note'}</p>
                    <p className="chat-body">{entry.text}</p>
                  </article>
                ))}
              </div>
            )}
          </>
        )}
      </main>
    </Shell>
  )
}
