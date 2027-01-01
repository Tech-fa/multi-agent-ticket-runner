// Shapes of the JSON API (backend/API.md).

export type Status = 'todo' | 'in_progress' | 'in_review' | 'human_approval' | 'need_help' | 'done'
/** Board column ids: ready_for_review and in_review hold tickets whose status is in_review. */
export type ColumnStatus = Status | 'ready_for_review'
export type HumanNeedKind = 'approve_work' | 'approve_github' | 'fix_problem'
export interface HumanNeed {
  kind: HumanNeedKind
  label: string
  action: string
  next: string
  progress: string
  pr_url: string | null
  move_to_todo: boolean
  can_act?: boolean
  who_can_act?: string
}
export type RunnerState = 'on' | 'stopping' | 'off'

export type Role = 'admin' | 'owner' | 'member'

export interface User {
  id: number
  login: string
  name: string
  avatar_url: string
  role: 'admin' | 'user'
}

export interface Membership {
  id: number
  project_id: number
  project_name: string
  role: 'owner' | 'member'
  status: 'pending' | 'approved' | 'rejected'
  note: string
  decision_note: string
  requested_at: string
  decided_at: string
}

export interface Session {
  signed_in: boolean
  csrf: string
  configured: boolean
  github_enabled: boolean
  password_enabled: boolean
  user: User | null
  memberships: Membership[]
  /** The server's app version (backend/pyproject.toml). */
  version?: string
  email_enabled?: boolean
  notify_email?: string
  github_email?: string
  notify_email_pending?: string
  has_notify_address?: boolean
}

export interface UserSummary {
  id: number
  login: string
  name: string
  avatar_url: string
}

/** A person's access to the project's GitHub repository: write, read, none, unknown, or '' with no repository. */
export type GitHubAccessLevel = '' | 'write' | 'read' | 'none' | 'unknown'

export interface JoinRequest extends Membership {
  user: UserSummary
  github_repo: string
  github_access: GitHubAccessLevel
  app_may_write?: boolean
}

export interface Member {
  user: UserSummary
  role: 'owner' | 'member'
  since: string
  github_access: GitHubAccessLevel
  app_may_write?: boolean
}

/** An open invitation as the project's owners see it. may_sign_in false: the sign-in allowlist keeps them out. */
export interface Invitation {
  id: number
  login: string
  avatar_url: string
  invited_by: string
  created_at: string
  may_sign_in: boolean
}

/** GET /api/invitations: the signed-in person's own. The project's name and who sent it, nothing else. */
export interface MyInvitation {
  id: number
  project_name: string
  invited_by: string
}

export type BudgetPeriod = 'day' | 'week' | 'month'

/** GET /api/projects/{id}/budget: the user's own token budget for one project and what the current period has used. */
export interface TokenBudget {
  project_id?: number
  max_tokens: number | null
  period: BudgetPeriod
  timezone: string
  window_start: string
  resets_at: string
  resets_at_local: string
  used: number
  remaining: number | null
  exceeded: boolean
  runs: number
  breakdown: { input: number; output: number; cache_read: number; cache_write: number }
  summary: string
}

export interface MyAgent {
  machine: string
  agent: string
  last_seen: string
  project_id: number
}

export interface AgentsMe {
  connected: boolean
  agents: MyAgent[]
}

export interface ApiToken {
  id: number
  machine: string
  prefix: string
  created_at: string
  last_used_at: string
  last_used_address: string
  revoked_at: string
}

export interface DeviceInfo {
  user_code: string
  machine: string
  expires_at: string
  approved: boolean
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
  /** true: owners' agents may change tickets and requirements without a proposal. */
  agents_direct: boolean
  /** false: no UI, so no design theme is asked for and tickets never wait for one. */
  needs_design: boolean
  human_interview: boolean
  /** true: people outside the project cannot see that it exists, and it has no public board. */
  hidden: boolean
  testing_branch: string
  parallel: number
  github_repo: string
  installed: boolean
  review_threshold: number
  runner: RunnerState
  hue: number
  initials: string
  created_at: string
  updated_at: string
  role: Role | null
  can_edit: boolean
  can_propose: boolean
  /** Owners (and the admin) in GET /api/projects: proposals waiting in the inbox. */
  pending_proposals?: number | null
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
  agents_read?: boolean
  default?: boolean
  can_move?: boolean
}

