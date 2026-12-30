# Permissions

People sign in with GitHub (OAuth, identity only) or with the break-glass login when both `APP_USERNAME` and `APP_PASSWORD` are set. [`users.py`](../../backend/ticket_runner/services/users.py)

Each person may set **Email for notifications** on their profile. Empty means the public GitHub email. Other members never see the address. [`users.py` `request_notify_email`](../../backend/ticket_runner/services/users.py), [notifications.md](notifications.md)

`ALLOWED_GITHUB_LOGINS`, when set, limits who may sign in. Admins always may. Taking someone off the list signs them out and stops their trun tokens. [`users.py` `may_sign_in`](../../backend/ticket_runner/services/users.py), [`deps.py` `session_user`](../../backend/ticket_runner/api/deps.py)

A person who is not in a project gets the same 404 as for a project that does not exist. [`deps.py` `require_project_member`](../../backend/ticket_runner/api/deps.py)

## Admin

GitHub logins in `ADMIN_GITHUB_LOGINS` are instance admins, checked again at every sign-in. The break-glass login is a local admin with no GitHub account. [`users.py` `is_admin`](../../backend/ticket_runner/services/users.py)

The admin sees every project and is treated as an owner of each. [`members.py` `project_role`](../../backend/ticket_runner/services/members.py)

Admin-only, and only in the browser (a trun token gets 403):

- list, approve and reject join requests across the server;
- make a member an owner, or back;
- remove someone from a project;
- create a project with no repository, or with the legacy server-checkout fields;
- set a project's Cypress directory;
- delete a project (refused while it still has tickets);
- unlink a project's GitHub repository.

[`members.py` router](../../backend/ticket_runner/api/routers/members.py), [`projects.py` router](../../backend/ticket_runner/api/routers/projects.py), [`deps.py` `require_admin`](../../backend/ticket_runner/api/deps.py)

The admin can read anyone's token budget and cannot change it. [`budgets.py` router](../../backend/ticket_runner/api/routers/budgets.py)

The admin is not counted as a project member when deciding whether a project has a single member. [`jobs.py` `approved_member_count`](../../backend/ticket_runner/services/jobs.py)

The admin may create or change a project's repository without the push-access check that other people get. [`projects.py` router](../../backend/ticket_runner/api/routers/projects.py)

## Owner

A project's owners (and the admin) change the project. Owner-only:

- save project settings, the parallel limit and auto-approve, in the browser;
- approve or reject join requests, in the browser;
- approve or reject proposals, in the browser;
- approve a ticket in Needs human labelled Approve the work, or ask for changes on it, in the browser;
- accept a ready draft, in the browser;
- refresh `ticket-runner.yml` from GitHub (a trun token may do this);
- export the files to add to the repository (`trun export` or the browser);
- change design and style, skip or unskip the design, in the browser;
- change or delete a saved project document, in the browser (new documents cannot be added; agents read the repository);
- change sharing, in the browser;
- start or stop the legacy runner, in the browser;
- stop a running ticket (a trun token may do this);
- add the ticket that writes `AGENTS.md` and `docs/knowledge/`, in the browser;
- edit, delete, reorder tickets and requirements directly, unless the write is a proposal (see below).

[`projects.py` router](../../backend/ticket_runner/api/routers/projects.py), [`tickets.py` router](../../backend/ticket_runner/api/routers/tickets.py), [`proposals.py` router](../../backend/ticket_runner/api/routers/proposals.py), [`github.py` router](../../backend/ticket_runner/api/routers/github.py)

Anyone signed in may create a project for a GitHub repository they can push to. The creator becomes its first owner. Creating a project is browser-only. [`projects.py` router `project_create`](../../backend/ticket_runner/api/routers/projects.py)

An owner answers a Needs human ticket, including moving it to to-do when the board suggests the cause may be fixed. [`tickets.py` router `requeue`](../../backend/ticket_runner/api/routers/tickets.py)

**Needs you** on the board lists a ticket that waits for a GitHub approval for the requested reviewers and the code owners of the protected files, when they are members. The author of the pull request does not see it. When none of those people are members, the project's owners see the row. [`jobs.py` `github_approve_needs_you`](../../backend/ticket_runner/services/jobs.py)

