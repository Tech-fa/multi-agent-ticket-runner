# Internal Audit Agent — System Plan

> Purpose: an AI agent that helps organizations run **internal audits** of their management systems (ISO clause 9.2 / ISO 19011 style). It does **not** replace third-party certification audits — it helps ensure the implemented management system is effective and audit-ready.
>
> The design is **standard-agnostic** (any ISO or other framework), **LLM-agnostic** (any provider or local model), and **privacy-first** (the paid/cloud LLM never sees sensitive data).
>
> **Scope of this document: the agent itself.** The scheduling app, user management (custom, in-house), and sandbox orchestration are noted in §12 but intentionally out of scope for now.

---

## 1. Design Principles

1. **Standards are data, not code** — every standard is a loadable *framework pack*. The engine only knows generic concepts: requirement, evidence, finding, corrective action.
2. **LLMs behind a gateway** — core logic never calls a provider SDK directly. Agents request a *capability* (vision, long-context, cheap/fast, reasoning); the gateway routes it to the configured model.
3. **Privacy by architecture** — raw data is only ever touched by local components. The cloud LLM sees **masked text and redacted images only**. There is exactly one outbound path, and it is guarded.
4. **Structured outputs, validated by our code** — every LLM output that changes state must pass schema validation.
5. **Every claim cites a source** — no finding exists without a link to evidence or an interview turn.
6. **Human is the authority** — the agent *proposes* findings, the internal auditor *confirms*.
7. **Evals make models swappable** — switching models (cloud or local) requires passing the regression suite, including privacy leak tests.
8. **Open source first** — the only paid services are the cloud LLM(s) and vision-capable model(s). Everything else is open-source and self-hosted.

---

## 2. Session Flow

1. **Scoping** — framework(s), org units, sites, audit type (readiness check, scheduled internal audit, follow-up), applicability.
2. **Privacy setup** — load the org's sensitive-term dictionary (employee names, customers, hostnames, codenames) and masking policy.
3. **Planning** — agent builds the audit plan: which requirements apply, what evidence each needs, ordering and interviewees.
4. **Evidence collection** — interview loop: agent asks → user answers / uploads documents, images, videos / shares screen / joins a live call → **local privacy layer masks** → agent evaluates → follow-up or move on.
5. **Assessment** — each requirement marked Conformity / Minor NC / Major NC / Observation / Opportunity for Improvement, with cited evidence.
6. **Reporting** — audit report, NC register, corrective action requests, evidence index — **rehydrated locally** with real names/values before delivery.
7. **Follow-up** — later sessions verify corrective actions are closed **and effective** (prior audit bundle imported, see §12).

### Internal-audit specifics
- **Audit programme** — rolling audits over a cycle (e.g., all clauses within 12 months, high-risk areas more frequently).
- **Continuity** — prior findings and corrective actions carried across audits.
- **Trend analysis** — recurring weaknesses feed management review (clause 9.3).
- **Corrective action tracking** — root cause, action, owner, due date, effectiveness verification.
- **Auditor independence** — flag when someone is effectively auditing their own work (works on pseudonyms, see §5).
- **Coaching allowed** — the agent may suggest improvements, but keeps *findings* and *advice* clearly separated.

---

## 3. Standard-Agnostic Domain Model

### Framework layer (loaded from packs)
- `Framework` — e.g., "ISO 27001:2022", versioned
- `Requirement` — hierarchical (clause → sub-clause → control), text, type (`shall` / `should` / `control`), applicability rules, expected evidence types
- `EvidenceType` — policy, procedure, record, log, interview, observation, configuration
- `CrossMapping` — requirement ↔ requirement across frameworks (Integrated Management System audits; Annex SL clauses 4–10 are shared)
- `AuditGuidance` — suggested questions, sampling hints, common nonconformities