/** The project's GitHub panel: the repository, the App install, ticket-runner.yml and the cached skills. */
export interface GitHubView {
  github_repo: string
  app_configured: boolean
  installed: boolean
  install_url: string
  app_may_write: boolean
  default_branch: string
  base_branch: string
  config: {
    sha: string
    json: Record<string, unknown> | null
    error: string
    warnings: string[]
    checked_at: string
    from_file?: string[]
    defaults?: boolean
  }
  skills: SkillFile[]
  knowledge?: {
    missing: boolean
    has_agents: boolean
    has_knowledge: boolean
    ticket_added: boolean
    pending: boolean
    can_add: boolean
  }
}

export interface SkillFile {
  path: string
  kind: 'always' | 'when_relevant'
  size: number
  sha: string
}

export interface SkillContent extends SkillFile {
  content: string
  fetched_at: string
}

export interface KnowledgeList {
  folder: string
  commit: string
  fetched_at: string
  github_repo: string
  base_branch: string
  warnings: string[]
  pages: { path: string; title: string; size: number; sha: string }[]
  missing_description?: boolean
  ticket_added?: boolean
  can_add_ticket?: boolean
}

export interface KnowledgePage {
  path: string
  title: string
  size: number
  sha: string
  content: string
  fetched_at: string
  commit: string
}

export interface ExportFile {
  path: string
  content: string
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
  /** What the reviewer's hands-on test needs: browser, desktop, mobile. */
  test_needs: string[]
  test_instructions: string
  help_note: string
  /** need_help only: the latest steps for the person, shown above the attempt history. */
  help_steps?: string
  /** need_help only: suggested text when moving the ticket back to to-do. */
  help_reply?: string
  /** need_help only: a pull request change that may mean the cause is fixed. */
  help_ready?: { kind: string; summary: string; at: string; sha: string; reply: string } | null
  /** need_help only: the column it was in when it blocked (in_progress or in_review). */
  blocked_from?: string
  blocked_from_label?: string
  evidence: string
  pr_urls: string[]
  prs: { url: string | null; number: number | null; label: string; host: string }[]
  pr_comments: { author: string; body: string; url: string | null }[]
  review_first: boolean
  human_approval: boolean
  needs_human_approval: boolean
  depends_on: string[]
  blockers: { key: string; status: string }[]
  spec: Spec | null
  criteria: Criterion[]
  requirements: { id: string; text: string; proved_by: string[] }[]
  files: FileInfo[]
  /** The ticket has job runs or agent output: the Log page shows them. */
  has_log: boolean
  /** Blocked tickets: besides the project's owners, who answers it (whose agent ran it last), and whether you can. */
  blocked_for?: { id: number; login: string } | null
  can_answer?: boolean
  /** In review with nobody reviewing: why (CI, no agent connected, …). */
  review_wait?: string
  editable: boolean
  created_at: string
  updated_at: string
  /** Jobs API (GitHub projects): who implements it, reviews it, authored the pull request, is assigned. */
  claim?: JobPerson | null
  reviewer?: JobPerson | null
  author?: Person | null
  assignee?: Person | null
  /** Approved, not merged yet: a merge job merges it (merging while one runs). */
  approved_by?: Person | null
  merging?: boolean
  /** Approved, but GitHub still needs a person (CODEOWNERS or a required review). */
  owner_wait_note?: string
  /** Present when the ticket waits in the Needs human column. */
  human_need?: HumanNeed | null
  ci_state?: '' | 'pending' | 'passed' | 'failed' | 'none'
  review_rounds?: number
  usage_total?: UsageTotal | null
  position?: number
  movable?: boolean
  can_move_up?: boolean
  can_move_down?: boolean
}

export interface Person {
  id: number
  login: string
  avatar_url: string
}

export interface JobPerson extends Person {
  machine: string
  agent: string
  model: string
  since: string
  last_heartbeat: string
  lease_expires_at: string
}

export interface UsageTotal {
  input_tokens: number
  output_tokens: number
  cache_read_tokens: number
  cache_write_tokens: number
  total_tokens: number
  cost_usd: number | null
  runs: number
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
  status: ColumnStatus
  label: string
  count: number
  tickets: Card[]
}

