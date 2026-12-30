"""The request and response shapes of the API, for the OpenAPI document (/api/openapi.json, /api/docs).

They document; they do not validate. The handlers still read their JSON with forms.read_body() and check it in
the services, so the behaviour and the error messages stay those of the services. A response model only
describes: every handler returns its own JSON response, which FastAPI sends as it is.

A request body is attached with json_body(Model) / multipart_body(Model) (openapi_extra), and its schema is
added to components.schemas by openapi.install_openapi().
"""

from __future__ import annotations

from typing import Any, Literal, Optional

from pydantic import BaseModel, ConfigDict, Field

# --- attaching request bodies -----------------------------------------------------------------------------

BODY_MODELS: dict[str, type[BaseModel]] = {}


def _ref(model: type[BaseModel]) -> dict:
    BODY_MODELS[model.__name__] = model
    return {"$ref": "#/components/schemas/" + model.__name__}


def json_body(model: type[BaseModel], required: bool = True, form_too: bool = False) -> dict:
    """openapi_extra for a JSON body. form_too: the endpoint also takes the same fields as a form."""
    content: dict[str, Any] = {"application/json": {"schema": _ref(model)}}
    if form_too:
        content["application/x-www-form-urlencoded"] = {"schema": _ref(model)}
    return {"requestBody": {"required": required, "content": content}}


def multipart_body(model: type[BaseModel], required: bool = True) -> dict:
    return {"requestBody": {"required": required, "content": {"multipart/form-data": {"schema": _ref(model)}}}}


class _Doc(BaseModel):
    model_config = ConfigDict(extra="allow")


# --- common -----------------------------------------------------------------------------------------------

class ErrorOut(BaseModel):
    """Every error: a sentence meant for the person. Some errors add fields (see each endpoint)."""
    error: str = Field(examples=["Only a project owner can do this."])


class NoticeOut(BaseModel):
    notice: str


class UserBrief(BaseModel):
    id: int
    login: str
    avatar_url: str = ""


class UserSummary(UserBrief):
    name: str = ""


class WhyFields(BaseModel):
    """Read only when the caller is a member, so the change becomes a proposal."""
    reason: Optional[str] = Field(None, description="Why (the owners read it). Only for a member's proposal.")
    from_ticket: Optional[str] = Field(None, description="The ticket this came up in (an agent sets it). Only for a member's proposal.")


# --- projects ---------------------------------------------------------------------------------------------

PARALLEL = Field(None, ge=1, le=8, description="How many of the project's tickets may be in progress at once (1 to 8). Default 1.")
REVIEW_THRESHOLD = Field(None, ge=1, le=50, description="When this many pull requests wait for review, agents review before they implement (1 to 50). Default 3.")
LEGACY = " Legacy: only for projects run by the server's own agent from a local checkout. Leave it out for GitHub projects."


class ProjectCreateIn(BaseModel):
    name: str = Field(min_length=1, max_length=80, examples=["Shop"])
    github_repo: Optional[str] = Field(
        None, examples=["acme/shop"],
        description="owner/name (a github.com URL, a trailing .git, or extra path is accepted). The ticket-runner GitHub App must be "
                    "installed on it: otherwise 400 with install_url. When the App is not configured on this server, "
                    "a repository cannot be linked yet (400). Empty or left out: no repository yet (link it later).")
    base_branch: Optional[str] = Field("main", description="The branch pull requests target. Default main.")
    key_prefix: Optional[str] = Field("T", description="Ticket keys start with it (T-1, T-2). A letter, then letters and digits. Default T.")
    parallel: Optional[int] = PARALLEL
    review_threshold: Optional[int] = REVIEW_THRESHOLD
    auto_approve: Optional[bool] = Field(None, description="Legacy projects: merge a ticket in review without a person. A GitHub project is reviewed by its members' agents instead. Default false.")
    needs_design: Optional[bool] = Field(True, description="The project has a UI and starts with a design theme (docs/design.md): "
                                         "until it is ready, implement tickets wait for the design ticket. false for "
                                         "projects with no UI (an API, a library). Default true; can be changed later.")
    write_knowledge: Optional[bool] = Field(True, description="When true (default), add a first ticket that writes AGENTS.md "
                                           "and docs/knowledge/ if the repository lacks them. false: no ticket.")
    human_interview: Optional[bool] = Field(None, description="When on, pull requests target the testing branch before merging to the base branch.")
    testing_branch: Optional[str] = Field(None, description="Required when human_interview is on.")
    directory: Optional[str] = Field(None, deprecated=True, description="A checkout on the server." + LEGACY)
    checkout_skill: Optional[str] = Field(None, deprecated=True, description="A skill file inside directory." + LEGACY)
    cypress_directory: Optional[str] = Field(None, deprecated=True, description="A Cypress tests checkout on the server." + LEGACY)


