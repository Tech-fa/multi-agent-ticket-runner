# Project knowledge layout

No tool's own folder (`.cursor/`, `.claude/`) holds project knowledge.

- `AGENTS.md` at the top of the repository: what the project is, how to run, test and build it, the rules that must not be broken, and links to the pages below. Under 150 lines.
- `CLAUDE.md`: the single line `@AGENTS.md`, because Claude Code reads that name.
- `docs/knowledge/`: how the project behaves **now**, in plain words a person who does not code can read. One page per subject, with `README.md` listing them. Not plans, not specs, no changelog (git has the history, and a shared changelog makes every pull request conflict).

Each statement in `docs/knowledge/` is checked against the code, and links to the file that does it.

The files to copy are in `templates/knowledge/`.
