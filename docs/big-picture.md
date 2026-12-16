# Internal Audit Agent: the big picture

This page explains how the whole system fits together, so any single work item makes sense. It is generated from `internal-audit-agent-work-items.json` (backlog version 1.3) plus the plan. When the backlog changes, regenerate it instead of editing by hand: `python3 generate-big-picture.py internal-audit-agent-big-picture.md` in the miscellaneous folder, then copy it to the ticket runner's `docs/big-picture.md`. The ticket runner's Map page shows the same content live.

Read it in order the first time. Afterwards, jump to the component map or the glossary.

## 1. What we are building

An AI agent that runs internal audits of an organization's management system (ISO style, clause 9.2 and the ISO 19011 method). It interviews people, analyzes evidence (documents, screenshots, spreadsheets, videos, live calls with screen share), remembers what it learns, proposes findings that cite their evidence, and writes the audit report, the nonconformity register and corrective action follow-up. A human internal auditor confirms every finding. It does not replace third-party certification.

Three commitments explain most design decisions in the backlog:

1. **Any standard.** A standard is a framework pack, which is data. The engine only knows requirements, evidence, findings and corrective actions. Adding a standard needs no code. (WI-003 framework pack format and validator, WI-063 second pack DEMO-QMS)
2. **Any model.** Agents ask the model gateway for a capability and configuration picks the model. Swapping a model requires every gate to pass. (WI-005 model gateway, WI-048 model swap gate)
3. **Sensitive data stays inside.** Only local components read raw data. Paid models see masked text and redacted, signed images, and everything sent is logged. (WI-014 masking engine, WI-016 egress guard)

## 2. One audit, end to end

This is what happens in a session, and which work items make each step possible.

1. **Set up the organization.** Scope, sites, departments, people and roles, systems, customers and suppliers. Names go into the privacy dictionary and get stable tokens. Built by: WI-022 organization onboarding, WI-012 L3 organization dictionary, WI-013 pseudonym vault.
2. **Decide what applies.** The framework pack is loaded and each requirement is marked applicable or excluded with a reason. Built by: WI-008 pack loader and query API, WI-023 applicability.
3. **Plan the audit.** Applicable requirements become audit items (requirement x department) with interviewees, expected evidence and time. Built by: WI-024 audit plan generation.
4. **Interview.** The orchestrator picks the next item, asks, evaluates and follows up, in chat and later by voice. Each prompt is built from a bounded context: the plan, a memory briefing and recent turns. Built by: WI-039 orchestrator (lead auditor), WI-037 context assembler, WI-035 memory retriever, WI-025 session service, WI-027 Vue chat and evidence viewer.
5. **Collect evidence.** Uploads are stored encrypted and never leave. Text is extracted, masked and indexed; images are redacted and signed; analysts map evidence to requirements. Built by: WI-026 evidence intake and storage, WI-029 document extraction, WI-030 masked extracts and index, WI-032 document evidence analyst, WI-050 image redactor, WI-051 vision evidence analyst, WI-052 spreadsheet ingestion, WI-053 video pipeline.
6. **Remember.** After every turn the memory writer stores sourced facts (claimed, evidenced, verified). The retriever builds the next briefing from them. Built by: WI-034 memory writer, WI-035 memory retriever.
7. **Propose and check findings.** The orchestrator logs findings with citations, the verifier checks each one, and the human auditor confirms, rejects or edits. Built by: WI-038 findings model, WI-041 finding verifier, WI-042 Vue findings review.
8. **Report.** Confirmed findings become the audit report and NC register. Tokens are swapped back to real names locally, at the very end. Built by: WI-044 audit report and NC register, WI-015 rehydrator.
9. **Hand over and continue.** Everything is packaged into a signed audit bundle for the customer, because the sandbox is destroyed. The next audit imports it: open NCs become follow-up items and corrective actions are checked for effectiveness. Built by: WI-058 audit bundle export, WI-059 audit bundle import, WI-060 corrective actions.

## 3. Architecture

Each audit runs in its own sandbox, destroyed afterwards. Everything inside the boundary is trusted. The only way out is the model gateway, through the egress guard.

```text
┌─ Sandbox (trusted) ────────────────────────────────────────────────────────────
│ Vue client             Chat, uploads, findings review, facts, calls.
│                        built by WI-027, WI-028, WI-036, WI-042, WI-066
│
│ Session API            Sessions, turns, streaming with real names restored for the person on screen.
│                        built by WI-025
│
│ Intake and extraction  Encrypted storage, malware scan, text, OCR, spreadsheets, video and live transcripts. Raw evidence never leaves.
│                        built by WI-026, WI-029, WI-052, WI-053, WI-067
│
▓ Privacy layer          L1 patterns, L2 names, L3 org dictionary, L4 local LLM, then the masking engine and pseudonym vault; the image redactor for pixels.
▓                        built by WI-010, WI-011, WI-012, WI-021, WI-014, WI-013, WI-050
│
│ Agent runtime          Orchestrator, evidence analysts, standards expert, memory writer and retriever, verifier, report writer. Reads only through the masked tool layer.
│                        built by WI-031, WI-039, WI-032, WI-033, WI-034, WI-035, WI-041, WI-044
│
│ Model gateway          Routes capabilities to models. Local models stay inside.
│                        built by WI-005, WI-006, WI-007
│
▲ Egress guard           Rescan, re-mask once, block if still dirty, log everything sent. The network allowlist enforces it below the code.
▲                        built by WI-016, WI-017
│
│ Data                   Postgres + pgvector, traces, and the audit bundle handed to the customer.
│                        built by WI-002, WI-020, WI-058
│
└────────────────────────────────────────────────────────────────────────────────
  ──► Cloud LLM and vision: Paid APIs. They receive masked text and signed, redacted images only, and reply with tokens that the rehydrator turns back into real names locally. (WI-015)
```
▓ = privacy layer, ▲ = the only way out.