class ProjectUpdateIn(BaseModel):
    """A field left out keeps its stored value."""
    name: Optional[str] = Field(None, min_length=1, max_length=80)
    github_repo: Optional[str] = Field(None, description="owner/name, checked against the GitHub App when it changes. Empty unlinks.")
    base_branch: Optional[str] = None
    key_prefix: Optional[str] = None
    parallel: Optional[int] = PARALLEL
    review_threshold: Optional[int] = REVIEW_THRESHOLD
    auto_approve: Optional[bool] = None
    agents_direct: Optional[bool] = Field(None, description="When true, owners' agents may change tickets and requirements directly in a project with more than one member.")
    hidden: Optional[bool] = Field(None, description="true: only members, invited people and the admin may know the project exists. Turns the public board off.")
    needs_design: Optional[bool] = Field(None, description="See ProjectCreateIn. Turning it off releases tickets waiting for the design.")
    human_interview: Optional[bool] = Field(None, description="When on, pull requests target the testing branch before merging to the base branch.")
    testing_branch: Optional[str] = Field(None, description="Required when human_interview is on.")
    directory: Optional[str] = Field(None, deprecated=True, description=LEGACY.strip())
    checkout_skill: Optional[str] = Field(None, deprecated=True, description=LEGACY.strip())
    cypress_directory: Optional[str] = Field(None, deprecated=True, description=LEGACY.strip())


class ProjectOut(BaseModel):
    id: int
    name: str
    github_repo: str = Field(description="owner/name, or empty when no repository is linked.")
    installed: bool = Field(description="The GitHub App is installed on github_repo.")
    base_branch: str
    key_prefix: str
    parallel: int
    review_threshold: int
    auto_approve: bool
    agents_direct: bool = Field(description="true: owners' agents may change tickets and requirements directly.")
    needs_design: bool = Field(description="false: no design theme is asked for and implement tickets never wait for one.")
    human_interview: bool = Field(description="When on, agents open pull requests against the testing branch.")
    hidden: bool = Field(description="true: people outside the project cannot see that it exists.")
    testing_branch: str = Field(description="The branch human interview uses; empty when human_interview is off.")
    runner: Literal["on", "stopping", "off"] = Field(description="The server's own runner (legacy projects).")
    hue: int
    initials: str
    created_at: str
    updated_at: str
    role: Optional[Literal["admin", "owner", "member"]] = Field(description="The caller's role in the project.")
    can_edit: bool = Field(description="The caller is an owner or the admin.")
    can_propose: bool = Field(description="The caller is a member: their changes become proposals.")
    directory: str = Field(description="Legacy.")
    checkout_skill: str = Field(description="Legacy.")
    cypress_directory: str = Field(description="Legacy.")


class ProjectListItem(ProjectOut):
    pending_proposals: Optional[int] = Field(description="Proposals waiting for the owners (null for a member).")


class ProjectListOut(BaseModel):
    projects: list[ProjectListItem]
    current_id: Optional[int]


class ProjectSaved(BaseModel):
    project: ProjectOut
    notice: str


class ProjectOnly(BaseModel):
    project: ProjectOut


class RepoNotInstalledOut(ErrorOut):
    install_url: str = Field(description="Where to install the GitHub App.")
    github_repo: str


class Checkout(BaseModel):
    field: str
    label: str
    path: str
    problem: str
    host: str


