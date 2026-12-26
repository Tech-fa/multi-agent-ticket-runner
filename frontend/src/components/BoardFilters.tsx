// Board filters: one Filter button, then pick an epic or search for a ticket.

import { useEffect, useId, useMemo, useRef, useState, type KeyboardEvent } from 'react'
import { useQuery } from '@tanstack/react-query'
import { Link, useSearchParams } from 'react-router-dom'
import { api } from '../api'
import type { ColumnTickets, Epic } from '../types'

const FILTER_COLUMNS = ['todo', 'in_progress', 'ready_for_review', 'in_review', 'waiting_for_owner', 'human_approval', 'need_help', 'done'] as const

export interface FilterTicket {
  key: string
  summary: string
}

interface BoardFiltersProps {
  projectId: number
  epics: Epic[]
  epicFilter: string
  tickets: FilterTicket[]
  onOpenTicket: (key: string) => void
}

function boardPath(projectId: number, epic: string, q: string): string {
  const params = new URLSearchParams()
  if (epic !== '') {
    params.set('epic', epic)
  }
  if (q !== '') {
    params.set('q', q)
  }
  const search = params.toString()
  const base = `/projects/${projectId}/board`
  return search === '' ? base : `${base}?${search}`
}

function matches(query: string, ...parts: string[]): boolean {
  if (query === '') {
    return true
  }
  const q = query.toLowerCase()
  return parts.some((p) => p.toLowerCase().includes(q))
}