### What masking does to one sentence

```text
John Smith (j.smith@acme.com) restored db-prod-01 with password Hunter2
  ↓ L1 finds the email and the password, L2 the name, L3 the host and John's role, L4 anything contextual
[PERSON_007 · IT Manager] ([EMAIL_of_PERSON_007]) restored [HOST_012 · prod database] with password [SECRET_REMOVED · password]
```
The secret is gone for good. The tokens are stable, so the model can still reason, for example that the same person requested and approved a change, without knowing who it is. People on screen see the real names.

## 4. Component map

Every work item, grouped by epic (area of the system). Epics are for orientation only; they do not change what runs or in what order.

### E01 Platform foundations

Repository, CI, domain model, database, observability.

| Item | Phase | Provides |
|---|---|---|
| **WI-001** Repository scaffolding, local stack and CI quality gates | 0 | Monorepo layout, docker compose stack (api, postgres+pgvector, valkey, local-llm), GET /health, CI jobs for lint, types, tests, coverage and licence allowlist. |
| **WI-002** Domain model and database schema | 0 | SQLAlchemy models and Alembic migrations for the framework, organization and audit layers, typed repositories, immutable Evidence and EgressLog rows. |
| **WI-020** Tracing and seeded-value leak scanning for logs and traces | 0 | OpenTelemetry spans written to a per-session trace file, and scan_seeded_values.py used by tests across the backlog. |

### E02 Framework packs

Standard-agnostic framework pack format, loader, packs.

| Item | Phase | Provides |
|---|---|---|
| **WI-003** Framework pack schema and validator | 0 | The framework pack JSON Schema, the applicability rule grammar, and the `auditpack validate` CLI with stable error codes. |
| **WI-004** Demo framework pack (synthetic, copyright-free) and pilot pack skeleton | 0 | DEMO-MS (a synthetic Annex SL style standard, >= 60 requirements with guidance) and a skeleton of the pilot ISO standard (ids and titles only). |
| **WI-008** Framework pack loader and query API | 0 | Idempotent, versioned pack loading and the query functions get_requirement, get_children, search_framework and get_cross_mappings. |
| **WI-062** Multi-framework (integrated) planning and coverage crediting | 2 | Combined audit plans with equivalent requirements merged, and evidence credited to every equivalent requirement. |
| **WI-063** Second framework pack DEMO-QMS (pack-only change proves standard-agnosticism) | 2 | The DEMO-QMS pack with cross-mappings and a small QMS golden scenario. |

### E03 Model gateway and local models

Capability routing across cloud and local models, local serving, embeddings, structured outputs.

| Item | Phase | Provides |
|---|---|---|
| **WI-005** Model gateway with capability routing, fallback and cost accounting | 0 | ModelGateway complete/stream/embed by capability, config-driven routing with fallback, per-call token and cost records, a mock provider, and the egress guard hook. |
| **WI-006** Local LLM serving and model benchmark | 0 | Local models served behind local.* capabilities (llama.cpp / Ollama / vLLM), a checksum-verified model manifest, and a benchmark report of candidate models. |
| **WI-007** Local embedding service and vector index | 0 | gateway.embed() running offline, a pgvector store tagged by embedding model, and a retrieval API. |
| **WI-009** Structured output validation and safe state mutation | 0 | validate_or_retry(schema, call) with typed errors and transactional writes, used by every state-changing agent step. |

### E04 Privacy layer

Local detection, masking, pseudonym vault, rehydration, egress guard, image redaction.

| Item | Phase | Provides |
|---|---|---|
| **WI-010** Privacy L1: deterministic detectors (patterns, checksums, secrets) | 0 | Regex, checksum and secret detectors returning typed spans with offsets, plus the L1 labeled corpus. |
| **WI-011** Privacy L2: NER detectors (persons, organizations, locations) | 0 | Offline Presidio + GLiNER detection of PERSON, ORG, LOCATION and ADDRESS spans, plus the NER corpus. |
| **WI-012** Privacy L3: organization sensitive-term dictionary | 0 | SensitiveTerm store with exact, variant and fuzzy matching returning spans linked to the term. |
| **WI-013** Pseudonym vault (encrypted, consistent tokens) | 0 | Encrypted token <-> value store issuing stable typed tokens like [PERSON_007], with aliases and export/import for bundles. |
| **WI-014** Masking engine with policy, overlap resolution and role hints | 0 | mask_text(): policy-driven typed pseudonymization with role hints, overlap resolution, a span map, and irreversible secret removal. |
| **WI-015** Rehydrator (token to real value restoration) | 0 | rehydrate() that swaps tokens back to real values for the UI and reports, safe for streamed output. |
| **WI-016** Egress guard (fail-closed payload checks, re-mask retry, outbound preview) and egress log | 0 | A fail-closed scan of every cloud payload (re-mask once, then block), unsigned-image rejection, optional user preview, and the EgressLog of everything sent. |
| **WI-017** Outbound network allowlist (only the gateway reaches allowlisted LLM endpoints) | 0 | Container egress rules generated from config; every other container has no internet access. |
| **WI-021** Privacy L4: local LLM contextual masking pass and model selection | 1 | A local-only contextual span detector merged by the masking engine, with the chosen model and its eval report. |
| **WI-050** Image redaction pipeline (OCR text regions, faces, QR/barcodes) with redaction signature | 2 | redact_image(): OCR-box, face and QR redaction with a manifest and an HMAC signature the egress guard accepts. |
| **WI-064** Strict mode: local VLM image descriptions (no pixels leave) | 2 | A local vision model that describes images as text; with strict mode on, no image is ever sent. |