class ProjectDocument(BaseModel):
    id: int
    role: Literal["skill", "knowledge"]
    title: str
    body: str
    updated_at: str


class ProjectDetailOut(BaseModel):
    project: ProjectOut
    checkouts: list[Checkout] = Field(description="Legacy: the server checkouts and what is wrong with them.")
    documents: list[ProjectDocument]
    style: str
    style_page_url: str


class ParallelIn(BaseModel):
    parallel: int = Field(ge=1, le=8)


class AutoApproveIn(BaseModel):
    auto_approve: bool


class CypressIn(BaseModel):
    cypress_directory: str = Field(description=LEGACY.strip())


class DocumentIn(BaseModel):
    role: Literal["skill", "knowledge"]
    title: str
    body: str


class DocumentSaved(BaseModel):
    id: int
    notice: str


# --- requirements -----------------------------------------------------------------------------------------

RequirementKind = Literal["functional", "non-functional", "business", "constraint", "interface", "data", "transition"]
RequirementPriority = Literal["must", "should", "could", ""]

KIND_TEXT = ("functional (FR), non-functional (NFR), business (BR), constraint (CON), interface (IFR), data (DR), "
             "transition (TR). The bracket is the id prefix a new requirement gets when no id is given.")
ID_TEXT = ("Uppercase: a letter, up to 9 more letters or digits, then 1 to 3 parts of up to 10 letters or digits "
           "joined by '-': FR-04, FR-REG-04, NFR-SEC-01. Empty: the next free id for the kind and area (FR-RSK-03 "
           "after FR-RSK-02).")


class RequirementIn(WhyFields):
    kind: RequirementKind = Field(description=KIND_TEXT)
    text: str = Field(min_length=1, max_length=2000, description="1 to 2000 characters.")
    priority: Optional[RequirementPriority] = Field(None, description="must, should, could, or empty.")
    area: Optional[str] = Field(None, pattern=r"^[A-Za-z0-9]{0,10}$",
                                description="Up to 10 letters or digits (RSK). Used for the generated id: FR-RSK-01.")
    id: Optional[str] = Field(None, description=ID_TEXT, examples=["FR-REG-04"])
    source: Optional[str] = Field(None, max_length=200, description="Where it came from (a document, a meeting). Up to 200 characters.")


class RequirementEditIn(WhyFields):
    """The id never changes. kind may stay an old value the catalogue already has."""
    kind: RequirementKind
    text: str = Field(min_length=1, max_length=2000)
    priority: Optional[RequirementPriority] = None
    source: Optional[str] = Field(None, max_length=200)


class Requirement(_Doc):
    text: str
    kind: str
    priority: str = ""
    source: str = ""
    origin: Optional[str] = Field(None, description='"board" when added here (it survives a re-import).')


class RequirementRow(BaseModel):
    id: str
    requirement: Requirement
    in_catalogue: bool
    in_draft: bool
    tickets: list[dict[str, Any]] = Field(description="The tickets that deliver it, with their acceptance criteria.")
    state: Literal["none", "todo", "in_progress", "in_review", "done"]
    state_label: str
    unproved: bool = Field(description="Every ticket of it has no acceptance criterion that covers it.")
    can_delete: bool


class DraftOut(BaseModel):
    id: int
    status: Literal["queued", "running", "ready", "failed", "accepted", "discarded"]
    status_label: str
    requirement_ids: list[str]
    note: str
    error: str
    created_at: str
    created_keys: list[str]
    plan: Optional[dict[str, Any]] = Field(description="The proposed tickets, once ready.")
    can_accept: bool
    can_retry: bool
    can_discard: bool


class RequirementsPageOut(BaseModel):
    project_id: int
    kinds: dict[str, str] = Field(description="kind => label.")
    priorities: dict[str, str]
    states: dict[str, str]
    counts: dict[str, int]
    unproved: int
    total: int
    filter: dict[str, str]
    kinds_present: list[str]
    rows: list[RequirementRow]
    drafts: list[DraftOut]
    runner_on: bool
    stopped_with_open_drafts: bool
    has_directory: bool = Field(description="There is something to draft tickets from: the GitHub repository, or a "
                                            "checkout on the server (legacy).")
    role: Literal["admin", "owner", "member"]
    can_edit: bool
    can_propose: bool