### Organization layer
- `Organization`, `Scope`, `Site`, `Department`, `Person` (role, responsibilities), `System/Asset`, `Document` (versioned)
- `Applicability` — which requirements are in scope + justification (generalized SoA)
- `SensitiveTerm` — org-specific dictionary for masking (names, customers, hostnames, codenames)

### Audit layer
- `AuditProgramme` → `Audit` → `AuditPlan` → `AuditItem` (requirement × department × status)
- `Session` → `Turn` (chat, call, upload)
- `Evidence` (raw, immutable, hashed — **never leaves the sandbox**) → `EvidenceExtract` (raw text/OCR/transcript) → `MaskedExtract` (what the agent sees)
- `Fact` — atomic statement (masked form) + source + status (`claimed` / `evidenced` / `verified`) + validity period
- `Finding` — type, requirement, evidence refs, rationale, confirmed-by
- `CorrectiveAction` — root cause, action, owner, due date, effectiveness check
- `PseudonymMap` — token ↔ real value (encrypted, local only)
- `EgressLog` — every payload sent to a cloud model (masked), for customer review

### Framework pack example

```yaml
framework: { id: iso-27001-2022, name: "ISO/IEC 27001:2022" }
requirements:
  - id: "A.8.13"
    parent: "A.8"
    title: "Information backup"
    type: control
    text: "Backup copies of information, software and systems shall be..."
    expected_evidence: [policy, procedure, record, configuration]
    guidance:
      questions:
        - "How often are backups performed and who verifies them?"
        - "When was a restore last tested?"
      sampling: "Select 2-3 restore test records from the last 12 months"
      common_ncs: ["Restore never tested", "Backups not covered by retention policy"]
cross_mappings:
  - { from: "9.2", to: "iso-9001-2015:9.2", relation: equivalent }
```

New standard = new pack, no code change. ISO texts are copyrighted — organizations supply licensed text; packs ship structure + guidance.

---

## 4. Privacy Layer (Local Masking)

### 4.1 Trust zones

```
┌──────────────────────────── Sandbox instance (TRUSTED) ─────────────────────────────┐
│                                                                                     │
│  User input ──► Intake & Extraction (local: parsing, OCR, STT, frame extraction)    │
│                         │                                                           │
│                         ▼                                                           │
│                 Evidence Vault (RAW — never leaves)                                 │
│                         │                                                           │
│                         ▼                                                           │
│   ┌─────────────── PRIVACY LAYER (local only) ──────────────┐                       │
│   │ L1 Deterministic detectors (regex, checksums, secrets)  │                       │
│   │ L2 NER detectors (PII entity models)                    │                       │
│   │ L3 Org dictionary (known names, customers, hosts)       │                       │
│   │ L4 Local LLM contextual pass (what L1–L3 missed)        │                       │
│   │ Image redactor (OCR boxes, faces, QR/barcodes → blur)   │                       │
│   │ Pseudonym Vault (token ↔ real, encrypted)               │                       │
│   └──────────────────────────┬──────────────────────────────┘                       │
│                              │ masked text / redacted images                        │
│                              ▼                                                      │
│   Agent Runtime (orchestrator + subagents) — sees MASKED data only                  │
│                              │                                                      │
│                              ▼                                                      │
│   EGRESS GUARD: re-scan payload → block on hit → log → ────────────────────────────►│──► Cloud LLM / Vision API
│                                                                                     │       (UNTRUSTED)
│   Rehydrator ◄── model responses (tokens) ──────────────────────────────────────────│◄──
│        │                                                                            │
│        ▼                                                                            │
│   UI display & final reports with real values                                       │
└─────────────────────────────────────────────────────────────────────────────────────┘
```

### 4.2 Detection tiers (text)

