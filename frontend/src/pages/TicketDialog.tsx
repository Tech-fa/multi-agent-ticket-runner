// The full ticket form (index.php ?new=1 / ?edit=KEY), in a dialog: add, edit, report a bug, delete.
// An owner saves directly; a member proposes (mode "propose"); an owner can edit a proposal then approve it
// (mode "approve").

import { useCallback, useEffect, useMemo, useRef, useState, type FormEvent, type ReactNode } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Link } from 'react-router-dom'
import { ApiError, api, messageOf, seg } from '../api'
import { ConfirmDialog } from '../components/ConfirmDialog'
import { Dialog } from '../components/Dialog'
import { SearchLink, type SearchOption } from '../components/SearchLink'
import { WhyField } from '../components/WhyField'
import { EpicDialog } from './EpicDialog'
import { useFlash } from '../flashContext'
import { priorityLabel } from '../priority'
import { SENT, isProposed, withReason } from '../proposing'
import type { CriterionRow, FormOptions, MetricRow, NewTicketForm, Proposal, Proposed, TicketDetail, TicketInput } from '../types'

export type TicketMode = 'direct' | 'propose' | 'approve'

const BLANK_CRITERION: CriterionRow = { id: '', criterion: '', verification: '', threshold: '', covers: '' }
const BLANK_METRIC: MetricRow = { name: '', target: '', how: '' }

function blankRow(row: object): boolean {
  return Object.values(row).every((v) => String(v ?? '').trim() === '')
}

/** The rows plus one empty row at the end, which adds another (as the PHP form did). */
function withBlank<T extends object>(rows: T[], blank: T): T[] {
  return rows.length > 0 && blankRow(rows[rows.length - 1]) ? rows : [...rows, { ...blank }]
}

function requirementIds(text: string): string[] {
  return text.toUpperCase().split(/[\s,]+/).filter((r) => r !== '')
}

function filledText(value: string | undefined): boolean {
  return (value ?? '').trim() !== ''
}

/** How many More options fields already have a saved or typed value. */
function moreOptionsFilledCount(input: TicketInput, bugShownAbove: boolean): number {
  let n = 0
  if (filledText(input.epic)) n += 1
  if (filledText(input.phase)) n += 1
  if (filledText(input.estimate)) n += 1
  if (filledText(input.max_minutes)) n += 1
  if (input.depends_on.length > 0) n += 1
  if (!bugShownAbove && filledText(input.bug_of)) n += 1
  if (input.human_approval) n += 1
  if (filledText(input.short_name)) n += 1
  if (filledText(input.goal)) n += 1
  if (filledText(input.why)) n += 1
  if (filledText(input.provides)) n += 1
  if (filledText(input.requirements)) n += 1
  if ((input.test_needs ?? []).length > 0) n += 1
  if (filledText(input.test_instructions)) n += 1
  for (const field of ['terms', 'tools', 'scope_in', 'scope_out', 'deliverables', 'entities', 'decisions', 'looks', 'checks', 'dod'] as const) {
    if (filledText(input[field])) n += 1
  }
  if (input.criteria.some((row) => !blankRow(row))) n += 1
  if (input.metrics.some((row) => !blankRow(row))) n += 1
  return n
}

function formSnapshot(input: TicketInput, files: FileList | null, why: string): string {
  return JSON.stringify({
    ...input,
    criteria: input.criteria.filter((row) => !blankRow(row)),
    metrics: input.metrics.filter((row) => !blankRow(row)),
    files: files ? Array.from(files).map((f) => f.name + ':' + f.size) : [],
    why,
  })
}

interface TicketDialogProps {
  projectId: number
  /** The key being edited, or '' for a new ticket. */
  editKey: string
  epic: string
  bugOf: string
  onClose: (savedKey?: string) => void
  onReportBug: (key: string) => void
  /** direct (owner, the default), propose (member) or approve (owner, editing a proposal). */
  mode?: TicketMode
  /** The proposal being edited, in approve mode. */
  proposal?: Proposal
}