class RequirementSaved(BaseModel):
    id: str = Field(examples=["FR-03"])
    notice: str


class EpicIn(WhyFields):
    name: str = Field(min_length=1, max_length=250, description="1 to 250 characters.")
    description: Optional[str] = Field(None, max_length=8000, description="Optional, up to 8000 characters.")
    id: Optional[str] = Field(
        None,
        description="A letter then letters, digits, _ or - (E01). Empty: the next free E01-style id.",
        examples=["E04"],
    )


class EpicSaved(BaseModel):
    id: str = Field(examples=["E01"])
    notice: str


class DraftQueueIn(WhyFields):
    ids: list[str] = Field(description="The requirement ids to draft tickets for.", examples=[["FR-01", "FR-02"]])
    note: Optional[str] = Field(None, description="Anything the drafting agent should know.")


class DraftQueued(BaseModel):
    id: int
    notice: str


class DraftAccepted(BaseModel):
    id: int
    created: list[str] = Field(description="The keys of the tickets added to the board as to do.")
    notice: str


class DraftNotice(BaseModel):
    id: int
    notice: str


# --- proposals --------------------------------------------------------------------------------------------

ProposalKind = Literal["ticket_create", "ticket_edit", "ticket_delete", "ticket_requeue", "requirement_add", "epic_add",
                       "requirement_edit", "requirement_delete", "import", "draft_queue", "design_set"]


class ProposalOut(BaseModel):
    id: int
    project_id: int
    project_name: str
    kind: ProposalKind
    kind_label: str
    target_key: str = Field(description="The ticket key or requirement id it changes (empty for new things).")
    payload: Any = Field(description="The proposed change (for an import: a summary).")
    files: list[dict[str, Any]]
    base_updated_at: str
    proposer: Optional[UserBrief]
    via: Literal["web", "agent"]
    from_ticket: str
    reason: str
    status: Literal["pending", "approved", "rejected", "withdrawn"]
    decided_by: Optional[UserBrief]
    decided_at: str
    decision_note: str
    result: Any
    created_at: str
    updated_at: str
    stale: bool = Field(description="The target changed since the proposal was made.")
    current: Any
    diff: list[Any]
    fields: list[Any]
    editable: bool


class ProposalSent(BaseModel):
    """202: the caller is a member, so the change waits for an owner."""
    proposal: ProposalOut
    notice: str = Field(examples=["Sent to the project owners for approval."])


class ProposalsOut(BaseModel):
    project_id: int
    role: Literal["admin", "owner", "member"]
    can_decide: bool
    pending: Optional[int]
    proposals: list[ProposalOut]


class MyProposalsOut(BaseModel):
    proposals: list[ProposalOut]


class ProposalGetOut(BaseModel):
    proposal: ProposalOut
    can_decide: bool


class ProposalDecided(BaseModel):
    proposal: ProposalOut
    notice: str


class ProposalApproveIn(BaseModel):
    payload: Optional[dict[str, Any]] = Field(None, description="The owner's edited version (same shape as the proposal's payload).")
    note: Optional[str] = None
    force: Optional[bool] = Field(None, description="Apply even though the target changed since (otherwise 409).")


class NoteIn(BaseModel):
    note: Optional[str] = None


class StaleOut(ErrorOut):
    stale: Literal[True]
    current: Any


class TicketHistoryOut(BaseModel):
    key: str
    events: list[dict[str, Any]]


# --- members ----------------------------------------------------------------------------------------------

class DirectoryOut(BaseModel):
    projects: list[dict[str, Any]] = Field(description="[{id, name}] of every project, without the hidden ones the caller is not in.")


class JoinIn(BaseModel):
    note: Optional[str] = Field(None, description="A word for the admin.")


class MembershipOut(BaseModel):
    id: int
    project_id: int
    project_name: str
    role: Literal["owner", "member"]
    status: Literal["pending", "approved", "rejected"]
    note: str
    decision_note: str
    requested_at: str
    decided_at: str