| Tier | What it catches | Tooling (open source) | Speed |
|---|---|---|---|
| L1 Deterministic | Emails, phones, IPs, URLs, IBAN/card numbers (checksum), national IDs, API keys, tokens, passwords, private keys, connection strings | Regex + checksum validators, Presidio pattern recognizers, `detect-secrets` / gitleaks rule sets | µs–ms |
| L2 NER | Person names, organizations, locations, addresses | Microsoft Presidio + GLiNER (PII models) / spaCy | ms |
| L3 Org dictionary | Employee names, customer names, internal hostnames, project codenames, supplier names | Exact + fuzzy matching (rapidfuzz), seeded at onboarding and grown during session | ms |
| L4 Local LLM | Contextual leaks: "the CFO's daughter", unusual identifiers, free-text secrets, sensitive business details | Small local instruct model via llama.cpp / Ollama / vLLM, prompted to return spans as JSON | 100ms–s |

L1–L3 run on everything (including live streaming). L4 runs on documents and transcripts; for live calls it runs asynchronously behind the fast tiers.

### 4.3 Masking strategy — keep meaning, remove identity

Audit reasoning still needs structure (segregation of duties, "same person approved and requested", dates of reviews). So masking is **consistent, typed pseudonymization**, not blanking:

| Category | Default action | Example |
|---|---|---|
| Person names | Consistent pseudonym + role | `John Smith (IT Manager)` → `[PERSON_007 · IT Manager]` |
| Organizations / customers / suppliers | Consistent pseudonym + type | `Acme Bank` → `[CUSTOMER_003]` |
| Emails / phones | Pseudonym tied to person token | `j.smith@corp.com` → `[EMAIL_of_PERSON_007]` |
| Hostnames / IPs | Pseudonym, keep type/zone | `db-prod-01.corp.local` → `[HOST_012 · prod database]` |
| Secrets (keys, passwords, tokens) | **Drop entirely — not reversible** | `AKIA...` → `[SECRET_REMOVED · AWS key]` |
| Financial / ID numbers | Redact, keep format hint | `[IBAN_REDACTED]` |
| Dates | **Keep** by default (needed for audit evidence) | configurable |
| Job titles / departments | **Keep** (needed for audit reasoning) | configurable |

- Tokens are **stable per organization** (PERSON_007 is the same person across sessions and audits) — stored in the Pseudonym Vault and carried in the audit bundle.
- Masking policy is **configurable per customer** (mask / generalize / keep per category), with a "strict mode" for highly sensitive orgs.

### 4.4 Images, documents, video, screen share

| Input | Local processing before anything leaves |
|---|---|
| Documents (PDF/DOCX/XLSX) | Extract text locally → mask → send masked text. Layout-heavy pages: render page → image redaction → send redacted image. Originals never sent. |
| Images / screenshots | Local OCR (with bounding boxes) → PII detection on OCR text → blur/black-box regions; face detection → blur; QR/barcode detection → blur; then send redacted image to vision model. |
| Recorded video | ffmpeg + scene detection → keyframes (deduplicated) → each frame through image redactor; audio → local Whisper transcript → text masking. Vision model receives redacted frames + masked transcript, never the video file. |
| Live screen share | Periodic frame capture (e.g., on scene change or every N seconds) → image redactor → vision model. |
| Live voice | Local streaming STT → L1–L3 masking on transcript chunks → orchestrator. Agent replies rehydrated locally → local TTS. |
| Strict mode (optional) | Local vision-language model describes the image/frame in text → mask → cloud LLM receives description only (no pixels leave). |

### 4.5 Tool boundary rule

Agent-facing tools **only return masked views**. Raw data is reachable only by the privacy layer and rehydrator:
- `get_evidence_excerpt(id, query)` → masked excerpt
- `get_image(id)` → redacted image
- Tool arguments containing tokens (e.g., `[PERSON_007]`) are resolved locally inside the tool, never exposed upstream.

### 4.6 Egress guard (fail closed)
- Single outbound path for all cloud model calls (the model gateway sits behind it).
- Final re-scan of every outbound payload with L1–L3 detectors (+ vault lookup: does any real value from the Pseudonym Vault appear?). **Any hit blocks the call** and re-routes the text through masking.
- Network-level egress allowlist: only the configured LLM endpoints are reachable, and only from the gateway.
- Every outbound payload is logged (masked) in `EgressLog` → included in the bundle so the customer can see exactly what left.
- Optional human preview: user can approve what is sent for specific evidence.

