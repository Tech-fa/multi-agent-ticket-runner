# The ticket-runner GitHub App

What the App reads and writes, and which token a job uses, is in [docs/knowledge/github.md](knowledge/github.md). This page is how to create and install the App.

The server reads GitHub through its own GitHub App: repository files (`ticket-runner.yml` and the skills),
pull requests, reviews, checks and commit statuses. When the installation may write, the server also mints a
short-lived installation token for each job, limited to that job's repository. The App's private key never
leaves the server. The server itself still opens, reviews, comments on and merges nothing: people's agents
do that. No one's personal token is used by the server.

## 1. Create the App

GitHub → Settings → Developer settings → GitHub Apps → **New GitHub App**. For an organization, use
Organization settings → Developer settings instead.

- **Name:** anything, e.g. `acme-ticket-runner`. The URL name (slug) is `GITHUB_APP_SLUG`.
- **Homepage URL:** your `PUBLIC_URL`.
- **Webhook:** active.
  - **URL:** `<PUBLIC_URL>/api/github/webhook`
  - **Secret:** a long random string, e.g. `openssl rand -hex 32`. It goes in `GITHUB_WEBHOOK_SECRET`.
- **Repository permissions:**

  | Permission | Access |
  |---|---|
  | Metadata | Read |
  | Contents | Read and write |
  | Pull requests | Read and write |
  | Checks | Read |
  | Commit statuses | Read |

  Contents and Pull requests are **Read and write** so a job can clone, push, open a pull request, comment
  a review and merge, with a token that lasts under an hour and works on that one repository. Leave
  everything else at "No access", including Workflows: a push that changes a file in `.github/workflows/`
  is refused, and a ticket that must change CI is done by a person.
- **Subscribe to events:** Installation (always on), Installation repositories, Push, Pull request, Pull
  request review, Pull request review comment, Issue comment, Check suite, Check run, Status.
- **Where can this App be installed:** "Only on this account" is enough when every project repository is
  under one account. Choose "Any account" when people create projects for their own repositories (anyone signed
  in may create a project for a repository they can push to): each of them installs the App on that repository.

After you create it, note the **App ID** and generate a **private key** (a `.pem` file).

An installation that was created when Contents and Pull requests were read-only must accept the new
permissions on GitHub (the installation's settings, or the banner GitHub shows). Until it does, jobs fall
back to each person's own GitHub token.

## 2. Configure the server

In `.env`, or the service's environment:

```
GITHUB_APP_ID=123456
GITHUB_APP_SLUG=acme-ticket-runner
GITHUB_APP_PRIVATE_KEY_PATH=/etc/ticket-runner/github-app.pem   # or GITHUB_APP_PRIVATE_KEY=<PEM text>
GITHUB_WEBHOOK_SECRET=<the secret>
# GITHUB_API_URL=https://api.github.com                          # GitHub Enterprise only
```

Keep the key file outside the checkout, readable only by the service user (`chmod 600`). The server never
logs the key or the installation tokens it gets with it.

## 3. Install it on project repositories

Open `https://github.com/apps/<slug>/installations/new` and pick the repositories. The project settings page
shows this link when the App is missing on a project's repository. A project can only be linked to a
repository where the App is installed. The server then:

- stores the installation;
- reads `ticket-runner.yml`, the skills it names, the knowledge pages (`knowledge:`, default `docs/knowledge/`)
  and its design page (`design:`, default `docs/design.html`, see [design.md](design.md)) at the head of the
  base branch;
- shows both on the project's GitHub panel.

Webhooks keep that copy up to date:

- **installation and installation_repositories:** the App was added to or removed from a repository;
- **push** to the base branch: the config, skills and knowledge pages are read again on the worker's next tick;
- **pull_request, pull_request_review, pull_request_review_comment, issue_comment, check_suite, check_run and
  status:** the pull request cache, which drives the CI gate and the review rules of the jobs API
  (docs/agents-protocol.md).

The worker also polls every few minutes, in case a webhook is missed.

Pushes, pull requests, reviews and merges made with a job's App token show the App's bot account
(`<slug>[bot]`) on GitHub, not the person. Commits are by the name and email
of `trun git-identity` on the person's machine, or of their git settings.
The ticket's author on the board is the person whose run it is.

## Existing projects

Projects created before this step have a local `directory`. To fill their `github_repo` from that checkout's
`origin`, run:

```
ticket-runner backfill-repos
```

It reads only the local git config, makes no network call, and skips projects whose origin is not on GitHub.
Then open each project's settings and save it once with the App installed, or press **Refresh** on its GitHub
panel.

If the App was installed with read-only Contents and Pull requests, accept the new permissions on GitHub.

## Who can push

When the App may write to the repository, jobs use a short-lived App token and the person's own GitHub
access is not used. When the App may only read, agents clone and push with their person's own GitHub login,
so everyone who works on the project needs write access.

The server asks GitHub (`GET /repos/{owner}/{repo}/collaborators/{login}/permission`, covered by the
Metadata read permission every App has) and:

- lets anyone signed in create a project, or change its repository, only for a repository they can push to (the
  instance admin is not checked);
- shows each person's access on join requests and member lists, so the admin knows whom to add on GitHub
  when the App may only read;
- gives no job in a project whose repository the person cannot push to, unless the App may write (`trun`
  says whom to ask).

The server never adds anyone on GitHub: add people as collaborators (or to a team) on GitHub yourself.
