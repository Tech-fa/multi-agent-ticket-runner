Write down how this project works, from the code as it is now.

${missing}

## The layout (the same in every project)

${layout}

## What to write

- Read the repository. Write `AGENTS.md`, `CLAUDE.md` and `docs/knowledge/` from the code as it is now.
- Move project knowledge that sits in a tool's folder (`.cursor/skills/`, `.claude/skills/`, `.agents/skills/`) into `AGENTS.md` or `docs/knowledge/`. Leave those folders holding only what that tool itself needs.
- Keep anything that already exists and is still true. Do not rewrite a page that already describes the code.
- `AGENTS.md` stays under 150 lines. Link the knowledge pages from it.
- Each statement in `docs/knowledge/` names the file that does it.
- Add no `ticket-runner.yml` unless the project needs `setup`, `services`, `cleanup`, `requires`, or another setting that differs from the defaults. The defaults already read `AGENTS.md`.
- Do not add a changelog.

## Done when

- The missing files from the layout are in the repository.
- `docs/knowledge/README.md` lists every knowledge page.
- Existing tests pass.