### E05 Evidence pipeline

Intake, extraction, chunking and analysis of documents, images, spreadsheets and video.

| Item | Phase | Provides |
|---|---|---|
| **WI-026** Evidence intake and vault (hashing, type detection, malware scan, encryption at rest) | 1 | Encrypted storage of originals with SHA-256, MIME sniffing, malware scanning, duplicate detection, and the trigger for extraction. |
| **WI-029** Document extraction (PDF, DOCX, PPTX, HTML, TXT/MD, EML) with OCR fallback | 1 | Raw extracts (text, tables, page and offset mapping, version/owner/approval/review dates), with OCR for scans. |
| **WI-030** Masked extracts, chunking and indexing | 1 | Masked chunks mapped back to source pages, embedded and indexed; retrieval returns masked text only. |
| **WI-032** Evidence Analyst agent (documents) | 1 | An analyst returning requirement mappings, excerpt references, gaps and document-control observations; the compare_documents and cross_reference_evidence tools. |
| **WI-051** Vision Evidence Analyst (images and screenshots) | 2 | Structured analysis of redacted images with key observations, and the get_redacted_image tool. |
| **WI-052** Spreadsheet ingestion (XLSX/CSV) with column-level masking and sampling | 2 | Tables with sensitive columns masked, masked summaries, and the request_sample tool for reproducible sampling. |
| **WI-053** Video pipeline (keyframes, dedup, redaction, local transcription, timeline) | 2 | Redacted, signed keyframes and a masked, timestamped transcript for each video. |
| **WI-054** Video timeline and timestamped evidence viewer | 2 | TimelineEntry records and a viewer that plays from the cited timestamp. |

### E06 Memory

Memory writer, retriever, context assembly, contradiction detection.

| Item | Phase | Provides |
|---|---|---|
| **WI-034** Memory Writer (fact extraction with provenance) | 1 | Fact extraction with provenance and status (claimed, evidenced, verified), dedupe, supersession, session summaries, and the write_fact tool. |
| **WI-035** Memory Retriever (goal-based briefing) | 1 | A budgeted, masked briefing with citations for the current goal, cached per audit item, and the recall tool. |
| **WI-037** Context assembler with token budgeting and rolling summary | 1 | A sectioned prompt builder with per-section budgets and a rolling session summary that keeps open questions. |
| **WI-061** Contradiction detection within and across sessions | 2 | Contradiction flags citing both facts, and the flag_contradiction tool. |

### E07 Agents and orchestration

Tool layer, onboarding, planning, orchestrator interview loop.

| Item | Phase | Provides |
|---|---|---|
| **WI-022** Organization onboarding API (profile, scope, people, systems, sensitive terms) | 1 | Endpoints and CSV import for the org profile, people (roles, internal auditors, process owners), systems and sensitive terms; the get_org_profile and register_sensitive_term tools. |
| **WI-023** Applicability determination (generalized Statement of Applicability) | 1 | Per-requirement applicable/excluded status with justification and a Statement of Applicability style export. |
| **WI-024** Audit plan generation | 1 | A versioned AuditPlan of AuditItems and the create_audit_plan, update_item_status and get_coverage_gaps tools. |
| **WI-025** Session and turn service with WebSocket streaming | 1 | Session lifecycle, persisted turns, and WebSocket streaming of rehydrated agent output with replay on reconnect. |
| **WI-031** Agent tool layer with masked-only boundary and per-role allowlists | 1 | The tool registry with masked return types, per-role allowlists, local token resolution, and the core knowledge and evidence-reading tools. |
| **WI-033** Standards Expert agent | 1 | The ask_standards_expert tool with answers that cite requirement ids. |
| **WI-039** Orchestrator (Lead Auditor) interview loop | 1 | The interview loop that produces item statuses, evidence requests, proposed findings and coaching kept separate from findings. |
| **WI-040** Orchestrator adversarial behaviour handling and rubric eval | 1 | Orchestrator handling for 10 adversarial behaviours and a rubric eval that measures it. |

### E08 Findings and reporting

Findings, verification, human review, reports, corrective actions.

| Item | Phase | Provides |
|---|---|---|
| **WI-038** Findings model and citation enforcement | 1 | The log_finding tool, the Finding status machine, citation validation and ChangeLog entries. |
| **WI-041** Finding Verifier agent | 1 | A supported / partially supported / unsupported verdict with reasons on every proposed finding. |
| **WI-044** Audit report and NC register generation (rehydrated) | 1 | DOCX/PDF audit report and XLSX/CSV NC register built from confirmed findings and rehydrated locally. |
| **WI-060** Corrective action lifecycle and effectiveness verification | 2 | The corrective action lifecycle, overdue flags, effectiveness verification in follow-up audits, and the create_corrective_action tool. |