class JoinOut(BaseModel):
    membership: MembershipOut
    notice: str


GITHUB_ACCESS = Field("", description="Their access to the project's GitHub repository: write (can push), read, "
                                     "none, unknown (GitHub could not be asked), or empty when there is no repository.")


class MemberOut(BaseModel):
    user: UserSummary
    role: Literal["owner", "member"]
    since: str
    github_access: str = GITHUB_ACCESS
    app_may_write: bool = False


class MembersOut(BaseModel):
    project_id: int
    members: list[MemberOut]


class MembersNotice(BaseModel):
    members: list[MemberOut]
    notice: str


class RoleIn(BaseModel):
    role: Literal["owner", "member"]


class JoinRequest(MembershipOut):
    user: UserSummary
    github_repo: str = ""
    github_access: str = GITHUB_ACCESS
    app_may_write: bool = False


class JoinRequestsOut(BaseModel):
    requests: list[JoinRequest]


class InviteIn(BaseModel):
    login: str = Field(description="A GitHub username.", examples=["octocat"])


class InvitationOut(BaseModel):
    """An open invitation, as the project's owners see it."""
    id: int
    login: str
    avatar_url: str
    invited_by: str = Field(description="The username of the owner or admin who sent it.")
    created_at: str
    may_sign_in: bool = Field(description="false: the server has a sign-in allowlist and this person is not on it.")


class InvitationsOut(BaseModel):
    invitations: list[InvitationOut]


class InvitationSaved(BaseModel):
    invitation: InvitationOut
    notice: str


class MyInvitation(BaseModel):
    id: int
    project_name: str
    invited_by: str


class MyInvitationsOut(BaseModel):
    invitations: list[MyInvitation]


class InvitationAccepted(BaseModel):
    project_id: int
    notice: str


class IdNotice(BaseModel):
    id: int
    notice: str


# --- tokens and the device login ----------------------------------------------------------------------------

class TokenOut(BaseModel):
    id: int
    machine: str
    prefix: str = Field(description="The first characters of the token, to recognise it.")
    created_at: str
    last_used_at: str
    last_used_address: str = ""
    revoked_at: str


class TokensOut(BaseModel):
    tokens: list[TokenOut]


class NotifyEmailIn(BaseModel):
    email: str = Field("", description="The address for notifications. Empty uses the public GitHub email.")


class TokenIn(BaseModel):
    machine: str = Field(description="A name for where the token is used, e.g. laptop.", examples=["laptop"])


class TokenCreated(BaseModel):
    token: str = Field(description="The token. Shown in this response only.")
    api_token: TokenOut
    notice: str


class DeviceStartIn(BaseModel):
    machine: str


class DeviceStartOut(BaseModel):
    device_code: str = Field(description="Secret: the CLI polls /api/device/token with it.")
    user_code: str = Field(description="Short: the person types it on verification_url.")
    interval: int
    expires_in: int
    verification_url: str


class DeviceLookupOut(BaseModel):
    user_code: str
    machine: str
    expires_at: str
    approved: bool


class DeviceApproveIn(BaseModel):
    user_code: str


class DeviceApproveOut(BaseModel):
    machine: str
    notice: str


class DeviceTokenIn(BaseModel):
    device_code: str


class DeviceTokenOut(_Doc):
    status: Literal["pending", "ok", "expired"]
    token: Optional[str] = Field(None, description="Once, with status ok.")
    token_id: Optional[int] = None
    user: Optional[dict[str, Any]] = None


# --- jobs ---------------------------------------------------------------------------------------------------

JobKind = Literal["implement", "review", "draft", "merge"]


class UsageIn(BaseModel):
    """The run's running totals so far (not deltas)."""
    input_tokens: int = Field(0, ge=0)
    output_tokens: int = Field(0, ge=0)
    cache_read_tokens: int = Field(0, ge=0)
    cache_write_tokens: int = Field(0, ge=0)
    cost_usd: Optional[float] = Field(None, ge=0)
    model: Optional[str] = Field(None, max_length=100)
    source: Literal["measured", "self_reported"] = "measured"