### 4.7 Rehydration
- Model responses contain tokens; the local rehydrator substitutes real values for the UI and final reports.
- Reports are generated with tokens first, rehydrated last, then exported.

### 4.8 Privacy evals
- Seeded-PII test corpus (documents, screenshots, transcripts with known sensitive values) → measure **recall** (leaks are the critical metric) and over-masking (which degrades audit quality).
- Run on every change to detectors, local models, or prompts.
- Track residual risk honestly: masking reduces exposure; it is not a mathematical guarantee — hence the egress guard, logs, and strict mode.

---

## 5. Memory Architecture

**Core principle: the LLM context is a workspace, not storage.** Everything lives in memory stores inside the sandbox; each turn receives a small, purpose-built, **masked** context.

### Memory layers

| Layer | Contents | Storage | Form |
|---|---|---|---|
| 1. Working memory | Current turns, current requirement, pending questions | In-context, rolling window | Masked |
| 2. Audit state | Programme, plans, requirement matrix, findings, corrective actions | PostgreSQL | Masked (tokens) |
| 3. Evidence vault | Originals + raw extracts + masked extracts, metadata, hashes | Local disk + DB + vectors | Raw + masked |
| 4. Episodic memory | Session summaries, open questions | DB + vectors | Masked |
| 5. Organizational knowledge | Scope, sites, departments, people/roles, systems, risk register, policies | DB | Raw + token mapping |
| 6. Standards knowledge | Framework packs, guidance, playbooks | DB + vectors | Not sensitive |
| 7. Pseudonym vault | Token ↔ real value | DB, encrypted | Raw (local only) |

- **Prefer structured queries over vector search** — "untested requirements" or "open NCs for IT" are SQL; vectors only for fuzzy recall.
- **Embeddings are computed locally** (open-source embedding model), so embedding raw text is safe — vectors never leave the sandbox.

### Memory agents

**Memory Writer** (after every turn / evidence upload)
- Extracts atomic facts with provenance: *"Backup restore tested quarterly — source: interview with [PERSON_007 · IT Manager], 2026-11-12, turn 34"*
- Updates structured state (status, evidence ↔ requirement links)
- Detects contradictions with existing memory and flags them
- Writes session summaries at session end
- Can run on the **local LLM** (cheaper, and sees raw text if useful) or the cloud LLM on masked text — routed by the gateway

**Memory Retriever** (before each orchestrator turn, and on demand)
- Input: current goal (e.g., "assessing A.8.13 Backup")
- Queries structured state, prior findings, related evidence, past interviews
- Returns a compact masked briefing (~1–3k tokens) with citations
- On demand: `recall("what did IT say about backups?")`
- Good candidate for the **local LLM** (retrieval + summarization is routine work)

**Orchestrator** never loads full documents; it drills down via `get_evidence_excerpt(evidence_id, query)` (masked).

### Per-turn context assembly

```
[System: role, audit method, active framework(s), masking conventions]
[Audit plan snapshot: current requirement, coverage %, next 3 items]
[Retriever briefing: relevant facts, prior findings, evidence refs]
[Org profile essentials: scope, interviewee role (pseudonymized)]
[Last N turns + rolling summary of earlier session]
[New user message / evidence analysis result — masked]
```

### Memory hygiene
- Provenance on every fact (source, date, who)
- Fact status: `claimed` → `evidenced` → `verified`
- Temporal validity (superseded policies, stale facts)
- Human-viewable and editable (rehydrated in UI), with change log

---

## 6. Agent Architecture

