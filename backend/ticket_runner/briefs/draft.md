# Requirement draft ${draft_id} for ${project}

You are drafting tickets for **${project}** (GitHub `${repo}`). You are in a fresh clone at `<clone>` of `${base}`.
Read it, and the project skills, so the tickets fit how the project is built. Change nothing and push nothing.

${security}
## Project skills

${skills}

${knowledge}

${context}

## Finish

Write the JSON object to a file and report it:

    trun report draft --answer-file <file.json>

If you cannot draft it, report `trun report need-help --note "<the note>"`: what stops you, what you tried, and
the question or decision that would let you draft it (with the options you see).
