# Email notifications

The server sends email through Resend (`https://api.resend.com/emails`). Every message goes to the project's approved owners who have an email address on their user row. Addresses are unique, case-insensitive. An owner with no email, or an address without `@`, is skipped. If no owner has a usable address, nothing is sent. [`backend/ticket_runner/services/email.py`](../../backend/ticket_runner/services/email.py)

## What must be set

- `RESEND_API_KEY` must be a non-empty value. Without it, every send is a no-op (local development). [`email.py` `resend_enabled`](../../backend/ticket_runner/services/email.py)
- `EMAIL_FROM` is the From address. Default: `Ticket Runner <onboarding@resend.dev>` (Resend's test sender). [`email.py` `email_from`](../../backend/ticket_runner/services/email.py)
- `PUBLIC_URL` is used in the links in the body. Without it, the body names the ticket key or the project instead of a URL. [`email.py`](../../backend/ticket_runner/services/email.py), [`users.py` `public_url`](../../backend/ticket_runner/services/users.py)

A send that fails (HTTP 400 or higher, or a network error) is ignored. Notifications never break the board. [`email.py` `send_mail`](../../backend/ticket_runner/services/email.py)

The GitHub profile email is stored on the user when GitHub returns one. [`users.py`](../../backend/ticket_runner/services/users.py)

## Emails that are sent

### New proposal

- **When:** a proposal is stored (a member's change, or an owner's change made with a trun token in a shared project). [`proposals.py`](../../backend/ticket_runner/services/proposals.py)
- **To:** the project's approved owners.
- **Subject:** `[{project name}] New proposal #{id}`
- **Body:** who sent it, the kind of change, and a link to the project's proposals page.

### Ticket waits for human approval

- **When:** an implement job reports done, and the ticket or its epic asks for a person to approve before review. The ticket status becomes `human_approval`. [`jobs.py` `report_done`](../../backend/ticket_runner/services/jobs.py), [`tickets.py` `report_ticket`](../../backend/ticket_runner/services/tickets.py)
- **To:** the project's approved owners.
- **Subject:** `[{project name}] {ticket key} needs human approval`
- **Body:** the ticket title and a link to the board card.

### Ticket waits for a GitHub approval (CODEOWNERS)

- **When:** an approved ticket's pull request still needs a required review on GitHub (CODEOWNERS or branch protection). The ticket stays `in_review`. Owners are emailed once per wait (`owner_wait_notified`). [`jobs.py` `sync_owner_wait`](../../backend/ticket_runner/services/jobs.py)
- **To:** the project's approved owners.
- **Subject:** `[{project name}] {ticket key} needs a GitHub approval`
- **Body:** the wait note (who GitHub asked, which protected files matched) and a link to the board card.

### Ticket is done

- **When:** the ticket becomes `done` on a jobs-API path (a review job reports the pull request merged, a merge job reports it merged, or a webhook or poll sees every pull request of the ticket merged) or when a legacy implement report stores done. [`jobs.py`](../../backend/ticket_runner/services/jobs.py), [`tickets.py` `report_ticket`](../../backend/ticket_runner/services/tickets.py)
- The legacy server review loop can also mark a ticket `done` when it sees the pull request merged. That path does not send this email. [`review.py` `apply_review`](../../backend/ticket_runner/services/review.py)
- **To:** the project's approved owners.
- **Subject:** `[{project name}] {ticket key} done`
- **Body:** the ticket title and a link to the board card.

## What sends nothing

These events change the board and send no email. There is no notify call on those paths. [`email.py`](../../backend/ticket_runner/services/email.py) is only imported from the places listed above.

- A ticket that gets blocked (`need_help`): an agent reported need-help after the last allowed try, a lease expired too many times, CI never appeared, a pull request was closed without merging, or merging failed three times. [`jobs.py` `report_need_help`, `expire_leases`, `evaluate_ticket`, `report_merge`](../../backend/ticket_runner/services/jobs.py)
- A ticket sent back to to-do because CI failed, review requested changes, a person commented, or the pull request has conflicts. [`jobs.py` `evaluate_ticket`, `report_review`](../../backend/ticket_runner/services/jobs.py)
- A ticket claimed, a review started, a merge started, a job released, a lease expired without blocking.
- Join requests, join decisions, role changes.
- Token budget reached.
- Proposal approved, rejected or withdrawn.
- Human approval granted (the ticket moves on to review).
- A GitHub project's config error, or the App missing on the repository.
- A legacy (non-GitHub) review that marks the ticket done. [`review.py` `apply_review`](../../backend/ticket_runner/services/review.py)

A person looking at the board sees those events. Owners are not emailed about them.