```
┌──────────────────────────────────────────────────────────────────┐
│  Vue 3 client (chat, uploads, live call, review UI)              │
└───────────────┬──────────────────────────────┬───────────────────┘
                │ REST / WebSocket             │ WebRTC
┌───────────────▼──────────────┐   ┌───────────▼───────────────────┐
│  Session API (FastAPI)       │   │  Realtime Media (LiveKit,     │
│                              │   │  self-hosted): local STT/TTS, │
└───────────────┬──────────────┘   │  frame sampling               │
                │                  └───────────┬───────────────────┘
┌───────────────▼──────────────────────────────▼───────────────────┐
│  Intake & Extraction workers  →  PRIVACY LAYER  →  Evidence Vault│
└───────────────────────────────────┬──────────────────────────────┘
                                    │ masked
┌───────────────────────────────────▼──────────────────────────────┐
│                    Agent Runtime                                 │
│  Orchestrator (Lead Auditor)                                     │
│   ├─ Memory Retriever     ├─ Evidence Analysts (per type)        │
│   ├─ Memory Writer        ├─ Standards Expert                    │
│   ├─ Finding Verifier     └─ Report Writer                       │
└──────┬───────────────────────────────────┬───────────────────────┘
       │                                   │
┌──────▼──────────────┐         ┌──────────▼───────────┐
│ Model Gateway       │         │ Memory & Data        │
│  ├ local models     │         │ Postgres + pgvector  │
│  └ EGRESS GUARD ────┼──► cloud│ local disk, vault    │
└─────────────────────┘   LLMs  └──────────────────────┘
```

### Agent roles and model routing

| Agent | Responsibility | Default model |
|---|---|---|
| Orchestrator | Runs interview, picks next question, updates plan | **Cloud** (strong reasoning), masked input |
| Evidence Analysts | Analyze a document / image / video | **Cloud** text or vision model, masked/redacted input |
| Finding Verifier | Checks each finding is supported by cited evidence | **Cloud** (ideally a different model than orchestrator) |
| Report Writer | Reports, NC registers, management review inputs | **Cloud**, then local rehydration |
| Standards Expert | Explains requirements | Cloud or local (standards text is not sensitive) |
| Memory Retriever | Builds per-turn briefing | **Local** |
| Memory Writer | Fact extraction, linking, contradictions | **Local** (or cloud on masked text) |
| Privacy Masker (L4) | Contextual PII detection | **Local only** |
| Image describer (strict mode) | Text descriptions of images/frames | **Local only** (local VLM) |

### Tool catalogue

| Category | Tools |
|---|---|
| Knowledge | `search_framework`, `get_requirement`, `get_evidence_guidance`, `get_cross_mappings` |
| Audit state | `create_audit_plan`, `update_item_status`, `get_coverage_gaps`, `log_finding`, `get_session_history` |
| Memory | `recall`, `write_fact`, `flag_contradiction`, `get_org_profile` |
| Evidence intake | `ingest_document`, `ocr_image`, `extract_video_frames`, `transcribe_audio`, `parse_spreadsheet`, `store_evidence` |
| Privacy | `mask_text`, `redact_image`, `register_sensitive_term`, `rehydrate`, `scan_egress_payload`, `preview_outbound` |
| Evidence analysis | `get_evidence_excerpt`, `get_redacted_image`, `compare_documents`, `check_document_metadata`, `extract_dates_and_approvals`, `cross_reference_evidence` |
| Live interaction | `start_call`, `capture_screen_frame`, `request_sample` |
| Output | `generate_report`, `export_nc_register`, `create_corrective_action`, `generate_management_review_input` |
| Human-in-the-loop | `request_auditor_confirmation`, `flag_for_review` |

---

## 7. Tech Stack (open source first)

Only paid components: **cloud LLM API(s)** and **vision-capable model API(s)**. Everything below is open source and self-hosted inside the sandbox.

