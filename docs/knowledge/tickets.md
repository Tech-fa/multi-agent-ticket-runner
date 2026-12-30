# Tickets

A ticket belongs to one project. Its stored status is one of: `todo`, `in_progress`, `human_approval`, `in_review`, `need_help`, `done`. The board also shows extra columns that are not stored statuses: Ready for review and In review, split from `in_review`. Tickets in `human_approval`, `need_help`, and `in_review` with a GitHub wait (`owner_wait_note`) share one column, Needs human. "Blocked" means a ticket that waits for another ticket. [`tickets.py` `ticket_columns`, `board_column_key`](../../backend/ticket_runner/services/tickets.py), [`human_need.py`](../../backend/ticket_runner/services/human_need.py)

GitHub projects are worked by members' agents through `trun`. Projects with no GitHub repository still use the legacy server-run agent. [`jobs.py`](../../backend/ticket_runner/services/jobs.py), [`worker.py`](../../backend/ticket_runner/worker.py)

A GitHub project hands out jobs when it has a repository, the App is installed, and `ticket-runner.yml` is valid (or missing, which means the defaults). There is no start/stop switch for GitHub jobs. [`jobs.py` `project_takes_jobs`](../../backend/ticket_runner/services/jobs.py)

When a project is created with a repository, or a repository is linked to a project that had none, the server reads the head of the base branch. If `AGENTS.md` or `docs/knowledge/` is missing, it adds a ticket at the front of the queue that asks an agent to write them. The create form's box *Have an agent write down how this project works* is ticked by default; unticked, no ticket. The ticket follows the project's normal rules and starts nothing by itself. The server remembers that the ticket was added, even if it is later deleted, so it never adds a second one. A repository that already has both gets none. When GitHub cannot be read at that moment, the project is still created and the check runs again when the App can read the repository. An owner of a project that still lacks the files can add the same ticket from the Knowledge tab, or from the GitHub panel. [`knowledge.py`](../../backend/ticket_runner/services/knowledge.py), [`Knowledge.tsx`](../../frontend/src/pages/Knowledge.tsx)

## Statuses

### To do (`todo`)

The ticket is waiting. An implement job (or the legacy runner) claims it and it becomes `in_progress`. [`tickets.py` `claim_next_ticket`](../../backend/ticket_runner/services/tickets.py)

Claim order for a jobs-API agent: tickets assigned to that user first; tickets assigned to someone else are skipped; then tickets sent back by review (the original author first); then a position set on the board; then oldest; then file order. A ticket waits until every dependency is `done`. While a project's design ticket is open, it is the only ticket of that project claimed. [`tickets.py` `claim_next_ticket`](../../backend/ticket_runner/services/tickets.py)

The jobs API does not apply the project's parallel limit: each agent that asks takes a ticket. The legacy server runner does apply that limit. [`tickets.py` `claim_next_ticket`](../../backend/ticket_runner/services/tickets.py)

### In progress (`in_progress`)

An agent holds the ticket. The ticket cannot be edited or deleted while it is in progress. [`tickets.py` `require_editable`, `delete_ticket`](../../backend/ticket_runner/services/tickets.py)