class JobsNextIn(BaseModel):
    machine: str = Field(examples=["laptop"])
    agent: str = Field(examples=["claude"])
    kinds: Optional[list[JobKind]] = Field(None, description="Default: all four.")
    project_id: Optional[int] = Field(None, description="Only this project.")
    interactive: Optional[bool] = Field(False, description="A person drives the agent: a longer lease.")
    can: Optional[list[str]] = Field(None, examples=[["browser"]], description=(
        "What this agent can do for a hands-on review test: browser, desktop, mobile. A review whose ticket needs "
        "more is not offered. Default: none."))
    model: Optional[str] = Field(None, max_length=100, description=(
        "The model this agent will use for implement and draft jobs. Shown on the ticket while the job runs."))
    review_model: Optional[str] = Field(None, max_length=100, description=(
        "The model this agent will use for review jobs. Falls back to model. Shown on the ticket while reviewing."))
    usage_limit_until: Optional[str] = Field(None, max_length=40, description=(
        "When this agent's own usage limit resets (ISO local time). The board shows the machine as waiting until then."))


class JobOut(_Doc):
    run_id: str
    kind: JobKind
    project: dict[str, Any] = Field(description="{id, name, github_repo, base_branch}")
    lease_expires_at: str
    lease_seconds: int
    config: dict[str, Any] = Field(description="The project's ticket-runner.yml.")
    brief: str = Field(description="The agent's instructions (markdown).")
    ticket: Optional[dict[str, Any]] = Field(None, description="implement, review and merge jobs.")
    draft: Optional[dict[str, Any]] = Field(None, description="draft jobs: {id, requirement_ids, note}.")
    review_mode: Optional[Literal["comment", "approve"]] = None
    merge_method: Optional[str] = None
    pr_url: Optional[str] = None
    head_sha: Optional[str] = None
    pull_requests: Optional[list[dict[str, Any]]] = None


class BudgetReachedOut(ErrorOut):
    reason: Literal["budget"]
    budget: dict[str, Any] = Field(description="The budget status, as GET /api/projects/{id}/budget.")


class UsageBody(BaseModel):
    usage: Optional[UsageIn] = None


class LeaseOut(BaseModel):
    run_id: str
    lease_expires_at: str


class LogIn(BaseModel):
    lines: list[str]


class LogOut(BaseModel):
    run_id: str
    bytes: int


class UsageOut(BaseModel):
    run_id: str
    usage: dict[str, Any]


class ReleaseIn(BaseModel):
    reason: Optional[str] = None
    usage: Optional[UsageIn] = None
    usage_limit: Optional[bool] = Field(False, description=(
        "True when the agent hit its own usage limit. The ticket note is the short reason, and attempt counts stay."))


class RunNotice(BaseModel):
    run_id: str
    notice: str


class ReportIn(BaseModel):
    """One of five reports, chosen by kind. Every kind may carry usage."""
    kind: Literal["done", "need_help", "review", "draft", "merge"]
    pr_urls: Optional[list[str]] = Field(None, description="done: the pull request URLs.")
    pr: Optional[str] = Field(None, description="done: one pull request URL (instead of pr_urls).")
    test_cmd: Optional[str] = Field(None, description="done: the command that ran the tests.")
    test_output: Optional[str] = Field(None, description="done: its output.")
    note: Optional[str] = Field(None, description="need_help: the question or blocker. review: a note.")
    steps: Optional[str] = Field(None, description="need_help: the recommended fix, with numbered steps.")
    reply: Optional[str] = Field(None, description="need_help: suggested text when moving the ticket back to to-do.")
    needs_person: Optional[bool] = Field(None, description="need_help: only a person can do the next step; block now.")
    outcome: Optional[Literal["approved", "changes_requested", "commented_approve"]] = Field(None, description="review.")
    merged: Optional[bool] = Field(None, description="review and merge: the pull request was merged.")
    answer: Optional[Any] = Field(None, description="draft: the JSON object (or the agent's output text).")
    error: Optional[str] = Field(None, description="merge: why it did not merge.")
    usage: Optional[UsageIn] = None