| Layer | Choice | License notes |
|---|---|---|
| Backend + agents | **Python** + FastAPI | MIT |
| Frontend | **Vue 3 + TypeScript** (Vite), Pinia, PrimeVue | MIT |
| Agent framework | **Pydantic AI** or **LangGraph** (behind our own interfaces) | MIT |
| Model gateway | **LiteLLM** (library) behind our `ModelGateway` + Egress Guard | MIT (core) |
| Local LLM serving | **llama.cpp server** / **Ollama** (CPU or small GPU), **vLLM** (GPU, higher throughput) | MIT / MIT / Apache-2.0 |
| Local models (examples — choose via evals) | Small instruct LLM (~4–14B) for masking + memory; optional small VLM for strict mode; embedding model (e.g., bge-m3 / nomic-embed class) | Prefer **Apache-2.0 / MIT** licensed weights; check custom licenses (some model families have usage restrictions) |
| PII detection | **Microsoft Presidio** (analyzer, anonymizer, image redactor), **GLiNER** PII models, spaCy | MIT / Apache-2.0 / MIT |
| Secret detection | `detect-secrets`, gitleaks rule patterns | Apache-2.0 / MIT |
| Fuzzy matching | rapidfuzz | MIT |
| OCR | **PaddleOCR** or **docTR**, Tesseract fallback | Apache-2.0 |
| Face / barcode detection | OpenCV (YuNet face detector), pyzbar / zxing-cpp | Apache-2.0 / MIT |
| Document parsing | **Docling**, pypdfium2, python-docx, openpyxl | MIT / Apache-2.0·BSD / MIT / MIT — ⚠ avoid PyMuPDF (AGPL) unless licensed commercially |
| Speech-to-text | **faster-whisper** (+ Silero VAD) | MIT |
| Text-to-speech | **Piper** or **Kokoro** | MIT / Apache-2.0 |
| Video | **ffmpeg**, **PySceneDetect** | LGPL (use LGPL build) / BSD |
| Realtime media | **LiveKit server + agents** (self-hosted) | Apache-2.0 |
| Database | **PostgreSQL + pgvector** | PostgreSQL / PostgreSQL |
| File storage | Local disk in sandbox (encrypted volume) | — (no MinIO needed) |
| Jobs / queue | **Dramatiq** or **arq** with **Valkey**, or in-process asyncio for MVP | LGPL / MIT / BSD |
| Encryption | `cryptography` (Fernet/AES-GCM) for vault & volume | Apache-2.0/BSD |
| Observability | **OpenTelemetry** → traces written to session bundle; **Langfuse** self-hosted in dev/eval environment | Apache-2.0 / MIT (core) |
| Auth / users | **Custom in-house solution** (out of scope here) | — |

---

## 8. Phased Roadmap (agent only)

### Phase 0 — Foundations (4–6 weeks)
- Domain model + DB schema
- Framework pack format, loader, one pilot pack
- Model gateway: local + cloud routing, capability-based
- **Privacy layer v1**: L1–L3 text detectors, pseudonym vault, rehydrator, egress guard (fail closed), egress log
- Local model serving (llama.cpp/Ollama) + embedding model
- Eval harness skeleton incl. **privacy leak test corpus**

### Phase 1 — Core MVP: text + documents (8–10 weeks)
- Org onboarding incl. sensitive-term dictionary
- Audit plan generation
- Chat interview sessions (Vue)
- Document upload → local extraction → masking → Evidence Analyst → facts
- L4 local-LLM masking pass
- Memory Writer / Retriever (local) + context assembly
- Findings with citations + Finding Verifier + human confirm/reject
- Report + NC register export (rehydrated)

### Phase 2 — Rich evidence + continuity (6–8 weeks)
- Image redaction pipeline (OCR boxes, faces, barcodes) → cloud vision
- Recorded video: keyframes + redaction + local transcription
- Spreadsheets
- Audit bundle import (continuity across sandboxed sessions)
- Corrective action lifecycle + effectiveness verification
- Second framework pack + cross-mappings
- Strict mode (local VLM descriptions, no pixels leave)

