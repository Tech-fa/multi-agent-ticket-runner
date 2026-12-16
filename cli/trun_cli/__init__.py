"""trun: the agent-side CLI of ticket-runner.

It signs in to a ticket-runner server (device flow), takes jobs (implement, review, merge, draft), runs the
person's own coding agent on them in a fresh clone, streams the chat, measures the token usage and reports.
The GitHub token stays on this machine: no request to the server can carry it.
"""

__version__ = "0.1.0"