## Member

An approved member of a project:

- sees the board, tickets, members, skills, knowledge pages, GitHub panel, usage of projects they can see;
- asks to join any project, and may leave;
- takes jobs with `trun` for projects they belong to;
- proposes ticket and requirement changes, imports, drafts and design changes; an owner approves them;
- answers a Needs human ticket when their agent ran it last;
- sees a **Needs you** row for a ticket that waits for their GitHub approval, when GitHub asked them or they own the protected files, and they are not the pull request's author;
- sets their own token budget for that project, in the browser;
- reads their own budget (needed by `trun work`).

[`members.py` router](../../backend/ticket_runner/api/routers/members.py), [`jobs.py`](../../backend/ticket_runner/services/jobs.py), [`tickets.py` router](../../backend/ticket_runner/api/routers/tickets.py), [`budgets.py` router](../../backend/ticket_runner/api/routers/budgets.py)

A member cannot change tickets directly. Those writes become proposals. [`deps.py` `writes_as_proposal`](../../backend/ticket_runner/api/deps.py)

Jobs: an approved member (or owner) of a GitHub project. When the App may only read, the person must be able to push to the repository, or they get no job there. When the App may write, the person's own GitHub access is not used. [`jobs.py` `_projects_without_push`](../../backend/ticket_runner/services/jobs.py), [`repo_access.py`](../../backend/ticket_runner/services/repo_access.py)

The members and join requests lists, in the project settings and on the Admin page, show each person's own access to the repository. Someone who can only read it, or has no access, gets a warning when the App may only read. When the App may write, they get the neutral **Works through the GitHub App** instead. [`GitHubAccess.tsx`](../../frontend/src/components/GitHubAccess.tsx)

## trun token

A token is `tr_` plus 40 URL-safe characters. The request sends `Authorization: Bearer tr_…` and acts as the token's user. A token unused for 30 days stops working. [`tokens.py`](../../backend/ticket_runner/services/tokens.py), [`deps.py` `session_user`](../../backend/ticket_runner/api/deps.py)

The token can do what its user can do, except browser-only actions. Those answer 403 `Do this in the browser.` so a stolen or agent-held token cannot do them. [`deps.py` `require_web_session`](../../backend/ticket_runner/api/deps.py)

Browser-only (a trun token gets 403 `Do this in the browser.`): creating a project; saving project settings, the parallel limit and auto-approve; join decisions; listing or minting API tokens; approving the device login; approving or rejecting proposals; human-approving a ticket or asking for changes on it; accepting a draft; setting a budget; adding the ticket that writes `AGENTS.md` and `docs/knowledge/`; changing design and style, skipping or unskipping the design; changing or deleting a saved project document (adding one is refused); changing sharing; starting or stopping the legacy runner; and every admin action. An owner token may read the export files so `trun export` can open the pull request. [`deps.py` `require_web_session`](../../backend/ticket_runner/api/deps.py), [`tokens.py` router](../../backend/ticket_runner/api/routers/tokens.py), [`projects.py` router](../../backend/ticket_runner/api/routers/projects.py)

A trun token may still refresh `ticket-runner.yml` and stop a running ticket, when the user is an owner. [`github.py` router `github/refresh`](../../backend/ticket_runner/api/routers/github.py), [`tickets.py` router `stop`](../../backend/ticket_runner/api/routers/tickets.py)

In a project with more than one approved member, a ticket or requirement written with a token is a proposal until an owner approves it in the browser, unless the project setting "Owners' agents may change tickets directly" is on. A member's write is always a proposal. [`deps.py` `writes_as_proposal`](../../backend/ticket_runner/api/deps.py)

A run belongs to the user who took it. Anyone else gets 404. [`jobs.py` router](../../backend/ticket_runner/api/routers/jobs.py)

The user's GitHub token never goes to the server. [`docs/agents-protocol.md`](../agents-protocol.md), [`jobs.py` `github_token`](../../backend/ticket_runner/services/jobs.py)
