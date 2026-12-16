---
name: internal-audit-agent
description: What the Internal Audit Agent project is, how it is built, and the rules that must not be broken. Use before changing code in this repository, when planning or reviewing a work item, or when asked what the project is, how a component works, where something lives, or how to run, test or evaluate it.
---

# Internal Audit Agent

This skill is the project's living memory. It is updated by every ticket: whoever changes the code records what changed here, in the same branch. Keep it true. If something here is wrong, fix it in your ticket.

**Rules for editing this file**
- Describe what exists now, not what is planned. Planned work lives in the backlog (`internal-audit-agent-work-items.json`) and the plan (`docs/plan.md` once committed, or the ticket runner's `docs/project-plan.md`).
- Every section must stay short. Link to code (`path/to/file.py`) and docs instead of copying them.
- Add one line to the Changelog at the bottom for every ticket: `WI-NNN: what changed, in one sentence`.
- Never write secrets, real customer names, or sensitive sample data here.

## What the project is

An AI agent that runs **internal audits** of an organization's management system (ISO-style, clause 9.2 / ISO 19011 method). It interviews people, collects and analyzes evidence (documents, images, spreadsheets, video, live calls with screen share), keeps structured memory, proposes findings with citations, and produces audit reports, NC registers and corrective action follow-up. It does not replace third-party certification audits.

Three design commitments shape everything:
1. **Standard-agnostic.** Standards are *framework packs* (data). The engine only knows requirement, evidence, finding, corrective action. A new standard must not need a code change.
2. **LLM-agnostic.** All model calls go through the `ModelGateway` by *capability* (`cloud.reasoning`, `cloud.vision`, `local.fast`, `local.masking`, `local.vision`, `embedding`). No provider SDK imports outside the gateway.
3. **Privacy by architecture.** Raw data is only touched by local components. Cloud models see masked text and redacted, signed images only.

Out of scope for this repo (for now): the audit scheduling app, ephemeral sandbox provisioning, and user management (a custom in-house system plugs in through an auth adapter).

## Non-negotiable rules

- **One way out.** Every cloud model call passes the egress guard (fail closed). The gateway refuses cloud calls if no guard is registered. Never add another outbound path.
- **Agents see masked data only.** Agent tools return masked types (`MaskedText`, `RedactedImage`). The rehydrator is never an agent tool. Rehydration happens last, locally, for UI and reports.
- **Secrets are dropped, not tokenized.** `[SECRET_REMOVED · kind]` is irreversible and never stored in the vault.
- **Pseudonyms are stable and typed.** `[PERSON_007 · IT Manager]` means the same person across sessions and audits.
- **Structured outputs only change state.** LLM output that writes state is schema-validated first; no partial writes.
- **Every finding cites evidence.** The agent proposes, a human auditor confirms.
- **No real customer data in the repo.** Eval data is synthetic or consented, with held-out test splits that are never tuned on.
- **Licenses.** No AGPL, SSPL, BUSL or linked copyleft dependencies (for example, no PyMuPDF). Prefer Apache-2.0 or MIT model weights. The CI license check enforces this.

## Architecture (as built)

Update this section as components land. For each, give a one-line purpose and the main path.

| Component | Purpose | Path | Status |
|---|---|---|---|
| _none yet_ | | | |

Target components (from the plan): session API (FastAPI), Vue 3 client, intake and extraction workers, privacy layer (L1 patterns, L2 NER, L3 org dictionary, L4 local LLM, image redactor, pseudonym vault, rehydrator, egress guard), agent runtime (orchestrator, memory retriever, memory writer, evidence analysts, standards expert, finding verifier, report writer), model gateway, Postgres + pgvector, audit bundle export/import.

## Tech stack

Python + FastAPI (backend and agents), Vue 3 + TypeScript + Vite + Pinia + PrimeVue (client), PostgreSQL + pgvector, LiteLLM behind our gateway, llama.cpp / Ollama / vLLM for local models, Presidio + GLiNER + spaCy (PII), PaddleOCR / docTR, Docling, faster-whisper, Piper or Kokoro (TTS), ffmpeg + PySceneDetect, self-hosted LiveKit + coturn, Dramatiq or arq with Valkey, OpenTelemetry. Only the cloud LLM and vision APIs are paid.

Record here any library that was chosen, replaced or rejected, with the reason.

## Repository layout

Update when directories are added.

```text
(fill in as the repo grows)
```

## Commands

Keep these exact and working. The ticket runner passes one of them as `--test-cmd`.

| What | Command |
|---|---|
| Install | _tbd_ |
| Run the stack | _tbd_ |
| Browser check: start the app, URL, test login | _tbd_ |
| All tests | _tbd_ |
| Privacy leak gate | _tbd_ |
| Evals | _tbd_ |

## Domain glossary

- **Framework pack**: a standard as data (requirements, guidance, cross-mappings). Validated by the pack validator.
- **Requirement / AuditItem**: a clause or control; an AuditItem is a requirement x department in an audit plan.
- **Evidence / Fact**: an immutable uploaded artefact; a fact is an atomic, sourced statement with status `claimed` -> `evidenced` -> `verified`.
- **Finding**: conformity, minor NC, major NC, observation or OFI, with citations; status proposed -> verified or flagged -> confirmed or rejected.
- **Corrective action**: root cause, action, owner, due date, effectiveness check.
- **Audit bundle**: everything an audit produced, exported to the customer; the only persistence across sandboxed sessions.
- **Egress log / incident**: record of every payload sent to a cloud model; an incident is a sensitive span found after it was sent.

## Conventions

- Reference hardware for every latency figure: REF-CPU (8 vCPU, 32 GB) and REF-GPU (plus one 24 GB GPU).
- Results of evals and benchmarks go to `reports/<WI-id>.json`.
- Manual checks are signed checklists in `docs/verification/<WI-id>.md`.
- Add coding conventions here as they are agreed (naming, error types, module boundaries).

## Decisions

Short entries: date, decision, reason. Newest first.

- _none yet_

## Gotchas

Things that cost time and would surprise the next person.

- _none yet_

## Changelog

One line per ticket, newest last.

- Skill created from the ticket-runner template.