### E09 Client UI (Vue)

Vue 3 chat, uploads, review screens.

| Item | Phase | Provides |
|---|---|---|
| **WI-027** Vue client: chat and evidence viewer | 1 | The Vue chat with streaming replies and citation chips, and the evidence viewer that opens at the cited page. |
| **WI-028** Vue client: resumable chunked uploads with processing status | 1 | Resumable chunked uploads with per-file processing status. |
| **WI-036** Vue facts view and edit (memory is human-viewable and editable) | 1 | A facts screen with edit, supersede and delete (with reasons) recorded in the ChangeLog. |
| **WI-042** Vue findings review UI (confirm / reject / edit) | 1 | A review screen to confirm, reject or edit findings with the cited evidence beside them. |

### E10 Evaluation

Privacy and audit-quality eval corpora, harnesses and gates.

| Item | Phase | Provides |
|---|---|---|
| **WI-018** Privacy eval corpus v1 (text) and leak gate in CI | 0 | A synthetic labeled text corpus (>= 300 documents, >= 5,000 sensitive spans), the run_leak_eval harness, and the CI privacy-gate. |
| **WI-019** Audit-quality eval harness skeleton with user simulator | 0 | The golden scenario format, the scenario runner, the user simulator, and scoring for gap recall, false findings and citation validity. |
| **WI-043** Auditor feedback loop and session cost budget | 1 | Rejected and edited findings exported as eval cases, confirm/reject rates, and a per-session token budget with warning and pause. |
| **WI-045** Golden audit scenario: small organization and nightly end-to-end job | 1 | A small synthetic organization scenario and the nightly audit-e2e job. |
| **WI-046** Golden audit scenario: medium organization | 1 | A medium scenario in the nightly job with quality and cloud-token baselines. |
| **WI-047** Golden audit scenario: complex organization and Phase 1 quality gate | 1 | A complex scenario, the Phase 1 quality gate over all three scenarios, run-to-run variance and the over-masking impact. |
| **WI-048** Model swap gate (one command runs every gate for a model configuration) | 1 | The run_all command that runs every registered gate for a model config, and a CI rule on model config changes. |
| **WI-049** Image privacy eval corpus (screenshots and photos with annotated sensitive regions) | 2 | >= 300 annotated images (screenshots, photos, layout-heavy pages) with sensitive regions, faces and codes. |
| **WI-055** Golden scenario media extension (images and videos as evidence) | 2 | The medium scenario extended with image and video evidence, including gaps only visible in media. |
| **WI-056** Privacy eval corpus v2: audio and video | 2 | An annotated audio and video privacy corpus, including spoken forms like 'john dot smith at corp dot com'. |
| **WI-057** Media privacy leak gate (images, audio, video) | 2 | A nightly media privacy gate registered in the model swap gate. |

### E11 Continuity and audit bundle

Bundle export/import, audit programme, multi-framework audits.

| Item | Phase | Provides |
|---|---|---|
| **WI-058** Audit bundle export (format spec, manifest, signing, encryption) | 2 | A signed, checksummed, encrypted audit bundle with a spec and a verifier. |
| **WI-059** Audit bundle import and cross-audit continuity | 2 | Verified bundle import with stable pseudonym tokens and prior open NCs turned into follow-up items. |
| **WI-065** Audit programme planning (multi-audit cycle) | 2 | A 12-month risk-weighted audit programme with JSON and ICS export for the scheduling app. |

### E12 Live interaction

Self-hosted realtime voice, streaming masking, screen share.

| Item | Phase | Provides |
|---|---|---|
| **WI-066** Self-hosted LiveKit integration (rooms, Vue call UI, TURN) | 3 | Self-hosted LiveKit rooms and TURN, the Vue call screen, per-participant audio tracks, and the start_call tool. |
| **WI-067** Streaming local speech-to-text with inline L1-L3 masking | 3 | Masked live transcript segments attributed to each speaker. |
| **WI-068** Voice agent loop with local TTS, barge-in and latency budget | 3 | A live spoken interview with barge-in, within the voice latency budget. |
| **WI-069** Live screen share: frame capture, redaction and analysis | 3 | Redacted, analyzed frames of what the user is showing, and the capture_screen_frame tool. |
| **WI-070** Post-call processing: async L4 pass, leak accounting, summary and facts | 3 | Re-masked transcripts, EgressIncident records for anything sent before it was recognized, a call summary and facts. |

### E13 Insight

Trends, management review inputs, pack authoring.

| Item | Phase | Provides |
|---|---|---|
| **WI-071** Trend analysis and management review inputs across audits | 4 | Recurring weakness detection, trend tables, and a management review input document. |
| **WI-072** Framework pack authoring: backend drafting from licensed standard text | 4 | Draft framework packs generated from a customer-licensed standard document, validated before load. |
| **WI-073** Framework pack authoring: Vue review UI | 4 | A Vue review screen with edit, diff and approve. |

## 5. Build path

73 items, about 324 engineer-days in total. Each phase ends with something that works.

### Phase 0: Foundations and text privacy

20 items, 83 days. Repo, schema, pack format, model gateway, local models, the text masking layer, egress guard and network allowlist, the text leak gate and the audit eval harness. Nothing user-facing yet: at the end, text can be masked and a CI gate proves it does not leak.