class ReportOut(_Doc):
    run_id: str
    notice: str = ""
    key: Optional[str] = None
    status: Optional[str] = None


class RunOut(BaseModel):
    run_id: str
    kind: JobKind
    project_id: int
    ticket_key: str
    draft_id: Optional[int]
    machine: str
    agent: str
    started_at: str
    last_heartbeat: str
    lease_expires_at: str
    ended_at: str
    outcome: str
    usage: dict[str, Any]


class RunsOut(BaseModel):
    runs: list[RunOut]


class MyAgent(BaseModel):
    machine: str
    agent: str
    last_seen: str
    project_id: int = Field(description="The project this loop asked for, or 0 for every project of the user.")


class AgentsMeOut(BaseModel):
    connected: bool = Field(description="True when this person's `trun work` was seen in the last few minutes.")
    agents: list[MyAgent]


class AssigneeIn(BaseModel):
    user_id: Optional[int] = Field(description="An approved member of the ticket's project, or null to unassign.")


class AssigneeOut(BaseModel):
    key: str
    assignee: Optional[UserBrief]
    notice: str


# --- import and export ----------------------------------------------------------------------------------------

class ImportForm(BaseModel):
    work_items: bytes = Field(description="The work items (or requirements-only) JSON file, up to 4MB.")
    check: Optional[str] = Field(None, description="1: only check, change nothing (also accepted as ?check=1).")
    reason: Optional[str] = Field(None, description="A member's import becomes a proposal: why.")
    from_ticket: Optional[str] = None


class ImportOut(_Doc):
    checked: bool = Field(description="true for check=1: nothing was imported.")
    result: dict[str, Any] = Field(description="created, updated, unchanged, skipped, missing, epics, requirements {added, updated, unchanged, removed}.")
    notice: str
    work_items: Optional[int] = Field(None, description="check only.")
    epics: Optional[int] = Field(None, description="check only.")
    requirements_only: Optional[bool] = Field(None, description="check only.")
    requirements: Optional[dict[str, int]] = Field(None, description="check only: how many requirements would be added, updated, ...")


# --- budgets and the password login ------------------------------------------------------------------------------

class BudgetIn(BaseModel):
    max_tokens: Optional[int] = Field(description="Tokens per period, or null for no limit. Required.", ge=0)
    period: Optional[Literal["day", "week", "month"]] = Field(None, description="Left out: keeps the current one.")
    timezone: Optional[str] = Field(None, description="An IANA name (Europe/Berlin): when a period starts. Left out: keeps the current one.")


class PasswordLoginIn(BaseModel):
    username: str
    password: str


# --- design -----------------------------------------------------------------------------------------------------

class DesignSetIn(WhyFields):
    """One of the two."""
    theme: Optional[str] = Field(None, description="A starter theme id (GET /api/design-themes).")
    description: Optional[str] = Field(None, description="Your own theme, in words.")


# --- public boards and share links ------------------------------------------------------------------------------

class PublicTicketOut(BaseModel):
    key: str
    title: str
    priority: str


class PublicColumnOut(BaseModel):
    name: str
    count: int
    tickets: list[PublicTicketOut]


class PublicBoardOut(BaseModel):
    name: str
    columns: list[PublicColumnOut]


class PublicProjectOut(BaseModel):
    id: int
    name: str
    hue: int
    initials: str


class PublicProjectListOut(BaseModel):
    projects: list[PublicProjectOut]


class ShareScopeOut(BaseModel):
    in_: list[str] = Field(alias="in")
    out: list[str]


class ShareCriterionOut(BaseModel):
    id: str
    criterion: str
    verification: str
    threshold: str


class ShareTicketOut(BaseModel):
    key: str
    title: str
    details: str
    status: str
    priority: str
    epic: str
    dependencies: list[str]
    goal: str
    scope: ShareScopeOut
    acceptance_criteria: list[ShareCriterionOut]


class PublicBoardIn(BaseModel):
    enabled: bool


class SharingOut(BaseModel):
    public_board: bool
    public_url: str = Field(description="The board address when the board is public, else empty.")
    share_url: str = Field(description="The view-only link when one is on, else empty.")