- **Report done:** the server checks the pull request through the GitHub App. When knowledge is on, the pull request must change a file under that path, or its text must have a `## Knowledge` section with one sentence saying why nothing needed to change. An empty section does not count. On success the ticket becomes `in_review` with CI pending, or `human_approval` when the ticket or its epic asks for a person first. [`jobs.py` `report_done`, `knowledge_update_problems`](../../backend/ticket_runner/services/jobs.py)
- **Report need-help:** the try is counted. If fewer than `AGENT_HELP_ATTEMPTS` agents in a row got stuck (default 3), the ticket goes back to `todo` with the note, so another agent tries. On the last allowed try it becomes `need_help`. A report marked `needs_person` becomes `need_help` on that attempt. The report may also send `steps` (the recommended fix) and `reply` (suggested text when a person moves it back to to-do). A report with only a note is still accepted. [`jobs.py` `report_need_help`](../../backend/ticket_runner/services/jobs.py), [`runner.py` `agent_help_attempts`](../../backend/ticket_runner/services/runner.py)
- **Lease expired:** the ticket goes back to `todo` with a "continue the existing branch" note. After `AGENT_QUIET_RETRIES` such returns (default 3), the next expiry sets it to `need_help` (Needs human). [`jobs.py` `expire_leases`](../../backend/ticket_runner/services/jobs.py)
- **Released:** the ticket goes back to `todo`. A release because the agent's own usage limit was reached writes one short note and does not count as a failed attempt or a quiet return. [`jobs.py` `release`](../../backend/ticket_runner/services/jobs.py)
- **Stopped from the board (legacy):** an owner stops a running ticket; it goes back to `todo`. [`tickets.py` `stop_running_ticket`](../../backend/ticket_runner/services/tickets.py)

### Human approval (`human_approval`)

The work is done and waits for a person. The board shows it in Needs human with the label **Approve the work**. An owner or the admin, in the browser, presses **Approve** or **Ask for changes**. Approve: the ticket becomes `in_review` with CI pending, then agent review. Ask for changes needs a text; the ticket goes back to `todo` with that text for the next agent, and the branch and pull request stay. When the work is done again, the ticket returns to `human_approval`. A trun token cannot approve or ask for changes. [`tickets.py` `approve_human_ticket`, `ask_human_changes`](../../backend/ticket_runner/services/tickets.py), [`tickets.py` router `human-approve`, `human-changes`](../../backend/ticket_runner/api/routers/tickets.py)

The ticket or its epic can ask for this gate. [`tickets.py` `ticket_wants_human_approval`](../../backend/ticket_runner/services/tickets.py)

### In review (`in_review`)

The pull request is open. The board splits `in_review` into Ready for review and In review, unless GitHub still needs a required review: then the ticket sits in Needs human. Awaiting CI is a chip on the card, not a fourth column: a ticket whose CI is still pending, with nobody reviewing, sits in Ready for review. [`tickets.py` `board_column_key`](../../backend/ticket_runner/services/tickets.py), [`frontend/src/pages/Board.tsx` `columnForCard`](../../frontend/src/pages/Board.tsx), [`frontend/src/pages/TicketView.tsx`](../../frontend/src/pages/TicketView.tsx)

| Board column | When |
| --- | --- |
| Ready for review | nobody is reviewing, and GitHub is not waiting on a person |
| In review | someone is reviewing (`reviewer_user_id` set) |
| Needs human | GitHub still needs a required review (`owner_wait_note` set); the card label is **Approve on GitHub** |

CI on the card: `pending`, `passed`, `failed`, or `none`. [`jobs.py`](../../backend/ticket_runner/services/jobs.py), [`frontend/src/pages/TicketView.tsx`](../../frontend/src/pages/TicketView.tsx)

What moves it:

- **CI passed:** `ci_state` becomes `passed`. The ticket can be reviewed. [`jobs.py` `evaluate_ticket`](../../backend/ticket_runner/services/jobs.py)
- **CI failed, nobody reviewing:** back to `todo`, ahead of the queue, with the failed check names. [`jobs.py` `evaluate_ticket`](../../backend/ticket_runner/services/jobs.py)
- **CI failed while a reviewer holds it:** stays in review with `ci_state` `failed`. If that review then ends without a result, the ticket goes back to `todo`. [`jobs.py` `evaluate_ticket`, `_free_review`](../../backend/ticket_runner/services/jobs.py)
- **No CI checks** after `CI_NONE_MINUTES` (default 30): `need_help`. [`jobs.py` `evaluate_ticket`, `ci_none_minutes`](../../backend/ticket_runner/services/jobs.py)
- **Pull request closed without merging:** `need_help`. [`jobs.py` `evaluate_ticket`](../../backend/ticket_runner/services/jobs.py)
- **Every pull request merged:** `done`. A `need_help` ticket whose pull requests are all merged also becomes `done`, whether the merge webhook arrives later or the merge was already stored. [`jobs.py` `evaluate_ticket`](../../backend/ticket_runner/services/jobs.py)
- **Conflicts with the base branch,** and nobody reviewing: back to `todo` with a rebase note. [`jobs.py` `evaluate_ticket`](../../backend/ticket_runner/services/jobs.py)
- **A person's comment or changes-requested review** after the review started, from someone who may write to the repository or is an approved member, and who is not the pull request author, the current reviewer, or the App bot: back to `todo` with the comments stored. [`jobs.py` `_feedback_after_epoch`, `evaluate_ticket`](../../backend/ticket_runner/services/jobs.py)
- **Review approved:** stays `in_review`, stores the approved head commit. A merge job merges it when CI is green and GitHub allows the merge. [`jobs.py` `report_review`](../../backend/ticket_runner/services/jobs.py)
- **Review requested changes:** back to `todo`, ahead of the queue, original author's agent first. [`jobs.py` `report_review`](../../backend/ticket_runner/services/jobs.py)
- **A new commit after approval:** the approval is cleared; CI is pending again; the ticket is ready for review again. [`jobs.py` `evaluate_ticket`](../../backend/ticket_runner/services/jobs.py)
- **Review need-help:** same try count as implementation. Before the last try the reviewer is cleared and the ticket stays `in_review`. On the last try it becomes `need_help`. [`jobs.py` `report_need_help`](../../backend/ticket_runner/services/jobs.py)
- **Review lease expired or reviewer silent** for `AGENT_QUIET_SECONDS` (default 300): the reviewer is cleared. [`jobs.py` `expire_leases`, `review_stale_tick`](../../backend/ticket_runner/services/jobs.py)
- **Merge succeeded:** `done`. [`jobs.py` `report_merge`](../../backend/ticket_runner/services/jobs.py)
- **Merge failed:** the merge is freed for the next member. After 3 failures in a row, `need_help`. A merge that failed because GitHub had not finished computing mergeability does not count, up to 10 such tries. A merge that failed because of a conflict is re-read from GitHub whatever the stored `mergeable` value was; if GitHub confirms the conflict, the ticket goes back to `todo` with the rebase note and the failure does not count. [`jobs.py` `report_merge`](../../backend/ticket_runner/services/jobs.py)
- **GitHub still needs a required review** after agent approval: stays `in_review`, shown in Needs human as **Approve on GitHub**, with a link to the pull request. The person opens GitHub and approves it, or requests changes there. Approved: it is merged with no action on the board. Changes requested: back to `todo`, as today. No merge job is handed out while GitHub waits. The ticket does not become `need_help` for this reason. **Needs you** on the signed-in board also lists it, for the people who can approve on GitHub, with a link to each pull request that still waits. See [notifications.md](notifications.md). [`jobs.py` `sync_owner_wait`, `mergeable_now`, `github_approve_needs_you`](../../backend/ticket_runner/services/jobs.py)

Which CI checks count: `pull_request.required_checks` in `ticket-runner.yml` when that list is non-empty; otherwise every check and commit status on the pull request. Empty checks mean "none". [`jobs.py` `ci_verdict`](../../backend/ticket_runner/services/jobs.py)

### Needs human

The board has one **Needs human** column. The column count is every ticket waiting for a person. Each card and ticket page shows a label, what the person does, what happens next, and how far the ticket is. The column can be filtered by label. Tickets the signed-in person can act on come first; others say who can act. Public and shared boards show the same column and the same labels, without the action buttons. [`human_need.py`](../../backend/ticket_runner/services/human_need.py), [`BoardColumn.tsx`](../../frontend/src/pages/BoardColumn.tsx), [`HumanNeed.tsx`](../../frontend/src/components/HumanNeed.tsx)

