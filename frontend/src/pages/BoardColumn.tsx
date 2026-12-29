// One board column: tickets load from the server a page at a time, and scrolling down fetches the next page.

import { useEffect, useRef, useState, type DragEvent } from 'react'
import { useInfiniteQuery } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { api, messageOf } from '../api'
import { PAGE_SCROLL_QUERY, useNarrow } from '../hooks'
import type { Card, Column, ColumnTickets } from '../types'
import { CardView } from './Card'

export const TICKET_PAGE = 20

const NEED_LABELS = [
  { id: '', label: 'All' },
  { id: 'approve_work', label: 'Approve the work' },
  { id: 'approve_github', label: 'Approve on GitHub' },
  { id: 'fix_problem', label: 'Fix a problem' },
] as const

interface BoardColumnProps {
  projectId: number
  column: Column
  epic: string
  q: string
  canEdit: boolean
  designKey: string
  statusByKey: Record<string, string>
  menuKey: string
  dragKey: string
  dropHint: { key: string; after: boolean } | null
  holdRefresh: boolean
  wantKey: string
  shown: boolean
  onOpen: (key: string) => void
  onMenuOpen: (key: string) => void
  onDragStart: (key: string) => void
  onDragEnd: () => void
  onDragOverCard: (key: string, after: boolean) => void
  onDropOnCard: (fromKey: string, targetKey: string, after: boolean) => void
  onDropOnColumn: (event: DragEvent<HTMLElement>, status: string) => void
  onTickets: (status: string, tickets: Card[]) => void
}

export function BoardColumn({
  projectId, column, epic, q, canEdit, designKey, statusByKey, menuKey, dragKey, dropHint, holdRefresh,
  onOpen, onMenuOpen, onDragStart, onDragEnd, onDragOverCard, onDropOnCard, onDropOnColumn, onTickets, wantKey, shown,
}: BoardColumnProps) {
  const root = useRef<HTMLElement>(null)
  const sentinel = useRef<HTMLDivElement>(null)
  const [needLabel, setNeedLabel] = useState('')
  const pageScrolls = useNarrow(PAGE_SCROLL_QUERY)
  const ticketsQuery = useInfiniteQuery({
    queryKey: ['board-tickets', projectId, column.status, epic, q, column.status === 'need_help' ? needLabel : ''],
    queryFn: ({ pageParam }) => api.get<ColumnTickets>(`/api/projects/${projectId}/tickets`, {
      column: column.status,
      epic,
      q,
      offset: pageParam,
      limit: TICKET_PAGE,
      ...(column.status === 'need_help' && needLabel !== '' ? { label: needLabel } : {}),
    }),
    initialPageParam: 0,
    getNextPageParam: (last) => (last.has_more ? last.offset + last.tickets.length : undefined),
    enabled: projectId > 0,
    refetchInterval: holdRefresh ? false : 10_000,
    refetchOnWindowFocus: !holdRefresh,
  })
  const tickets = ticketsQuery.data?.pages.flatMap((page) => page.tickets) ?? []
  const count = ticketsQuery.data?.pages[0]?.count ?? column.count
  const empty = tickets.length === 0 && !ticketsQuery.isPending
  const keys = tickets.map((t) => t.key + ':' + t.updated_at).join('\0')

  const fetchNextPage = ticketsQuery.fetchNextPage
  const hasNextPage = ticketsQuery.hasNextPage
  const fetchingNext = ticketsQuery.isFetchingNextPage
  useEffect(() => {
    onTickets(column.status, tickets)
    // keys changes when the loaded cards change; tickets is the matching list for that render.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [column.status, keys, onTickets])

  useEffect(() => {
    if (wantKey === '' || tickets.some((card) => card.key === wantKey)) {
      return
    }
    if (hasNextPage && !fetchingNext) {
      void fetchNextPage()
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [wantKey, keys, hasNextPage, fetchingNext, fetchNextPage])

  useEffect(() => {
    const node = sentinel.current
    const columnEl = root.current
    if (!node || !columnEl) {
      return
    }
    const observer = new IntersectionObserver((entries) => {
      if (entries.some((entry) => entry.isIntersecting) && hasNextPage && !fetchingNext) {
        void fetchNextPage()
      }
    }, { root: pageScrolls ? columnEl.closest('.workspace-body') : columnEl, rootMargin: '80px' })
    observer.observe(node)
    return () => observer.disconnect()
  }, [hasNextPage, fetchingNext, fetchNextPage, tickets.length, pageScrolls])

  return (
    <section
      ref={root}
      className={'column column-' + column.status + (empty ? ' column-empty' : '') + (shown ? '' : ' column-inactive')}
      hidden={!shown}
      aria-label={column.label}
      onDragOver={canEdit && epic === '' && q === '' && column.status !== 'in_progress' ? (e) => { e.preventDefault(); e.dataTransfer.dropEffect = 'move' } : undefined}
      onDrop={canEdit && epic === '' && q === '' && column.status !== 'in_progress' ? (e) => onDropOnColumn(e, column.status) : undefined}
    >
      <h2><span className="status-dot" aria-hidden="true"></span><span className="column-name">{column.label}</span> <span className="count">{column.status === 'need_help' ? column.count : count}</span></h2>
      {column.status === 'need_help' && (
        <div className="need-label-filter" role="group" aria-label="Filter by label">
          {NEED_LABELS.map((item) => (
            <button
              key={item.id || 'all'}
              type="button"
              className={needLabel === item.id ? 'current' : undefined}
              aria-pressed={needLabel === item.id}
              onClick={() => setNeedLabel(item.id)}
            >{item.label}</button>
          ))}
        </div>
      )}
      {ticketsQuery.isError && <p className="banner" role="alert">{messageOf(ticketsQuery.error)}</p>}
      {ticketsQuery.isPending && <p className="hint">Loading tickets…</p>}
      {!ticketsQuery.isPending && tickets.length > 0 && column.status === 'todo' && (
        <p className="hint">
          {epic === ''
            ? 'Runs in this order once dependencies are done. Review feedback stays first.'
            : <>Reorder this column on the <Link to={`/projects/${projectId}/board`}>board</Link>.</>}
        </p>
      )}
      {tickets.map((card) => (
        <CardView
          key={card.key}
          card={designKey !== '' && card.status === 'todo' && card.key !== designKey && !card.blockers.some((b) => b.key === designKey)
            ? { ...card, blockers: [{ key: designKey, status: statusByKey[designKey] ?? 'todo' }, ...card.blockers] }
            : card}
          projectId={projectId}
          onOpen={onOpen}
          canEdit={canEdit}
          menuOpen={menuKey === card.key}
          onMenuOpen={onMenuOpen}
          dragging={dragKey === card.key}
          dropHint={dropHint?.key === card.key ? (dropHint.after ? 'after' : 'before') : ''}
          onDragStart={onDragStart}
          onDragEnd={onDragEnd}
          onDragOverCard={onDragOverCard}
          onDropOnCard={onDropOnCard}
        />
      ))}
      {q !== '' && !ticketsQuery.isPending && tickets.length === 0 && <p className="hint">No matching tickets.</p>}
      {ticketsQuery.isFetchingNextPage && <p className="hint">Loading more…</p>}
      <div ref={sentinel} className="column-sentinel" aria-hidden="true"></div>
    </section>
  )
}