export function BoardFilters({ projectId, epics, epicFilter, tickets, onOpenTicket }: BoardFiltersProps) {
  const [open, setOpen] = useState(false)
  const [ticketQuery, setTicketQuery] = useState('')
  const [epicQuery, setEpicQuery] = useState('')
  const root = useRef<HTMLDivElement>(null)
  const ticketInput = useRef<HTMLInputElement>(null)
  const panelId = useId()
  const ticketListId = useId()
  const epicListId = useId()
  const selected = epics.find((e) => e.id === epicFilter)
  const [params] = useSearchParams()
  const q = params.get('q') ?? ''
  const [ticketSearch, setTicketSearch] = useState('')

  useEffect(() => {
    const handle = window.setTimeout(() => setTicketSearch(ticketQuery.trim()), 200)
    return () => window.clearTimeout(handle)
  }, [ticketQuery])

  const remoteTickets = useQuery({
    queryKey: ['board-filter-tickets', projectId, ticketSearch],
    queryFn: async () => {
      const pages = await Promise.all(FILTER_COLUMNS.map((column) => api.get<ColumnTickets>(`/api/projects/${projectId}/tickets`, {
        column,
        q: ticketSearch,
        limit: 12,
      })))
      const seen = new Set<string>()
      const hits: FilterTicket[] = []
      for (const page of pages) {
        for (const ticket of page.tickets) {
          if (seen.has(ticket.key)) {
            continue
          }
          seen.add(ticket.key)
          hits.push({ key: ticket.key, summary: ticket.summary })
          if (hits.length === 12) {
            return hits
          }
        }
      }
      return hits
    },
    enabled: open && projectId > 0 && ticketSearch !== '',
  })

  const ticketHits = useMemo(() => {
    const query = ticketQuery.trim()
    if (query === '') {
      return []
    }
    if (ticketSearch === query && remoteTickets.data) {
      return remoteTickets.data
    }
    return tickets.filter((t) => matches(query, t.key, t.summary)).slice(0, 12)
  }, [tickets, ticketQuery, ticketSearch, remoteTickets.data])

  const epicHits = useMemo(
    () => epics.filter((e) => matches(epicQuery.trim(), e.id, e.name, e.description)),
    [epics, epicQuery],
  )

  function close() {
    setOpen(false)
    setTicketQuery('')
    setEpicQuery('')
  }

  useEffect(() => {
    if (!open) {
      return
    }
    ticketInput.current?.focus()
    function onDoc(event: Event) {
      if (root.current && event.target instanceof Node && !root.current.contains(event.target)) {
        close()
      }
    }
    function onKey(event: globalThis.KeyboardEvent) {
      if (event.key === 'Escape') {
        close()
      }
    }
    document.addEventListener('mousedown', onDoc)
    document.addEventListener('keydown', onKey)
    return () => {
      document.removeEventListener('mousedown', onDoc)
      document.removeEventListener('keydown', onKey)
    }
  }, [open])

  function openTicket(key: string) {
    close()
    onOpenTicket(key)
  }

  function onTicketKey(event: KeyboardEvent<HTMLInputElement>) {
    if (event.key !== 'Enter') {
      return
    }
    event.preventDefault()
    const query = ticketQuery.trim()
    const exact = ticketHits.find((t) => t.key.toLowerCase() === query.toLowerCase())
      ?? tickets.find((t) => t.key.toLowerCase() === query.toLowerCase())
    if (exact) {
      openTicket(exact.key)
      return
    }
    if (ticketHits.length === 1) {
      openTicket(ticketHits[0].key)
    }
  }

  if (epics.length === 0 && tickets.length === 0) {
    return null
  }

  return (
    <div className="board-filters" ref={root}>
      <button
        type="button"
        className={'secondary board-filter-btn' + (epicFilter !== '' ? ' is-active' : '')}
        aria-haspopup="dialog"
        aria-expanded={open}
        aria-controls={panelId}
        onClick={() => {
          if (open) {
            close()
          } else {
            setOpen(true)
          }
        }}
      >
        <svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 16 16" width="16" height="16" aria-hidden="true" focusable="false">
          <path d="M2.5 3.5h11l-4 4.6V13l-3-1.5V8.1z" fill="none" stroke="currentColor" strokeWidth="1.4" strokeLinejoin="round" />
        </svg>
        Filter
        {epicFilter !== '' && <span className="count">1</span>}
      </button>
      {selected && (
        <span className="board-filter-chip">
          <span className="epic-link" data-hue={selected.hue}>{selected.id}</span>
          <span className="board-filter-chip-name">{selected.name}</span>
          <Link to={boardPath(projectId, '', q)} className="board-filter-clear" aria-label={'Clear epic filter ' + selected.id}>×</Link>
        </span>
      )}
      {open && (
        <div className="board-filter-panel" id={panelId} role="dialog" aria-label="Filter the board">
          <label htmlFor={ticketListId + '-q'}>Search tickets
            <input
              ref={ticketInput}
              id={ticketListId + '-q'}
              type="search"
              autoComplete="off"
              placeholder="Key or title"
              value={ticketQuery}
              aria-controls={ticketListId}
              onChange={(e) => setTicketQuery(e.target.value)}
              onKeyDown={onTicketKey}
            />
          </label>
          {ticketQuery.trim() !== '' && (
            <ul id={ticketListId} className="board-filter-list" role="listbox" aria-label="Matching tickets">
              {remoteTickets.isFetching && ticketHits.length === 0 && <li className="hint">Searching…</li>}
              {!remoteTickets.isFetching && ticketHits.length === 0 && <li className="hint">No tickets match.</li>}
              {ticketHits.map((t) => (
                <li key={t.key} role="option">
                  <button type="button" onClick={() => openTicket(t.key)}>
                    <span className="board-filter-key">{t.key}</span> {t.summary}
                  </button>
                </li>
              ))}
            </ul>
          )}
          {epics.length > 0 && (
            <>
              <label htmlFor={epicListId + '-q'}>Epic
                <input
                  id={epicListId + '-q'}
                  type="search"
                  autoComplete="off"
                  placeholder="Search epics"
                  value={epicQuery}
                  aria-controls={epicListId}
                  onChange={(e) => setEpicQuery(e.target.value)}
                />
              </label>
              <ul id={epicListId} className="board-filter-list board-filter-epics" aria-label="Epics">
                <li>
                  <Link
                    to={boardPath(projectId, '', q)}
                    aria-current={epicFilter === '' ? 'page' : undefined}
                    onClick={() => close()}
                  >
                    All tickets
                  </Link>
                </li>
                {epicHits.length === 0 && <li className="hint">No epics match.</li>}
                {epicHits.map((e) => (
                  <li key={e.id}>
                    <Link
                      to={boardPath(projectId, e.id, q)}
                      aria-current={epicFilter === e.id ? 'page' : undefined}
                      title={e.description !== '' ? e.description : undefined}
                      onClick={() => close()}
                    >
                      <span className="epic-link" data-hue={e.hue}>{e.id}</span>
                      <span className="board-filter-epic-name">{e.name}</span>
                      <span className="count">{e.done}/{e.total}</span>
                    </Link>
                  </li>
                ))}
              </ul>
            </>
          )}
        </div>
      )}
    </div>
  )
}