| Label | Stored state | What the person does | What happens next | How far it is |
| --- | --- | --- | --- | --- |
| Approve the work | `human_approval` | Presses **Approve** or **Ask for changes** | Approve: CI and agent review follow. Ask for changes: back to to-do with the person's text | Work finished, not reviewed yet |
| Approve on GitHub | `in_review` with `owner_wait_note` | Opens the pull request on GitHub and approves it, or requests changes there | Approved: it is merged without further action on the board. Changes requested: back to to-do | Reviewed, ready to merge |
| Fix a problem | `need_help` | Follows the steps, then presses **Move to to-do** | An agent continues | The stage where the problem happened (`blocked_from`) |

**Move to to-do** appears only for **Fix a problem**. The other two labels never tell the person to move the ticket.

### Needs human (`need_help`)

A person must answer. The card label is **Fix a problem**. The board records whether it came from implementation or from review (`blocked_from`). The latest steps are shown first; the attempt history is folded below. Each command in the steps has a copy button. The suggested reply is filled in when a person moves the ticket back to to-do, and can be edited. Steps and the note go through the same secret scrubbing. [`tickets.py` `blocked_from_status`](../../backend/ticket_runner/services/tickets.py), [`NeedHelp.tsx`](../../frontend/src/components/NeedHelp.tsx)

When the server itself sets `need_help` (too many lease expiries, no CI checks, a pull request closed without merging, three failed merges), it stores steps for that reason. [`need_help.py` `server_help`](../../backend/ticket_runner/services/need_help.py)

When a ticket becomes `need_help`, the person whose agent ran it last (`blocked_for`) and every project owner get one email each. Someone who is both gets one. The email has the key, title, what is blocking, the steps, and a link. A ticket that stays `need_help` sends no further emails; one that is moved back and becomes `need_help` again sends a new one. If no agent ran it, or that person has no address or has left the project, the owners are still emailed. A failed email does not stop the ticket from becoming `need_help`. [`email.py` `notify_ticket_need_help`](../../backend/ticket_runner/services/email.py)

When every pull request of a `need_help` ticket is merged, the ticket becomes `done`. That happens when the merge webhook arrives, and on the worker's jobs tick if the merge was already stored, so a ticket that needed a person after its pull request merged is repaired without a person moving it. A `need_help` ticket with an open pull request, or with only some of its pull requests merged, stays `need_help`. [`jobs.py` `evaluate_ticket`, `merged_need_help_tick`](../../backend/ticket_runner/services/jobs.py)

When a ticket becomes `need_help`, the server stores each of its pull requests' head commit, whether it conflicts with the base branch, and the CI result. If GitHub had not yet said whether it conflicts, or CI was still pending, the first known value is stored later and is not itself a suggestion. While the ticket waits, a webhook or the worker's regular check compares that with the current pull request data. A new commit, a conflict that is gone, or CI that failed or was missing and now passes, is a sign the cause may be fixed. The card and the ticket page then show *This may be ready to continue*, what changed and when, and a **Move to to-do** button. The details box is filled with a short text of what changed, and can be edited. Commit messages and other GitHub text are shown as plain text and are not copied into those details. The server never moves the ticket by itself. A comment or a changed description is not a sign. Tickets that already needed a human when this started take their first known pull request state as the starting point, so they show no false suggestion. A ticket with no pull request is unchanged. The suggestion goes away when the ticket leaves `need_help`, and a later wait starts from a new snapshot. [`need_help.py` `begin_help_watch`, `check_help_ready`](../../backend/ticket_runner/services/need_help.py)

Who can send it back to `todo`: a project owner (or the admin), or the member whose agent ran it last. Optional details are stored on the ticket notes. Help-attempt count is reset. [`tickets.py` router `requeue`](../../backend/ticket_runner/api/routers/tickets.py), [`tickets.py` `requeue_ticket`, `blocked_for`](../../backend/ticket_runner/services/tickets.py)

In a shared project, an owner's answer sent with a trun token becomes a proposal. A member's answer is applied at once. [`tickets.py` router `requeue`](../../backend/ticket_runner/api/routers/tickets.py)

### Done (`done`)

