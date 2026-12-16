// Shapes of the JSON API (backend/API.md).

export type Status = 'todo' | 'in_progress' | 'in_review' | 'need_help' | 'done'
export type RunnerState = 'on' | 'stopping' | 'off'

export interface Session {
  signed_in: boolean
  csrf: string
  configured: boolean
  username?: string
}

export interface Project {
  id: number
  name: string
  directory: string
  base_branch: string
  checkout_skill: string
  key_prefix: string
  cypress_directory: string
  auto_approve: boolean
  parallel: number
  runner: RunnerState
  hue: number
  initials: string
  created_at: string
  updated_at: string
}

export interface ProjectList {
  projects: Project[]
  current_id: number | null
}

export interface Checkout {
  field: string
  label: string
  path: string
  problem: string
  host: string
}

export interface ProjectDocument {
  id: number
  role: 'skill' | 'knowledge'
  title: string
  body: string
  updated_at: string
}

export interface ProjectDetail {
  project: Project
  checkouts: Checkout[]
  documents: ProjectDocument[]
  style: string
  style_page_url: string
}

export interface FileInfo {
  id: number
  filename: string
  mime: string
  size: number
  is_image: boolean
  url: string
  created_at: string
}

export interface Criterion {
  id: string
  criterion: string
  verification: string
  threshold: string
  covers: string[]
}

export interface SpecRef {
  id?: string
  title?: string
}

/** The work item spec as stored; every field is optional. */
export interface Spec {
  goal?: string
  context?: {
    short_name?: string
    why?: string
    provides?: string
    builds_on?: SpecRef[]
    needed_by?: SpecRef[]
    terms?: string[]
  }
  decisions?: string[]
  done_looks_like?: string[]
  human_checks?: string[]
  definition_of_done?: string[]
  acceptance_criteria?: unknown[]
  [key: string]: unknown
}

export interface Card {
  key: string
  id: number
  project_id: number
  status: Status
  summary: string
  description: string
  epic: string
  epic_name: string
  epic_description: string
  epic_hue: number | null
  phase: number | null
  priority: string
  estimate_days: number | null
  estimate_label: string
  max_minutes: number | null
  bug_of: string
  help_note: string
  evidence: string
  pr_urls: string[]
  prs: { url: string | null; number: number | null; label: string; host: string }[]
  pr_comments: { author: string; body: string; url: string | null }[]
  review_first: boolean
  depends_on: string[]
  blockers: { key: string; status: string }[]
  spec: Spec | null
  criteria: Criterion[]
  requirements: { id: string; text: string; proved_by: string[] }[]
  files: FileInfo[]
  has_chat: boolean
  editable: boolean
  created_at: string
  updated_at: string
  position?: number
  movable?: boolean
  can_move_up?: boolean
  can_move_down?: boolean
}

export interface Epic {
  id: string
  name: string
  description: string
  hue: number
  done: number
  total: number
}

export interface Column {
  status: Status
  label: string
  count: number
  tickets: Card[]
}

export interface Board {
  project: Project
  runner_error: string
  directory_missing: boolean
  checkout_problems: { field: string; label: string; problem: string; message: string }[]
  epic_filter: string
  epics: Epic[]
  columns: Column[]
  total: number
  requirements: Record<string, string>
  glossary: Record<string, string>
}

export interface CriterionRow {
  id: string
  criterion: string
  verification: string
  threshold: string
  covers: string
}

export interface MetricRow {
  name: string
  target: string
  how: string
}

export interface TicketInput {
  summary: string
  description: string
  epic: string
  phase: string
  priority: string
  estimate: string
  max_minutes: string
  bug_of: string
  depends_on: string[]
  goal: string
  short_name: string
  why: string
  provides: string
  terms: string
  scope_in: string
  scope_out: string
  deliverables: string
  tools: string
  entities: string
  decisions: string
  looks: string
  checks: string
  dod: string
  requirements: string
  criteria: CriterionRow[]
  metrics: MetricRow[]
}