### Phase 3 — Live interaction (6–8 weeks)
- Self-hosted LiveKit voice: local STT → streaming L1–L3 masking → orchestrator → rehydrate → local TTS
- Live screen share: frame capture → redaction → vision model
- Async L4 pass on call transcripts; post-call summary

### Phase 4 — Insight
- Trend analysis + management review inputs
- Integrated Management System audits
- Framework pack authoring tool
- (Later) read-only system connectors — also routed through the privacy layer

### Cross-cutting
Privacy evals on every change, audit-quality evals, cost monitoring, auditor corrections → eval cases.

---

## 9. Evaluation Strategy
- **Golden audit scenarios** — synthetic orgs with seeded gaps; measure detection rate, false findings, citation correctness.
- **Privacy evals** — seeded PII/secrets in text, images, video, audio; leak recall is a release gate. Also measure over-masking impact on audit quality.
- **Component evals** — fact extraction, retrieval recall, evidence→requirement mapping.
- **Model comparison** — run the suites on any candidate cloud or local model before switching.
- **Human feedback** — auditor confirm/reject rate on proposed findings.

---

## 10. Cost Model

### Paid
| Item | Driver | How to reduce |
|---|---|---|
| Cloud LLM (reasoning) | Tokens: orchestrator, verifier, report writer | Compact briefings, prompt caching, route routine work to local models |
| Cloud vision model | Images/frames analyzed | Scene detection + dedup of frames, downscale, only send frames relevant to the current requirement |

### No license/service cost (open source), but still infrastructure
| Item | Note |
|---|---|
| Sandbox compute (CPU/RAM) | Per audit session; dynamic specs |
| GPU (optional) | Local LLM / Whisper / OCR are much faster on GPU. Small quantized models run on CPU for batch masking, but **live calls and video are where a GPU pays off** → attach GPU only to sessions that need it |
| Disk | Evidence + extracts during the session; destroyed afterwards |
| Bandwidth | Uploads, live calls, bundle delivery |

---

## 11. Key Risks & Mitigations

| Risk | Mitigation |
|---|---|
| Sensitive data reaching cloud LLM | 4-tier masking, image redaction, tool boundary rule, fail-closed egress guard, network allowlist, egress log, strict mode |
| Masking misses (false negatives) | Privacy eval corpus as release gate, org dictionary, local LLM pass, vault-lookup on egress |
| Over-masking hurts audit quality | Typed, consistent pseudonyms preserving roles/dates; per-category policy; measure in evals |
| Hallucinated findings | Mandatory citations + Finding Verifier + human confirmation |
| Live-call latency from masking | Fast tiers (L1–L3) inline, L4 async; local STT on GPU |
| Local model quality / speed | Choose via evals; scale sandbox specs dynamically |
| Open-source license traps | Avoid AGPL deps (e.g., PyMuPDF) or license them; prefer Apache/MIT model weights |
| Standards copyright | Organizations supply licensed text |
| Model drift / provider changes | Model gateway + eval suites |

---

## 12. Out of Scope for Now (big picture, noted)
- **Scheduling app** — schedules audits, provisions the sandbox.
- **Sandboxed ephemeral instances** — a new instance per audit session with dynamic specs; all data lives inside; instance destroyed at session end.
- **Audit bundle** — at session end, everything (DB export, evidence, reports, egress log, encrypted pseudonym vault, traces) is packaged and delivered to the customer. Continuity for the next audit = customer's bundle imported into the new sandbox. The agent should be designed around this from day one: **bundle import/export is the agent's persistence boundary**.
- **User management** — custom in-house solution.

---

## 13. Open Questions
1. Vision: are redacted images acceptable to send to a cloud vision model by default, with strict mode (local VLM, no pixels leave) as opt-in — or the reverse?
2. Will sandbox instances have GPU available (at least for live call / video sessions)?
3. Default masking policy per category — which categories must always be masked vs. kept?
4. Pilot framework for Phase 0/1?
5. Who runs sessions — internal auditors with agent assistance, or the agent interviewing staff directly (or both)?