### Phase 1: Text and document audit

28 items, 126 days. Onboarding, applicability, the plan, the chat interview, document evidence, memory, findings with a verifier and human review, the report. At the end a person can run a full internal audit, and the Phase 1 gate (WI-047) measures its quality on three synthetic organizations.

### Phase 2: Rich evidence and continuity

17 items, 73 days. Images, spreadsheets and video redacted locally, the media leak gate, audit bundle export and import, corrective actions, contradiction detection, a second standard with zero code, strict mode and the audit programme.

### Phase 3: Live calls

5 items, 27 days. Self-hosted voice calls, streaming local transcription with masking, the spoken interview, live screen share and post-call leak accounting.

### Phase 4: Insight

3 items, 15 days. Trends across audits, management review inputs, and authoring packs for real standards.

### Critical path

The longest chain of dependencies is 89 engineer-days. Nothing at the end of it can start earlier, however many people work in parallel:

WI-001 repo, local stack and CI → WI-010 L1 pattern detectors → WI-011 L2 name detectors → WI-014 masking engine → WI-018 text privacy corpus and leak gate → WI-021 L4 local LLM masking → WI-030 masked extracts and index → WI-031 agent tool layer → WI-034 memory writer → WI-035 memory retriever → WI-037 context assembler → WI-039 orchestrator (lead auditor) → WI-045 golden scenario: small org → WI-046 golden scenario: medium org → WI-058 audit bundle export → WI-059 audit bundle import → WI-060 corrective actions → WI-071 trends and management review

## 6. Dependency graph

One graph per phase. Arrows point from an item to the items that need it. Items from earlier phases appear as grey boxes.

### Phase 0

```mermaid
flowchart LR
  WI001["WI-001<br/>repo, local stack and CI"]
  WI002["WI-002<br/>domain model and database"]
  WI003["WI-003<br/>framework pack format and validator"]
  WI004["WI-004<br/>demo packs"]
  WI005["WI-005<br/>model gateway"]
  WI006["WI-006<br/>local LLM serving"]
  WI007["WI-007<br/>local embeddings and vector index"]
  WI008["WI-008<br/>pack loader and query API"]
  WI009["WI-009<br/>structured output layer"]
  WI010["WI-010<br/>L1 pattern detectors"]
  WI011["WI-011<br/>L2 name detectors"]
  WI012["WI-012<br/>L3 organization dictionary"]
  WI013["WI-013<br/>pseudonym vault"]
  WI014["WI-014<br/>masking engine"]
  WI015["WI-015<br/>rehydrator"]
  WI016["WI-016<br/>egress guard"]
  WI017["WI-017<br/>network allowlist"]
  WI018["WI-018<br/>text privacy corpus and leak gate"]
  WI019["WI-019<br/>audit eval harness and simulator"]
  WI020["WI-020<br/>tracing and leak scanner"]
  WI001 --> WI002
  WI001 --> WI003
  WI003 --> WI004
  WI001 --> WI005
  WI002 --> WI005
  WI001 --> WI006
  WI005 --> WI006
  WI002 --> WI007
  WI005 --> WI007
  WI002 --> WI008
  WI003 --> WI008
  WI007 --> WI008
  WI005 --> WI009
  WI001 --> WI010
  WI010 --> WI011
  WI002 --> WI012
  WI010 --> WI012
  WI002 --> WI013
  WI010 --> WI014
  WI011 --> WI014
  WI012 --> WI014
  WI013 --> WI014
  WI013 --> WI015
  WI014 --> WI015
  WI005 --> WI016
  WI010 --> WI016
  WI012 --> WI016
  WI013 --> WI016
  WI001 --> WI017
  WI005 --> WI017
  WI014 --> WI018
  WI016 --> WI018
  WI002 --> WI019
  WI005 --> WI019
  WI005 --> WI020
  WI013 --> WI020
  WI019 --> WI020
  classDef earlier fill:#eee,stroke:#999,color:#555
```

### Phase 1