export interface ProjectAgent {
  user_id: number
  login: string
  machine: string
  agent: string
  /** active: holds a job here; idle: waiting for work; limited: its owner's token budget is reached;
      usage_limit: waiting for the agent's own usage limit. */
  state: 'active' | 'idle' | 'limited' | 'usage_limit'
  jobs: { kind: string; key: string }[]
  last_seen: string
  limit_until?: string
}

export interface ProjectAgents {
  connected: number
  active: number
  idle: number
  limited: number
  waiting?: number
  agents: ProjectAgent[]
}

export interface NeedsYouItem {
  kind: 'answer' | 'approve' | 'github_approve'
  key: string
  /** github_approve: the pull request on github.com, rebuilt from the URL stored on the ticket. */
  pr_url?: string
}

export interface Board {
  project: Project
  role: Role
  can_edit: boolean
  can_propose: boolean
  pending_proposals: number | null
  runner_error: string
  directory_missing: boolean
  checkout_problems: { field: string; label: string; problem: string; message: string }[]
  epic_filter: string
  epics: Epic[]
  columns: Column[]
  total: number
  requirements: Record<string, string>
  glossary: Record<string, string>
  /** Connected trun loops working on this project (services/presence.py). */
  agents: ProjectAgents
  needs_you: NeedsYouItem[]
}

/** GET /api/projects/{id}/tickets: one page of cards in a board column. */
export interface ColumnTickets {
  column: ColumnStatus
  label: string
  count: number
  tickets: Card[]
  offset: number
  limit: number
  has_more: boolean
  q: string
  epic_filter: string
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
  human_approval?: boolean
  bug_of: string
  depends_on: string[]
  /** Optional; left out, the saved values stay. */
  test_needs?: string[]
  test_instructions?: string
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
  test_needs?: { id: string; label: string }[]
}

export interface NewTicketForm {
  input: TicketInput
  details_open: boolean
  options: FormOptions
}

export interface TicketDetail {
  ticket: Card
  editable: boolean
  role: Role
  can_edit: boolean
  can_propose: boolean
  input: TicketInput | null
  details_open: boolean
  needed_by: { id: string; title: string }[]
  options: FormOptions | null
}

export interface TicketRun {
  run_id: string
  kind: 'implement' | 'review' | 'draft' | 'merge'
  login: string
  machine: string
  agent: string
  model: string
  started_at: string
  ended_at: string
  last_heartbeat: string
  outcome: string
  note: string
  total_tokens: number
}

export interface TicketLog {
  ticket: { key: string; summary: string; status: Status; project_id: number; help_note: string; help_steps?: string; help_reply?: string }
  runs: TicketRun[]
  entries: { role: 'agent' | 'you' | 'tool' | 'note'; text: string }[]
}

export interface RequirementCounts {
  added: number
  updated: number
  unchanged: number
  removed: number
}

