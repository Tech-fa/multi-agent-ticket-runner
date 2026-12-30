# Email notifications

The server sends email through Resend (`https://api.resend.com/emails`). Every message goes to people who have a usable address: the confirmed **Email for notifications** on their profile, else the public GitHub email stored at sign-in. Addresses are unique, case-insensitive. A person with no usable address is skipped. [`backend/ticket_runner/services/email.py`](../../backend/ticket_runner/services/email.py)

A sign-in never changes the notification email. A new address is used only after the person opens a link sent to it, valid for 24 hours. Other members never see the address. An admin or a project owner with no address sees one line about it, with a link to the profile, when email is set up on the server. [`users.py`](../../backend/ticket_runner/services/users.py), [`Profile.tsx`](../../frontend/src/pages/Profile.tsx), [`Shell.tsx`](../../frontend/src/components/Shell.tsx)

## What must be set

- `RESEND_API_KEY` must be a non-empty value. Without it, every send is a no-op (local development). [`email.py` `resend_enabled`](../../backend/ticket_runner/services/email.py)
- `EMAIL_FROM` is the From address. Default: `Ticket Runner <onboarding@resend.dev>` (Resend's test sender). [`email.py` `email_from`](../../backend/ticket_runner/services/email.py)
- `PUBLIC_URL` is used in the links in the body. Without it, the body names the ticket key or the project instead of a URL. [`email.py`](../../backend/ticket_runner/services/email.py), [`users.py` `public_url`](../../backend/ticket_runner/services/users.py)

Mail is plain text. A subject has line breaks removed and is cut at 100 characters. A note in the body is cut at 500. Names, notes and summaries are written by other people.

The newer messages (new sign-in, join request, invitation, a ticket that needs human, a waiting ticket that may be ready to continue, and more than 5 tickets that need human) are handed to the background after the database transaction has ended, so a send that waits up to 15 seconds does not slow down or break the sign-in, the request or the worker tick. A send that fails (HTTP 400 or higher, or a network error) is written to the server's log without the text or the API key. Notifications never break the board. [`email.py` `send_mail`, `enqueue_mail`](../../backend/ticket_runner/services/email.py)

The GitHub profile email is stored on the user when GitHub returns one, and each sign-in overwrites it. [`users.py`](../../backend/ticket_runner/services/users.py)

## Emails that are sent

### New sign-in

- **When:** `upsert_github_user` inserts a user (the web sign-in and the `trun` sign-in). An update of an existing user sends nothing. A sign-in the allow list refuses never creates a user, so nothing is sent. The break-glass admin (`local_admin_user`) sends nothing. [`users.py` `upsert_github_user`](../../backend/ticket_runner/services/users.py)
- **To:** every admin, except the new person. When that person is the only admin, nothing is sent.
- **Subject:** `[Ticket runner] New sign-in: {login}`
- **Body:** login, name, time, a link to the GitHub profile, and that they have no project yet unless they join one.

### Join request

- **When:** after `request_join` has saved the request. Someone who cancels and asks again within 24 hours causes no second email. [`members.py` `request_join`](../../backend/ticket_runner/services/members.py)
- **To:** that project's approved owners. When none of them has a usable address, the admins instead, and the body says so.
- **Subject:** `[{project name}] {login} asks to join`
- **Body:** who, their note, and a link to the project's members settings, where the owner accepts or refuses.

### Invitation to a project

- **When:** an owner or the admin invites a person who already has an account here and may sign in. Inviting the same person to the same project again within 24 hours of the last such email sends no second one. [`email.py` `notify_invitation`](../../backend/ticket_runner/services/email.py)
- **To:** the invited person. Someone who has never signed in has no address here and gets nothing.
- **Subject:** `[{project name}] {login} invites you`
- **Body:** who invites them, that they become a member only if they accept, and a link to "Your projects".

### A ticket needs human

- **When:** a ticket becomes `need_help`, from an agent's report or from the server (lease, no CI, closed pull request, failed merges). A ticket that stays `need_help` sends no further emails. One that is moved back to to-do and becomes `need_help` again sends a new one. [`email.py` `notify_ticket_need_help`](../../backend/ticket_runner/services/email.py)
- **To:** the person whose agent ran it last, if they are still in the project and have an address, and every approved owner. Someone who is both gets one email. If no agent ran it, or that person has no address or has left, the owners are still emailed.
- **Subject:** `[{project name}] {ticket key} needs human`
- **Body:** the ticket key and title, the label **Fix a problem**, what the person does (follow the steps, then press **Move to to-do**), what happens next (an agent continues), what is blocking, the steps (or the note when there are no steps), and a link to the ticket. Steps and the note use the same secret scrubbing.

### A waiting ticket may be ready to continue

- **When:** a `need_help` ticket's pull request gets a new commit, a conflict with the base branch goes away, or CI that failed or was missing now passes. At most one such email per person each time the ticket needs a human, however many changes follow. The card still shows the latest change. [`email.py` `notify_ticket_help_ready`](../../backend/ticket_runner/services/email.py), [`need_help.py` `check_help_ready`](../../backend/ticket_runner/services/need_help.py)
- **To:** the same people as *A ticket needs human*: the responsible member (`blocked_for`) and every approved owner. Someone who is both gets one email.
- **Subject:** `[{project name}] {ticket key} may be ready to continue`
- **Body:** the ticket key and title, what changed and when, that the board only suggests, and a link to the ticket. GitHub commit messages are not copied into the body.

### More than 5 tickets need human

- **When:** the worker counts tickets in `need_help` per project on its tick. One email when the count goes above 5 (`BLOCKED_ALERT_ABOVE`). No other until the count has been 5 or lower again, and never more than one per project in 24 hours. What was sent is kept in `blocked_alerts`, so a restart does not send it again. Two projects are counted apart. [`email.py` `tick_blocked_alerts`](../../backend/ticket_runner/services/email.py), [`worker.py`](../../backend/ticket_runner/worker.py)
- **To:** that project's approved owners.
- **Subject:** `[{project name}] {n} tickets need human`
- **Body:** the tickets, longest waiting first (up to 20, then "and {n} more"): key, summary, the first line of `help_note`, and since when. A link to the board.

### New proposal

- **When:** a proposal is stored (a member's change, or an owner's change made with a trun token in a shared project). [`proposals.py`](../../backend/ticket_runner/services/proposals.py)
- **To:** the project's approved owners.
- **Subject:** `[{project name}] New proposal #{id}`
- **Body:** who sent it, the kind of change, and a link to the project's proposals page.

### Ticket waits for human approval

- **When:** an implement job reports done, and the ticket or its epic asks for a person to approve before review. The ticket status becomes `human_approval`. [`jobs.py` `report_done`](../../backend/ticket_runner/services/jobs.py), [`tickets.py` `report_ticket`](../../backend/ticket_runner/services/tickets.py)
- **To:** the project's approved owners.
- **Subject:** `[{project name}] {ticket key} needs human approval`
- **Body:** the ticket title, the label **Approve the work**, what the person does (press **Approve** or **Ask for changes**), what happens next, and a link to the board card.

### Ticket waits for a GitHub approval (CODEOWNERS)

- **When:** an approved ticket's pull request still needs a required review on GitHub (CODEOWNERS or branch protection). The ticket stays `in_review`. Owners are emailed once per wait (`owner_wait_notified`). [`jobs.py` `sync_owner_wait`](../../backend/ticket_runner/services/jobs.py)
- **To:** the project's approved owners.
- **Subject:** `[{project name}] {ticket key} needs a GitHub approval`
- **Body:** the label **Approve on GitHub**, what the person does (open the pull request on GitHub and approve it, or request changes there), what happens next, the wait note (who GitHub asked, which protected files matched), and a link to the board card.

The same wait also appears on the signed-in board, in **Needs you**, as "Approve {ticket key} on GitHub". Each pull request that still needs the approval is its own link, and it opens that pull request on github.com. The row is shown to requested reviewers and to the code owners of the protected files, when those people are members of the project. The author of the pull request does not see it. When none of the people GitHub is waiting on are members, the project's owners see it instead. A member who cannot give the approval does not see it. The row goes away on the board's next refresh once GitHub is no longer waiting. Public and shared boards do not show the row. The email above is unchanged: it still goes to the owners, once per wait. [`tickets.py` router `_needs_you`](../../backend/ticket_runner/api/routers/tickets.py), [`NeedsYou.tsx`](../../frontend/src/pages/NeedsYou.tsx)

### Ticket is done

- **When:** the ticket becomes `done` on a jobs-API path (a review job reports the pull request merged, a merge job reports it merged, or a webhook or poll sees every pull request of the ticket merged) or when a legacy implement report stores done. [`jobs.py`](../../backend/ticket_runner/services/jobs.py), [`tickets.py` `report_ticket`](../../backend/ticket_runner/services/tickets.py)
- The legacy server review loop can also mark a ticket `done` when it sees the pull request merged. That path does not send this email. [`review.py` `apply_review`](../../backend/ticket_runner/services/review.py)
- **To:** the project's approved owners.
- **Subject:** `[{project name}] {ticket key} done`
- **Body:** the ticket title and a link to the board card.

### Confirm a notification email

- **When:** a person saves a new address on the profile.
- **To:** that new address only.
- **Subject:** `[Ticket runner] Confirm your email`
- **Body:** a link valid for 24 hours.

## What sends nothing

These events change the board and send no email.

- A ticket that stays `need_help` sends no further *needs human* mail after the one sent when it became `need_help`. It may send one *may be ready to continue* email if a pull request change is a sign the cause is fixed. The worker still emails owners when more than 5 tickets of that project need human at the same time.
- A ticket sent back to to-do because CI failed, review requested changes, a person commented, or the pull request has conflicts. [`jobs.py` `evaluate_ticket`, `report_review`](../../backend/ticket_runner/services/jobs.py)
- A ticket claimed, a review started, a merge started, a job released, a lease expired without blocking.
- Join decisions, role changes, and an invitation that is accepted, declined or cancelled.
- Token budget reached.
- Proposal approved, rejected or withdrawn.
- Human approval granted (the ticket moves on to review).
- A GitHub project's config error, or the App missing on the repository.
- A legacy (non-GitHub) review that marks the ticket done. [`review.py` `apply_review`](../../backend/ticket_runner/services/review.py)

A person looking at the board sees those events. Owners are not emailed about them, except the Needs human emails above.