The pull request is merged (or a legacy run stored done). Dependencies of this ticket may now be claimed.

## Tries

| What happened | Count | After the limit |
| --- | --- | --- |
| Agent reports need-help | `help_attempts`, limit `AGENT_HELP_ATTEMPTS` (default 3); `needs_person` skips the remaining tries | `need_help` |
| Implement lease expired, or a silent legacy agent | `quiet_returns`, limit `AGENT_QUIET_RETRIES` (default 3) | `need_help` |
| Merge job failed | `merge_failures`, limit 3 | `need_help` |
| No CI checks | wait `CI_NONE_MINUTES` (default 30) | `need_help` |

A successful report done resets `quiet_returns` and `help_attempts`. [`jobs.py` `report_done`](../../backend/ticket_runner/services/jobs.py)

Each need-help note must be 4000 characters or fewer. Later notes are kept with the earlier ones so the next agent reads them. [`jobs.py` `report_need_help`](../../backend/ticket_runner/services/jobs.py)

## Code quality rules

Every agent that implements or reviews a ticket gets the same code quality rules, in every project: look for existing code before writing new code, do not share too early, and keep code easy to maintain, test and grow. The project's own skills and `AGENTS.md` win where they differ. The reviewer searches again for code the pull request repeats, and fixes what it finds in the new code. There is no setting to turn the rules off. [`code-quality.md`](../../backend/ticket_runner/briefs/code-quality.md), [`briefs.py` `implement_brief`, `review_brief`](../../backend/ticket_runner/services/briefs.py)

## How a review is chosen, and by whom

A review job is offered only when the ticket is `in_review`, CI has passed, nobody is reviewing, it is not yet approved, and the agent's `can` list covers the ticket's `test_needs` (`browser`, `desktop`, `mobile`). Oldest green CI first. [`jobs.py` `eligible_reviews`](../../backend/ticket_runner/services/jobs.py)

Who may take it:

- Normally, a member whose GitHub account is not the ticket's author. [`jobs.py` `eligible_reviews`](../../backend/ticket_runner/services/jobs.py)
- A project with one approved member lets that member's agent review its own tickets. [`jobs.py` `single_member`](../../backend/ticket_runner/services/jobs.py)
- When no other member's agent is connected (seen in the last 7 minutes, not over budget, and not waiting for its usage limit), the author's own agent may review. [`jobs.py` `_next_job`](../../backend/ticket_runner/services/jobs.py), [`presence.py` `other_reviewer_connected`](../../backend/ticket_runner/services/presence.py)

The reviewer is whichever approved member's `trun` asks next, under the handout rules:

1. A merge job first, if one is ready. Any approved member may take it. No agent runs. [`jobs.py` `next_job`, `_claim_merge`](../../backend/ticket_runner/services/jobs.py)
2. Reviews first when at least `review_threshold` reviews wait (project setting, default 3), or when this user is the only connected reviewer. [`jobs.py` `_next_job`](../../backend/ticket_runner/services/jobs.py)
3. Otherwise implement and review alternate: after this user's last implementation, a review if one waits; after a review (or the first time), an implementation if one waits. [`jobs.py` `_next_job`, `last_finished_kind`](../../backend/ticket_runner/services/jobs.py)
4. A queued requirement draft only when there is neither. [`jobs.py` `_next_job`](../../backend/ticket_runner/services/jobs.py)

GitHub does not let an account approve its own pull request. The agent posts a comment review instead of an approval when the reviewer is the author, the project has one member, or the App may write (jobs then use the App token, so the pull request and the review are both the App). [`jobs.py` `_claim_review`, `report_review`](../../backend/ticket_runner/services/jobs.py), [`repo_access.py`](../../backend/ticket_runner/services/repo_access.py)

The server checks the review on GitHub before it accepts the report: an approving review on the latest commit, or a comment since the job started when a comment review is allowed, or a changes-requested review. [`jobs.py` `report_review`](../../backend/ticket_runner/services/jobs.py)