```mermaid
flowchart LR
  WI021["WI-021<br/>L4 local LLM masking"]
  WI022["WI-022<br/>organization onboarding"]
  WI023["WI-023<br/>applicability"]
  WI024["WI-024<br/>audit plan generation"]
  WI025["WI-025<br/>session service"]
  WI026["WI-026<br/>evidence intake and storage"]
  WI027["WI-027<br/>Vue chat and evidence viewer"]
  WI028["WI-028<br/>Vue uploads"]
  WI029["WI-029<br/>document extraction"]
  WI030["WI-030<br/>masked extracts and index"]
  WI031["WI-031<br/>agent tool layer"]
  WI032["WI-032<br/>document evidence analyst"]
  WI033["WI-033<br/>standards expert"]
  WI034["WI-034<br/>memory writer"]
  WI035["WI-035<br/>memory retriever"]
  WI036["WI-036<br/>Vue facts view"]
  WI037["WI-037<br/>context assembler"]
  WI038["WI-038<br/>findings model"]
  WI039["WI-039<br/>orchestrator (lead auditor)"]
  WI040["WI-040<br/>adversarial behaviour handling"]
  WI041["WI-041<br/>finding verifier"]
  WI042["WI-042<br/>Vue findings review"]
  WI043["WI-043<br/>auditor feedback and cost budget"]
  WI044["WI-044<br/>audit report and NC register"]
  WI045["WI-045<br/>golden scenario: small org"]
  WI046["WI-046<br/>golden scenario: medium org"]
  WI047["WI-047<br/>golden scenario: complex org and Phase 1 gate"]
  WI048["WI-048<br/>model swap gate"]
  WI006 --> WI021
  WI014 --> WI021
  WI018 --> WI021
  WI002 --> WI022
  WI012 --> WI022
  WI013 --> WI022
  WI014 --> WI022
  WI008 --> WI023
  WI022 --> WI023
  WI009 --> WI023
  WI023 --> WI024
  WI009 --> WI024
  WI002 --> WI025
  WI015 --> WI025
  WI002 --> WI026
  WI001 --> WI026
  WI025 --> WI027
  WI026 --> WI027
  WI027 --> WI028
  WI026 --> WI028
  WI026 --> WI029
  WI029 --> WI030
  WI021 --> WI030
  WI007 --> WI030
  WI008 --> WI031
  WI030 --> WI031
  WI013 --> WI031
  WI031 --> WI032
  WI009 --> WI032
  WI008 --> WI033
  WI031 --> WI033
  WI031 --> WI034
  WI009 --> WI034
  WI006 --> WI034
  WI034 --> WI035
  WI034 --> WI036
  WI027 --> WI036
  WI035 --> WI037
  WI024 --> WI037
  WI031 --> WI038
  WI009 --> WI038
  WI037 --> WI039
  WI032 --> WI039
  WI024 --> WI039
  WI025 --> WI039
  WI019 --> WI039
  WI038 --> WI039
  WI039 --> WI040
  WI038 --> WI041
  WI027 --> WI042
  WI041 --> WI042
  WI042 --> WI043
  WI005 --> WI043
  WI041 --> WI043
  WI042 --> WI044
  WI015 --> WI044
  WI019 --> WI045
  WI039 --> WI045
  WI041 --> WI045
  WI044 --> WI045
  WI004 --> WI045
  WI045 --> WI046
  WI046 --> WI047
  WI047 --> WI048
  WI018 --> WI048
  WI021 --> WI048
  WI016 --> WI048
  WI001["WI-001<br/>repo, local stack and CI"]:::earlier
  WI002["WI-002<br/>domain model and database"]:::earlier
  WI004["WI-004<br/>demo packs"]:::earlier
  WI005["WI-005<br/>model gateway"]:::earlier
  WI006["WI-006<br/>local LLM serving"]:::earlier
  WI007["WI-007<br/>local embeddings and vector index"]:::earlier
  WI008["WI-008<br/>pack loader and query API"]:::earlier
  WI009["WI-009<br/>structured output layer"]:::earlier
  WI012["WI-012<br/>L3 organization dictionary"]:::earlier
  WI013["WI-013<br/>pseudonym vault"]:::earlier
  WI014["WI-014<br/>masking engine"]:::earlier
  WI015["WI-015<br/>rehydrator"]:::earlier
  WI016["WI-016<br/>egress guard"]:::earlier
  WI018["WI-018<br/>text privacy corpus and leak gate"]:::earlier
  WI019["WI-019<br/>audit eval harness and simulator"]:::earlier
  classDef earlier fill:#eee,stroke:#999,color:#555
```

### Phase 2

```mermaid
flowchart LR
  WI049["WI-049<br/>image privacy corpus"]
  WI050["WI-050<br/>image redactor"]
  WI051["WI-051<br/>vision evidence analyst"]
  WI052["WI-052<br/>spreadsheet ingestion"]
  WI053["WI-053<br/>video pipeline"]
  WI054["WI-054<br/>video timeline viewer"]
  WI055["WI-055<br/>golden scenario: media"]
  WI056["WI-056<br/>audio and video privacy corpus"]
  WI057["WI-057<br/>media leak gate"]
  WI058["WI-058<br/>audit bundle export"]
  WI059["WI-059<br/>audit bundle import"]
  WI060["WI-060<br/>corrective actions"]
  WI061["WI-061<br/>contradiction detection"]
  WI062["WI-062<br/>multi-framework planning"]
  WI063["WI-063<br/>second pack DEMO-QMS"]
  WI064["WI-064<br/>strict mode (local vision)"]
  WI065["WI-065<br/>audit programme"]
  WI018 --> WI049
  WI014 --> WI050
  WI016 --> WI050
  WI029 --> WI050
  WI049 --> WI050
  WI050 --> WI051
  WI032 --> WI051
  WI030 --> WI052
  WI050 --> WI053
  WI051 --> WI053
  WI014 --> WI053
  WI053 --> WI054
  WI027 --> WI054
  WI046 --> WI055
  WI051 --> WI055
  WI053 --> WI055
  WI018 --> WI056
  WI049 --> WI056
  WI056 --> WI057
  WI050 --> WI057
  WI053 --> WI057
  WI048 --> WI057
  WI044 --> WI058
  WI013 --> WI058
  WI020 --> WI058
  WI046 --> WI058
  WI058 --> WI059
  WI024 --> WI059
  WI035 --> WI059
  WI038 --> WI060
  WI059 --> WI060
  WI039 --> WI060
  WI019 --> WI060
  WI034 --> WI061
  WI059 --> WI061
  WI039 --> WI061
  WI008 --> WI062
  WI024 --> WI062
  WI032 --> WI062
  WI062 --> WI063
  WI047 --> WI063
  WI004 --> WI063
  WI050 --> WI064
  WI051 --> WI064
  WI006 --> WI064
  WI055 --> WI064
  WI024 --> WI065
  WI059 --> WI065
  WI004["WI-004<br/>demo packs"]:::earlier
  WI006["WI-006<br/>local LLM serving"]:::earlier
  WI008["WI-008<br/>pack loader and query API"]:::earlier
  WI013["WI-013<br/>pseudonym vault"]:::earlier
  WI014["WI-014<br/>masking engine"]:::earlier
  WI016["WI-016<br/>egress guard"]:::earlier
  WI018["WI-018<br/>text privacy corpus and leak gate"]:::earlier
  WI019["WI-019<br/>audit eval harness and simulator"]:::earlier
  WI020["WI-020<br/>tracing and leak scanner"]:::earlier
  WI024["WI-024<br/>audit plan generation"]:::earlier
  WI027["WI-027<br/>Vue chat and evidence viewer"]:::earlier
  WI029["WI-029<br/>document extraction"]:::earlier
  WI030["WI-030<br/>masked extracts and index"]:::earlier
  WI032["WI-032<br/>document evidence analyst"]:::earlier
  WI034["WI-034<br/>memory writer"]:::earlier
  WI035["WI-035<br/>memory retriever"]:::earlier
  WI038["WI-038<br/>findings model"]:::earlier
  WI039["WI-039<br/>orchestrator (lead auditor)"]:::earlier
  WI044["WI-044<br/>audit report and NC register"]:::earlier
  WI046["WI-046<br/>golden scenario: medium org"]:::earlier
  WI047["WI-047<br/>golden scenario: complex org and Phase 1 gate"]:::earlier
  WI048["WI-048<br/>model swap gate"]:::earlier
  classDef earlier fill:#eee,stroke:#999,color:#555
```