export function TicketDialog({ projectId, editKey, epic, bugOf, onClose, onReportBug, mode = 'direct', proposal }: TicketDialogProps) {
  const isNew = editKey === ''
  const dirtyRef = useRef(false)
  const markDirty = useCallback((dirty: boolean) => { dirtyRef.current = dirty }, [])
  const detail = useQuery({
    queryKey: ['ticket', editKey],
    queryFn: () => api.get<TicketDetail>(`/api/tickets/${seg(editKey)}`),
    enabled: !isNew,
    // Keep the form as loaded: a refetch must not reset what is being typed.
    refetchOnWindowFocus: false,
  })
  const blank = useQuery({
    queryKey: ['ticket-form', projectId, epic, bugOf],
    queryFn: () => api.get<NewTicketForm>(`/api/projects/${projectId}/ticket-form`, { epic, bug_of: bugOf }),
    enabled: isNew,
    refetchOnWindowFocus: false,
  })
  const query = isNew ? blank : detail
  let title = isNew ? (bugOf !== '' ? 'Report a bug in ' + bugOf : 'Add ticket') : 'Edit ' + editKey
  if (mode === 'propose') {
    title = isNew ? (bugOf !== '' ? 'Propose a bug in ' + bugOf : 'Propose a ticket') : 'Propose changes to ' + editKey
  } else if (mode === 'approve') {
    title = 'Edit then approve: ' + (isNew ? 'new ticket' : editKey)
  }

  function requestClose() {
    if (dirtyRef.current && !window.confirm('Discard what you typed? It will be thrown away.')) {
      return
    }
    dirtyRef.current = false
    onClose()
  }

  let body
  if (query.isPending) {
    body = <div className="modal-body"><p className="hint">Loading…</p></div>
  } else if (query.isError) {
    body = <div className="modal-body"><p className="error" role="alert">{messageOf(query.error)}</p></div>
  } else if (!isNew && detail.data && detail.data.input === null) {
    body = (
      <div className="modal-body">
        <p className="issue-summary">{detail.data.ticket.summary}</p>
        <p>{editKey} is in progress. It cannot be edited, reordered, or deleted until it finishes or needs human.</p>
        {mode !== 'approve' && <p><button type="button" className="secondary" onClick={() => onReportBug(editKey)}>Report a bug in this ticket</button></p>}
      </div>
    )
  } else {
    const loaded = isNew ? blank.data!.input : detail.data!.input!
    const input = mode === 'approve' && proposal ? { ...loaded, ...(proposal.payload as Partial<TicketInput>) } : loaded
    const options = isNew ? blank.data!.options : detail.data!.options!
    body = (
      <TicketForm
        key={editKey + '|' + bugOf}
        projectId={projectId}
        editKey={editKey}
        initial={input}
        options={options}
        neededBy={isNew ? [] : detail.data!.needed_by}
        onClose={onClose}
        onCancel={requestClose}
        onDirty={markDirty}
        onReportBug={onReportBug}
        mode={mode}
        proposal={proposal}
        bugShownAbove={isNew && (bugOf !== '' || input.bug_of !== '')}
      />
    )
  }

  return (
    <Dialog title={title} onClose={requestClose} wide className="modal-ticket">
      {body}
    </Dialog>
  )
}

interface TicketFormProps {
  projectId: number
  editKey: string
  initial: TicketInput
  options: FormOptions
  neededBy: { id: string; title: string }[]
  onClose: (savedKey?: string) => void
  onCancel: () => void
  onDirty: (dirty: boolean) => void
  onReportBug: (key: string) => void
  mode: TicketMode
  proposal?: Proposal
  bugShownAbove: boolean
}