export interface ImportCheck {
  checked: true
  work_items: number
  epics: number
  /** The file has requirements and no work items: only the catalogue changes. */
  requirements_only: boolean
  requirements: RequirementCounts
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
  role: Role
  can_edit: boolean
  can_propose: boolean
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

export type ProposalKind =
  | 'ticket_create' | 'ticket_edit' | 'ticket_delete' | 'ticket_requeue'
  | 'requirement_add' | 'requirement_edit' | 'requirement_delete'
  | 'import' | 'draft_queue' | 'design_set'

export type ProposalStatus = 'pending' | 'approved' | 'rejected' | 'withdrawn'

export interface UserBrief {
  id: number
  login: string
  avatar_url: string
}

/** A member's change waiting for (or decided by) a project owner. */
export interface Proposal {
  id: number
  project_id: number
  project_name: string
  kind: ProposalKind
  kind_label: string
  target_key: string
  payload: Record<string, unknown>
  files: { filename: string; size: number }[]
  base_updated_at: string
  proposer: UserBrief | null
  via: 'web' | 'agent'
  from_ticket: string
  reason: string
  status: ProposalStatus
  decided_by: UserBrief | null
  decided_at: string
  decision_note: string
  result: Record<string, unknown> | null
  created_at: string
  updated_at: string
  stale: boolean
  current: Record<string, unknown> | null
  diff: { field: string; label: string; old: string; new: string }[]
  fields: { field: string; label: string; value: string }[]
  editable: boolean
}

export interface ProjectProposals {
  project_id: number
  role: Role
  can_decide: boolean
  pending: number | null
  proposals: Proposal[]
}

/** What a member's write returns: 202 with the stored proposal. */
export interface Proposed {
  proposal: Proposal
  notice: string
}

export interface HistoryEvent {
  id: number
  project_id: number
  ticket_key: string
  kind: string
  label: string
  detail: Record<string, unknown>
  user: UserBrief | null
  created_at: string
}

/** How many runs have known tokens, and how many do not. A merge uses no agent and is in neither. */
export interface UsageCoverage {
  measured_runs: number
  unmeasured_runs: number
}

/** One block of numbers on the Usage page: tokens, runs and the known cost. */
export interface UsageNumbers extends UsageCoverage {
  runs: number
  input: number
  output: number
  cache_read: number
  cache_write: number
  total: number
  /** The sum of the costs agents reported (an API-price estimate); null when none did. */
  cost_usd: number | null
}

export interface UsageTotals extends UsageNumbers {
  cost_known_runs: number
  by_source: { measured: number; self_reported: number; unavailable: number }
}

export interface UsageGroup extends UsageNumbers {
  key: string | number
  label: string
  avatar_url?: string
}

export type UsageGroupBy = 'user' | 'project' | 'ticket' | 'kind' | 'agent' | 'model' | 'day'

export interface UsageReport {
  from: string
  to: string
  group: UsageGroupBy
  /** all: the admin; owner: owns a project in view; member: only their own rows. */
  scope: 'all' | 'owner' | 'member'
  totals: UsageTotals
  groups: UsageGroup[]
  merged_tickets: number
  tokens_per_merged_ticket: number | null
  top_tickets: (UsageCoverage & { key: string; summary: string; project_id: number; total: number; runs: number })[]
  /** Everyone's totals of the projects where the viewer is a plain member. */
  project_totals: (UsageTotals & { project_id: number; project_name: string })[]
  filters: {
    projects: { id: number; name: string; role: string }[]
    users: UserBrief[]
  }
}

/** Tickets and tokens on the Contributions section of the project settings, over all time. */
export interface ContributionNumbers extends UsageNumbers {
  /** Done tickets with a pull request handed in by the agent. */
  tickets_done: number
  tickets_reviewed: number
}

/** One person's coding agent in a project. */
export interface AgentContribution extends ContributionNumbers {
  user: UserBrief
  agent: string
  last_run_at: string
}

export interface Contributions {
  /** member: `agents` holds only the viewer's own. */
  scope: 'all' | 'owner' | 'member'
  agents: AgentContribution[]
  /** Everyone's, whatever the scope. */
  totals: ContributionNumbers
}

/** One job run of a ticket, for the card history. */
export interface TicketRun {
  run_id: string
  kind: 'implement' | 'review' | 'draft' | 'merge'
  user: UserBrief
  machine: string
  agent: string
  model: string
  started_at: string
  ended_at: string
  duration_seconds: number | null
  outcome: string
  usage: {
    input_tokens: number
    output_tokens: number
    cache_read_tokens: number
    cache_write_tokens: number
    total_tokens: number
    cost_usd: number | null
    model: string
    source: 'measured' | 'self_reported' | 'unavailable'
  }
}

export interface TicketRuns {
  key: string
  runs: TicketRun[]
  totals: UsageNumbers
}

export interface PublicTicket {
  key: string
  title: string
  priority: string
  label: string
  action: string
  next: string
  progress: string
  pr_url: string | null
}

export interface PublicColumn {
  name: string
  count: number
  tickets: PublicTicket[]
}

export interface PublicBoard {
  name: string
  columns: PublicColumn[]
}

/** GET /api/public/projects: a public board as the side bar shows it. */
export interface PublicProject {
  id: number
  name: string
  hue: number
  initials: string
}

export interface PublicProjectList {
  projects: PublicProject[]
}

export interface ShareTicket {
  key: string
  title: string
  details: string
  status: string
  priority: string
  epic: string
  dependencies: string[]
  goal: string
  scope: { in: string[]; out: string[] }
  acceptance_criteria: { id: string; criterion: string; verification: string; threshold: string }[]
  label: string
  action: string
  next: string
  progress: string
  pr_url: string | null
}

export interface Sharing {
  public_board: boolean
  public_url: string
  share_url: string
}