### Phase 3

```mermaid
flowchart LR
  WI066["WI-066<br/>LiveKit calls"]
  WI067["WI-067<br/>streaming speech-to-text"]
  WI068["WI-068<br/>voice agent"]
  WI069["WI-069<br/>live screen share"]
  WI070["WI-070<br/>post-call processing"]
  WI025 --> WI066
  WI027 --> WI066
  WI066 --> WI067
  WI014 --> WI067
  WI056 --> WI067
  WI067 --> WI068
  WI039 --> WI068
  WI015 --> WI068
  WI035 --> WI068
  WI066 --> WI069
  WI050 --> WI069
  WI051 --> WI069
  WI064 --> WI069
  WI068 --> WI070
  WI021 --> WI070
  WI034 --> WI070
  WI056 --> WI070
  WI014["WI-014<br/>masking engine"]:::earlier
  WI015["WI-015<br/>rehydrator"]:::earlier
  WI021["WI-021<br/>L4 local LLM masking"]:::earlier
  WI025["WI-025<br/>session service"]:::earlier
  WI027["WI-027<br/>Vue chat and evidence viewer"]:::earlier
  WI034["WI-034<br/>memory writer"]:::earlier
  WI035["WI-035<br/>memory retriever"]:::earlier
  WI039["WI-039<br/>orchestrator (lead auditor)"]:::earlier
  WI050["WI-050<br/>image redactor"]:::earlier
  WI051["WI-051<br/>vision evidence analyst"]:::earlier
  WI056["WI-056<br/>audio and video privacy corpus"]:::earlier
  WI064["WI-064<br/>strict mode (local vision)"]:::earlier
  classDef earlier fill:#eee,stroke:#999,color:#555
```

### Phase 4

```mermaid
flowchart LR
  WI071["WI-071<br/>trends and management review"]
  WI072["WI-072<br/>pack authoring: drafting"]
  WI073["WI-073<br/>pack authoring: review screen"]
  WI059 --> WI071
  WI060 --> WI071
  WI044 --> WI071
  WI003 --> WI071
  WI003 --> WI072
  WI029 --> WI072
  WI062 --> WI072
  WI072 --> WI073
  WI027 --> WI073
  WI003["WI-003<br/>framework pack format and validator"]:::earlier
  WI027["WI-027<br/>Vue chat and evidence viewer"]:::earlier
  WI029["WI-029<br/>document extraction"]:::earlier
  WI044["WI-044<br/>audit report and NC register"]:::earlier
  WI059["WI-059<br/>audit bundle import"]:::earlier
  WI060["WI-060<br/>corrective actions"]:::earlier
  WI062["WI-062<br/>multi-framework planning"]:::earlier
  classDef earlier fill:#eee,stroke:#999,color:#555
```

## 7. How to read a work item

Each item in the backlog (and each card on the ticket board) has the same parts:

- **Why** and **Provides**: why the item exists and what it hands to later items. Start here.
- **Builds on / Needed by**: the items it uses and the items that rely on it, with titles. If you are unsure what an upstream item gives you, read its *Provides* line.
- **Scope in / out**: what to build and what not to build.
- **Deliverables**: files and artefacts it must produce.
- **Tools / entities**: agent tools it registers and database tables it adds (each has a global definition-of-done rule).
- **Acceptance criteria**: Given/When/Then, each with a verification method (unit, integration, e2e, eval, benchmark, manual) and a threshold. This is how "done" is decided.
- **Metrics**: numbers recorded in `reports/<id>.json`.
- **Definition of done**: item-specific rules on top of the global list.
- **Terms**: glossary entries the item uses (below).