function TicketForm({ projectId, editKey, initial, options, neededBy, onClose, onCancel, onDirty, onReportBug, mode, proposal, bugShownAbove }: TicketFormProps) {
  const isNew = editKey === ''
  const [input, setInput] = useState<TicketInput>(() => ({
    ...initial,
    criteria: withBlank(initial.criteria, BLANK_CRITERION),
    metrics: withBlank(initial.metrics, BLANK_METRIC),
  }))
  const [files, setFiles] = useState<FileList | null>(null)
  const [error, setError] = useState('')
  const [saving, setSaving] = useState(false)
  const [confirmDelete, setConfirmDelete] = useState(false)
  const flash = useFlash()
  const client = useQueryClient()
  const [why, setWhy] = useState('')
  const [epicOpen, setEpicOpen] = useState(false)
  const proposing = mode === 'propose'
  const approving = mode === 'approve'
  const initialSnap = useRef(formSnapshot({
    ...initial,
    criteria: withBlank(initial.criteria, BLANK_CRITERION),
    metrics: withBlank(initial.metrics, BLANK_METRIC),
  }, null, ''))
  const filled = moreOptionsFilledCount(input, bugShownAbove)
  // New tickets start closed. Editing a ticket or a proposal that already uses those fields starts open.
  const [moreOpen, setMoreOpen] = useState(() => (!isNew || approving) && moreOptionsFilledCount({
    ...initial,
    criteria: withBlank(initial.criteria, BLANK_CRITERION),
    metrics: withBlank(initial.metrics, BLANK_METRIC),
  }, bugShownAbove) > 0)

  useEffect(() => {
    onDirty(formSnapshot(input, files, why) !== initialSnap.current)
  }, [input, files, why, onDirty])

  const set = <K extends keyof TicketInput>(field: K, value: TicketInput[K]) => setInput((prev) => ({ ...prev, [field]: value }))
  const text = (field: keyof TicketInput) => ({
    value: input[field] as string,
    onChange: (e: { target: { value: string } }) => set(field, e.target.value as never),
  })
  const setCriterion = (i: number, field: keyof CriterionRow, value: string) =>
    setInput((prev) => ({
      ...prev,
      criteria: withBlank(prev.criteria.map((row, j) => (j === i ? { ...row, [field]: value } : row)), BLANK_CRITERION),
    }))
  const setMetric = (i: number, field: keyof MetricRow, value: string) =>
    setInput((prev) => ({
      ...prev,
      metrics: withBlank(prev.metrics.map((row, j) => (j === i ? { ...row, [field]: value } : row)), BLANK_METRIC),
    }))

  const choices = options.dependency_groups.flatMap((g) => g.tickets)
  const knownKeys = useMemo(() => new Set(choices.map((c) => c.key)), [choices])
  const missingDeps = input.depends_on.filter((d) => !knownKeys.has(d))
  const reqIds = requirementIds(input.requirements)
  const hasCatalogue = Object.keys(options.requirements).length > 0

  const epicOptions = useMemo((): SearchOption[] => {
    const opts = options.epics.map((e) => ({ value: e.id, label: e.id + ' ' + e.name }))
    if (input.epic !== '' && !options.epics.some((e) => e.id === input.epic)) {
      opts.unshift({ value: input.epic, label: input.epic + ' (not in the epic list)' })
    }
    return opts
  }, [options.epics, input.epic])

  const dependencyOptions = useMemo((): SearchOption[] => {
    const opts: SearchOption[] = []
    for (const g of options.dependency_groups) {
      for (const t of g.tickets) {
        if (t.key === editKey) {
          continue
        }
        opts.push({ value: t.key, label: t.key + ' ' + t.summary, group: g.label })
      }
    }
    for (const d of missingDeps) {
      opts.push({ value: d, label: d + ' (not on the board)', group: 'Not on the board' })
    }
    return opts
  }, [options.dependency_groups, missingDeps, editKey])

  const bugOptions = useMemo((): SearchOption[] => {
    const opts = choices
      .filter((c) => c.key !== editKey)
      .map((c) => ({ value: c.key, label: c.key + ' ' + c.summary }))
    if (input.bug_of !== '' && !knownKeys.has(input.bug_of)) {
      opts.unshift({ value: input.bug_of, label: input.bug_of })
    }
    return opts
  }, [choices, input.bug_of, editKey, knownKeys])

  const bugField = (
    <>
      <label className="span-2" htmlFor="edit-bug-of">Bug in ticket
        <SearchLink
          id="edit-bug-of"
          multiple={false}
          value={input.bug_of}
          values={[]}
          options={bugOptions}
          placeholder="Search tickets…"
          emptyHint="No tickets match. Leave empty if this is not a bug in another ticket."
          onChange={(next) => set('bug_of', typeof next === 'string' ? next : '')}
        />
      </label>
      <p className="hint span-2">The agent gets that ticket's agent log, pull requests and commits, so it can see what was changed and why.</p>
    </>
  )

  async function submit(event: FormEvent) {
    event.preventDefault()
    setSaving(true)
    setError('')
    const payload: TicketInput = {
      ...input,
      criteria: input.criteria.filter((row) => !blankRow(row)),
      metrics: input.metrics.filter((row) => !blankRow(row)),
    }
    if (approving && proposal) {
      try {
        // The owner has seen the proposal as it is now, so a stale one is approved anyway.
        const result = await api.post<{ proposal: Proposal; notice: string }>(`/api/proposals/${proposal.id}/approve`, { payload, force: proposal.stale })
        flash.showNotice(result.notice)
        await client.invalidateQueries()
        const key = result.proposal.result?.key
        onDirty(false)
        onClose(typeof key === 'string' ? key : undefined)
      } catch (e) {
        setError(messageOf(e))
        const dialog = (event.target as HTMLElement).closest('dialog')
        dialog?.querySelector('.modal-body')?.scrollTo({ top: 0 })
      } finally {
        setSaving(false)
      }
      return
    }
    let body: unknown = payload
    if (files && files.length > 0) {
      const form = new FormData()
      form.append('data', JSON.stringify(payload))
      for (const file of Array.from(files)) {
        form.append('files', file)
      }
      body = form
    }
    if (proposing) {
      body = withReason(body, why)
    }
    try {
      const result = isNew
        ? await api.post<{ key: string; notice: string } | Proposed>(`/api/projects/${projectId}/tickets`, body)
        : await api.put<{ key: string; notice: string } | Proposed>(`/api/tickets/${seg(editKey)}`, body)
      if (isProposed(result)) {
        flash.showNotice(SENT)
        await client.invalidateQueries()
        onDirty(false)
        onClose()
        return
      }
      flash.showNotice(result.notice)
      await client.invalidateQueries()
      onDirty(false)
      onClose(result.key)
    } catch (e) {
      // A new ticket whose files failed is still created: say so on the board.
      if (e instanceof ApiError && typeof e.body.key === 'string' && e.body.key !== '') {
        flash.showError(new Error('Added ' + e.body.key + ', but not its files: ' + e.message))
        await client.invalidateQueries()
        onDirty(false)
        onClose(e.body.key)
        return
      }
      setError(messageOf(e))
      const dialog = (event.target as HTMLElement).closest('dialog')
      dialog?.querySelector('.modal-body')?.scrollTo({ top: 0 })
    } finally {
      setSaving(false)
    }
  }

  async function remove() {
    const result = await api.del<{ notice: string } | Proposed>(`/api/tickets/${seg(editKey)}`, { confirm: 'yes', reason: proposing ? why.trim() : '' })
    if (isProposed(result)) {
      flash.showNotice(SENT)
      onDirty(false)
      onClose()
      await client.invalidateQueries()
      return
    }
    flash.showNotice(result.notice)
    onDirty(false)
    onClose()
    // The ticket is gone: drop its query rather than refetch it.
    client.removeQueries({ queryKey: ['ticket', editKey] })
    await client.invalidateQueries()
  }

  const submitLabel = approving ? 'Approve' : proposing ? 'Propose' : isNew ? 'Add ticket' : 'Save'

  return (
    <>
      <div className="modal-body">
        {error !== '' && <p className="error" role="alert">{error}</p>}
        {approving && proposal?.stale && <p className="banner" role="alert">This ticket changed after the proposal was made. The form shows the proposal; approving it replaces the current version.</p>}
        {!isNew && !approving && <p><button type="button" className="secondary" onClick={() => onReportBug(editKey)}>Report a bug in this ticket</button></p>}
        <form id="ticket-edit-form" className="edit editor-form" onSubmit={(e) => void submit(e)}>
          <div className="editor-grid">
            <label className="span-2" htmlFor="edit-summary">Title
              <input id="edit-summary" maxLength={250} required autoFocus {...text('summary')} />
            </label>
            <label className="span-2" htmlFor="edit-description">Details
              <textarea
                id="edit-description"
                rows={4}
                maxLength={8000}
                placeholder="What should change, and how will you know it works?"
                {...text('description')}
              />
            </label>
            <label htmlFor="edit-priority">Priority
              <select id="edit-priority" value={input.priority} onChange={(e) => set('priority', e.target.value)}>
                <option value="">None</option>
                {options.priorities.map((p) => <option key={p} value={p}>{priorityLabel(p)}</option>)}
              </select>
            </label>
            {bugShownAbove && bugField}
            {approving ? (
              proposal && proposal.files.length > 0 && <p className="hint span-2">Files sent with the proposal: {proposal.files.map((f) => f.filename).join(', ')}. They are added to the ticket.</p>
            ) : (
              <div className="span-2 ticket-files">
                <label htmlFor="edit-files">Add files</label>
                <input id="edit-files" type="file" multiple onChange={(e) => setFiles(e.target.files)} />
              </div>
            )}
          </div>
          {proposing && (
            <WhyField id="edit-why-proposal" value={why} onChange={setWhy} />
          )}
          <details
            className="editor-more"
            open={moreOpen}
            onToggle={(e) => setMoreOpen((e.currentTarget as HTMLDetailsElement).open)}
          >
            <summary>{filled > 0 ? 'More options (' + filled + ' filled in)' : 'More options'}</summary>
            <MoreGroup title="Planning">
              <div className="editor-grid">
                <div>
                  <label htmlFor="edit-epic">Epic
                    <SearchLink
                      id="edit-epic"
                      multiple={false}
                      value={input.epic}
                      values={[]}
                      options={epicOptions}
                      placeholder="Search epics…"
                      emptyHint={options.epics.length === 0 ? 'No epics yet. Add one below.' : 'No epics match.'}
                      onChange={(next) => set('epic', typeof next === 'string' ? next : '')}
                    />
                  </label>
                  {!approving && (
                    <p className="hint epic-add">
                      <button type="button" className="text-button" onClick={() => setEpicOpen(true)}>{proposing ? 'Propose an epic' : 'Add epic'}</button>
                    </p>
                  )}
                </div>
                <label htmlFor="edit-phase">Phase
                  <input id="edit-phase" inputMode="numeric" maxLength={2} {...text('phase')} />
                </label>
                <label htmlFor="edit-estimate">Estimate, days
                  <input id="edit-estimate" inputMode="decimal" {...text('estimate')} />
                </label>
                <label htmlFor="edit-max-minutes">Time limit, minutes
                  <input id="edit-max-minutes" inputMode="numeric" maxLength={4} placeholder={String(options.max_minutes_default)} {...text('max_minutes')} />
                </label>
                {!bugShownAbove && bugField}
                <label className="span-2" htmlFor="edit-deps">Dependencies
                  <SearchLink
                    id="edit-deps"
                    multiple
                    value=""
                    values={input.depends_on}
                    options={dependencyOptions}
                    placeholder="Search tickets to depend on…"
                    emptyHint="No tickets match."
                    onChange={(next) => set('depends_on', Array.isArray(next) ? next : [])}
                  />
                </label>
              </div>
              <p className="hint">
                The ticket runs only after every dependency is done. Search and add tickets; new ones go at the end.
                {input.depends_on.length > 0 && ' Order: ' + input.depends_on.join(', ') + '.'}
              </p>
              {neededBy.length > 0 && <p className="hint">Needed by {neededBy.map((n) => n.id + (n.title !== '' ? ' ' + n.title : '')).join('; ')}. Change that on those tickets.</p>}
              <label className="check" htmlFor="edit-human-approval">
                <input id="edit-human-approval" type="checkbox" checked={input.human_approval ?? false}
                  onChange={(e) => set('human_approval', e.target.checked)} />
                I want to approve this before it is reviewed
              </label>
            </MoreGroup>
            <MoreGroup title="Background">
              <div className="editor-grid">
                <label htmlFor="edit-short">Short name
                  <input id="edit-short" maxLength={120} {...text('short_name')} />
                </label>
                <label htmlFor="edit-goal">Goal
                  <textarea id="edit-goal" rows={3} maxLength={8000} {...text('goal')} />
                </label>
                <label htmlFor="edit-why">Why it exists
                  <textarea id="edit-why" rows={3} maxLength={8000} {...text('why')} />
                </label>
                <label htmlFor="edit-provides">What it provides
                  <textarea id="edit-provides" rows={3} maxLength={8000} {...text('provides')} />
                </label>
                <label className="span-2" htmlFor="edit-requirements">Requirements this ticket delivers, one id per line
                  <textarea id="edit-requirements" rows={3} spellCheck={false} placeholder="FR-REG-04" {...text('requirements')} />
                </label>
              </div>
              {reqIds.length > 0 && (
                <ul className="req-preview">
                  {reqIds.map((rid, i) => (
                    <li key={rid + i}>
                      <strong>{rid}</strong> {rid in options.requirements ? options.requirements[rid] : <span className="hint">not in the requirements list</span>}
                    </li>
                  ))}
                </ul>
              )}
              <p className="hint">
                {hasCatalogue
                  ? <>Use ids from the <Link to={`/projects/${projectId}/requirements`} target="_blank" rel="noopener">requirements list</Link>. Each acceptance criterion below says which of them it proves, and the pull request must name them all.</>
                  : 'This project has no requirements list yet; it comes with the work items file. You can still type ids like FR-REG-04.'}
              </p>
            </MoreGroup>
            <MoreGroup title="Testing">
              <fieldset>
                <legend>Testing the review does by hand (optional)</legend>
                <p className="hint">The reviewer tests the change as a user. Tick what that test needs: only an agent that can do it gets the review.</p>
                {(options.test_needs ?? []).map((need) => (
                  <label key={need.id} className="check">
                    <input
                      type="checkbox"
                      checked={(input.test_needs ?? []).includes(need.id)}
                      onChange={(e) => set('test_needs', e.target.checked
                        ? [...(input.test_needs ?? []), need.id]
                        : (input.test_needs ?? []).filter((id) => id !== need.id))}
                    />{' '}
                    {need.id}: {need.label}
                  </label>
                ))}
                <label htmlFor="edit-test-instructions">How to test it
                  <textarea
                    id="edit-test-instructions"
                    rows={3}
                    maxLength={4000}
                    placeholder="Open /cart, add two items, remove one; the total updates."
                    value={input.test_instructions ?? ''}
                    onChange={(e) => set('test_instructions', e.target.value)}
                  />
                </label>
              </fieldset>
            </MoreGroup>
            <MoreGroup title="Scope and acceptance criteria">
              <div className="editor-grid">
                <label htmlFor="edit-terms">Terms, one per line<textarea id="edit-terms" rows={3} {...text('terms')} /></label>
                <label htmlFor="edit-tools">Tools this item registers, one per line<textarea id="edit-tools" rows={3} {...text('tools')} /></label>
                <label htmlFor="edit-in">In scope, one per line<textarea id="edit-in" rows={5} {...text('scope_in')} /></label>
                <label htmlFor="edit-out">Out of scope, one per line<textarea id="edit-out" rows={5} {...text('scope_out')} /></label>
                <label htmlFor="edit-deliver">Deliverables, one per line<textarea id="edit-deliver" rows={4} {...text('deliverables')} /></label>
                <label htmlFor="edit-entities">Persisted entities, one per line<textarea id="edit-entities" rows={4} {...text('entities')} /></label>
                <label htmlFor="edit-decisions">Decisions already made, one per line<textarea id="edit-decisions" rows={4} {...text('decisions')} /></label>
                <label htmlFor="edit-looks">What done looks like, one per line<textarea id="edit-looks" rows={4} {...text('looks')} /></label>
                <label htmlFor="edit-checks">Human checks, one per line<textarea id="edit-checks" rows={4} {...text('checks')} /></label>
                <label htmlFor="edit-dod">Definition of done, one per line<textarea id="edit-dod" rows={4} {...text('dod')} /></label>
              </div>
              <fieldset>
                <legend>Acceptance criteria</legend>
                <p className="hint">Leave a row blank to remove it. The empty row at the end adds another.</p>
                {input.criteria.map((ac, i) => (
                  <div className="ac" key={i}>
                    <label htmlFor={`ac-id-${i}`}>Id
                      <input id={`ac-id-${i}`} maxLength={20} placeholder="AC-1" value={ac.id} onChange={(e) => setCriterion(i, 'id', e.target.value)} />
                    </label>
                    <label htmlFor={`ac-text-${i}`}>Criterion
                      <textarea id={`ac-text-${i}`} rows={3} maxLength={8000} value={ac.criterion} onChange={(e) => setCriterion(i, 'criterion', e.target.value)} />
                    </label>
                    <label htmlFor={`ac-verify-${i}`}>Verification
                      <input id={`ac-verify-${i}`} maxLength={8000} value={ac.verification} onChange={(e) => setCriterion(i, 'verification', e.target.value)} />
                    </label>
                    <label htmlFor={`ac-threshold-${i}`}>Threshold
                      <input id={`ac-threshold-${i}`} maxLength={8000} value={ac.threshold} onChange={(e) => setCriterion(i, 'threshold', e.target.value)} />
                    </label>
                    <label htmlFor={`ac-covers-${i}`}>Proves requirements
                      <input id={`ac-covers-${i}`} maxLength={2000} placeholder="FR-REG-04, NFR-SEC-01" value={ac.covers} onChange={(e) => setCriterion(i, 'covers', e.target.value)} />
                    </label>
                  </div>
                ))}
              </fieldset>
              <fieldset>
                <legend>Metrics</legend>
                {input.metrics.map((m, i) => (
                  <div className="metric" key={i}>
                    <label htmlFor={`metric-name-${i}`}>Name
                      <input id={`metric-name-${i}`} maxLength={200} value={m.name} onChange={(e) => setMetric(i, 'name', e.target.value)} />
                    </label>
                    <label htmlFor={`metric-target-${i}`}>Target
                      <input id={`metric-target-${i}`} maxLength={8000} value={m.target} onChange={(e) => setMetric(i, 'target', e.target.value)} />
                    </label>
                    <label htmlFor={`metric-how-${i}`}>How it is measured
                      <input id={`metric-how-${i}`} maxLength={8000} value={m.how} onChange={(e) => setMetric(i, 'how', e.target.value)} />
                    </label>
                  </div>
                ))}
              </fieldset>
            </MoreGroup>
          </details>
          <p className="hint">
            {proposing
              ? 'Nothing changes on the board until a project owner approves this.'
              : isNew
                ? 'The ticket goes to To do and runs once its dependencies are done. Everything here is what the agent reads.'
                : 'Files already on the ticket can be removed there. Saving changes what the agent reads the next time this ticket runs. Importing the work items file again replaces a to-do or Needs human work item.'}
          </p>
        </form>
        {epicOpen && (
          <EpicDialog
            projectId={projectId}
            propose={proposing}
            onClose={(created) => {
              setEpicOpen(false)
              if (created !== undefined) {
                set('epic', created)
                void client.invalidateQueries({ queryKey: isNew ? ['ticket-form', projectId] : ['ticket', editKey] })
              }
            }}
          />
        )}
        {!isNew && !approving && (
          <p className="delete">
            <button type="button" className="danger" onClick={() => setConfirmDelete(true)}>{proposing ? 'Propose deleting it' : 'Delete ticket'}</button>
          </p>
        )}
        {confirmDelete && (
          <ConfirmDialog
            title={proposing ? `Propose deleting ${editKey}?` : `Delete ${editKey}?`}
            confirmLabel={proposing ? 'Propose deleting it' : 'Delete ticket'}
            onClose={() => setConfirmDelete(false)}
            onConfirm={remove}
          >
            {proposing ? (
              <p>The owners will be asked to delete <strong>{editKey}</strong>. Nothing changes until they approve.</p>
            ) : (
              <p><strong>{editKey}</strong> will be deleted. Its files are removed, and other tickets stop depending on it.</p>
            )}
          </ConfirmDialog>
        )}
      </div>
      <div className="modal-ticket-foot">
        <button type="button" className="ghost" onClick={onCancel}>Cancel</button>
        <button type="submit" form="ticket-edit-form" disabled={saving}>{submitLabel}</button>
      </div>
    </>
  )
}

function MoreGroup({ title, children }: { title: string; children: ReactNode }) {
  return (
    <section className="editor-more-group">
      <h3>{title}</h3>
      {children}
    </section>
  )
}