export interface FormOptions {
  epics: { id: string; name: string; description: string }[]
  dependency_groups: { group: string; label: string; tickets: { key: string; summary: string; status: string }[] }[]
  missing_dependencies: string[]
  priorities: string[]
  requirements: Record<string, string>
  max_minutes_default: number
}

export interface NewTicketForm {
  input: TicketInput
  details_open: boolean
  options: FormOptions
}

export interface TicketDetail {
  ticket: Card
  editable: boolean
  input: TicketInput | null
  details_open: boolean
  needed_by: { id: string; title: string }[]
  options: FormOptions | null
}

export interface ChatData {
  ticket: { key: string; summary: string; status: Status; project_id: number }
  entries: { role: 'agent' | 'you' | 'tool' | 'note'; text: string }[]
}

export interface ImportCheck {
  checked: true
  work_items: number
  epics: number
  notice: string
}

export interface ImportDone {
  checked: false
  result: Record<string, unknown>
  notice: string
}

export interface Requirement {
  text: string
  kind: string
  priority: string
  source: string
  origin?: string
}

export interface RequirementRow {
  id: string
  requirement: Requirement
  in_catalogue: boolean
  in_draft: boolean
  tickets: { key: string; status: string; criteria: string[] }[]
  state: string
  state_label: string
  unproved: boolean
  can_delete: boolean
}

export interface PlanTicket {
  summary?: string
  description?: string
  priority?: string
  epic?: string
  estimate?: string | number
  requirements?: string
  depends_on?: string[]
  scope_in?: string
  scope_out?: string
  criteria?: { id?: string; criterion?: string; verification?: string; threshold?: string; covers?: string }[]
}

export interface DraftPlan {
  summary?: string
  links?: { ticket: string; requirements: string[]; reason?: string }[]
  tickets?: PlanTicket[]
}

export interface Draft {
  id: number
  status: string
  status_label: string
  requirement_ids: string[]
  note: string
  error: string
  created_at: string
  created_keys: string[]
  plan: DraftPlan | null
  can_accept: boolean
  can_retry: boolean
  can_discard: boolean
}

export interface RequirementsPage {
  project_id: number
  kinds: Record<string, string>
  priorities: Record<string, string>
  states: Record<string, string>
  counts: Record<string, number>
  unproved: number
  total: number
  filter: { state: string; kind: string }
  kinds_present: string[]
  rows: RequirementRow[]
  drafts: Draft[]
  runner_on: boolean
  stopped_with_open_drafts: boolean
  has_directory: boolean
}

export interface MapItem {
  id: string
  t: string
  s: string
  e: string
  p: number
  d: number
  pr: string
  st: string
  dep: string[]
  nb: string[]
  goal: string
  why: string
  pv: string
  terms: string[]
  ac: number
}

export interface MapRefsHolder {
  title?: string
  text?: string
  refs?: string[]
}

export interface MapOverview {
  summary?: string
  commitments?: MapRefsHolder[]
  session_flow?: MapRefsHolder[]
  architecture?: {
    boundary?: string
    layers?: (MapRefsHolder & { name?: string; kind?: string })[]
    external?: MapRefsHolder & { name?: string }
  }
  masking_example?: { before?: string; steps?: string; after?: string; note?: string }
  phases?: { phase?: number; title?: string; text?: string }[]
}

export interface MapData {
  project: string
  version: string
  imported_at: string
  overview: MapOverview | null
  tech_stack: { note?: string; choices?: { area?: string; choice?: string }[] } | null
  epics: Record<string, string>
  glossary: { term: string; definition: string }[]
  items: MapItem[]
  critical: string[]
  critical_days: number
  project_id: number
  counts: Record<string, number>
  total_days: number
  total_days_label: string
  critical_days_label: string
  phase_titles: Record<string, string>
  phase_numbers: number[]
}