Inline references are written as `WI-014 (masking engine)`, so the name tells you what the other item is.

## 8. Glossary

- **Framework pack**: A standard (ISO 27001, 9001, ...) described as data: requirements, guidance questions, sampling hints, cross-mappings. Adding a standard means adding a pack, never code.
- **DEMO-MS / DEMO-QMS**: Synthetic, copyright-free standards we wrote for development and evals. DEMO-MS is modeled on Annex SL clauses 4-10 plus controls; DEMO-QMS is a second one used to prove standard-agnosticism.
- **Requirement / AuditItem**: A requirement is one clause or control of a standard. An AuditItem is one requirement for one department inside an audit plan; the orchestrator works item by item.
- **Applicability / SoA**: Which requirements apply to the organization's scope, with a justification for each exclusion (generalizes ISO 27001's Statement of Applicability).
- **Evidence**: An uploaded document, image, spreadsheet, video or call recording. Originals are immutable, hashed and never leave the sandbox.
- **Fact**: One atomic statement with its source, stored by the memory writer. Status moves claimed (someone said it) -> evidenced (an artefact supports it) -> verified (sampled and confirmed).
- **Finding**: The agent's audit conclusion on a requirement: conformity, minor NC, major NC, observation, or OFI (opportunity for improvement). Always cites evidence; proposed by the agent, confirmed or rejected by a person.
- **NC / OFI**: NC = nonconformity (a requirement is not met; minor or major). OFI = opportunity for improvement (advice, not a failure).
- **Corrective action (CA)**: Root cause, action, owner and due date for an NC; closed only after its effectiveness is verified, usually in a later audit.
- **Audit bundle**: Everything an audit produced (data, evidence, reports, egress log, encrypted vault, traces), signed and delivered to the customer. Each audit runs in a sandbox that is destroyed afterwards, so the bundle is the only persistence; the next audit imports it.
- **Sandbox**: The isolated instance an audit session runs in. All data lives there; it is destroyed when the session ends. Provisioning it is out of scope for this backlog.
- **Cloud model / local model**: Cloud models (paid APIs) do the hard reasoning and vision, on masked data only. Local open-weight models run inside the sandbox and are the only models allowed to read raw data.
- **Capability**: What an agent asks the model gateway for (cloud.reasoning, cloud.vision, local.fast, local.masking, local.vision, embedding). Config decides which model serves it.
- **Model gateway**: The only code allowed to call models. Routes capabilities to models, records cost, and refuses cloud calls unless the egress guard is registered.
- **Masking / masked**: Replacing sensitive values with typed tokens before text reaches a cloud model. Agents and their tools only ever handle masked data.
- **L1 / L2 / L3 / L4**: The four masking detector layers. L1: patterns and checksums (emails, IPs, cards, keys, passwords). L2: name recognition (people, organizations, places). L3: the organization's own dictionary (employees, customers, hostnames). L4: a local LLM for contextual details the others miss.
- **Pseudonym vault / token**: Encrypted local store mapping real values to stable tokens such as [PERSON_007]. The same person keeps the same token across sessions and audits.
- **Role hint**: Extra context kept inside a token so reasoning still works, e.g. [PERSON_007 · IT Manager] or [HOST_012 · prod database].
- **Secret removal**: Passwords, keys and tokens are not pseudonymized; they are replaced by [SECRET_REMOVED · kind] and cannot be restored.
- **Rehydrate**: Swap tokens back to real values, locally, for the person on screen and for final reports. Never available to agents.
- **Egress guard / egress log**: The single, fail-closed checkpoint every cloud call passes: rescans the payload, re-masks once, blocks if still dirty, and logs everything that was sent (the egress log) so the customer can see it.
- **EgressIncident**: A sensitive detail recognized only after it was already sent (for example during a live call); recorded for leak accounting.
- **Redaction signature**: An HMAC over a redacted image's hash issued by the image redactor. The egress guard only lets signed images out.
- **Strict mode**: Per-customer setting where no image ever leaves: a local vision model describes images as text instead.
- **Seeded value**: A known fake sensitive value planted in test data so a test can prove it never shows up where it must not (outputs, logs, traces, the egress log).
- **Corpus / dev and test split**: Labeled eval data. Every dataset has a dev split (to tune on) and a held-out test split (thresholds are measured here, never tuned on).
- **Leak gate / privacy gate**: CI job that runs the privacy corpus through the full masking pipeline and fails if recall drops below the thresholds.
- **Golden scenario**: A synthetic organization with seeded gaps, evidence and a scripted user simulator, used to measure audit quality end to end every night.
- **User simulator**: An LLM persona that answers the agent's questions only from its scenario knowledge base, and says when it does not know.
- **Gap recall / false finding rate**: Gap recall: share of seeded gaps the agent found. False finding rate: NC/observation findings on requirements labeled conformant, divided by all NC/observation findings.
- **REF-CPU / REF-GPU**: The two reference machines all latency targets are measured on: 8 vCPU / 32 GB, and the same plus one 24 GB GPU.
- **Orchestrator**: The lead auditor agent that runs the interview. Other agents (analysts, memory, verifier, standards expert, report writer) work for it.
- **Briefing**: The compact (about 2k tokens) summary of relevant facts, findings and evidence the memory retriever builds for each orchestrator turn.
- **Model swap gate**: One command that runs every quality and privacy gate for a candidate model configuration; required before model config changes merge.
