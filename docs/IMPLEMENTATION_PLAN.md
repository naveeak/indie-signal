# Implementation Plan and Acceptance Criteria

Build in milestones. Do not implement the entire roadmap in one pass.

## Milestone 0 --- Repository and environment inspection

Tasks: - Inspect existing repository and report files, runtime, Docker
availability and current deployment state. - Do not print secrets or
full environment variables. - Confirm Python version and available
memory/disk without making system changes. - Create a concise
implementation plan based on what exists.

Acceptance: - A written inventory and risk list. - No cloud resources
created or modified. - No secrets exposed.

## Milestone 1 --- Foundation and ingestion

Implement: - Python package structure and configuration validation. -
Docker Compose for PostgreSQL and application worker. - SQLAlchemy
models and Alembic initial migration. - RSS collector. - GDELT DOC API
collector behind an adapter. - Canonical URL normalisation and
content-hash deduplication. - Safe HTTP client with timeouts, size
limits, redirect checks and SSRF protection. - Structured logs with
redaction. - `.env.example`, `.gitignore`, README and tests.

Acceptance: - `docker compose up` starts the database and worker
locally. - Migrations apply cleanly. - A test RSS feed can be
ingested. - GDELT search results can be ingested without exceeding
configured request limits. - Re-running ingestion does not create
duplicate source records. - Every stored document has source URL,
publisher if known, published_at if known, retrieved_at, content hash
and extraction status. - Tests cover URL validation, redirects,
deduplication, timeouts and malformed feeds. - No AI calls required yet.

## Milestone 2 --- AI extraction and signal ranking

Implement: - OpenRouter client with model IDs configured in
environment. - Structured output validation using Pydantic. - Signal
extraction: event, actors, topic, significance, novelty, evidence
quality and explanation. - Deterministic ranking and candidate
shortlist. - Cost ledger and monthly hard-stop.

Acceptance: - Invalid model JSON is safely rejected/retried a limited
number of times. - Provider errors and rate limits are handled. - Every
model request records model, token usage, returned cost if available and
timestamp. - Stop new paid calls at USD \$4.50 monthly application
spend. - If cost cannot be determined, do not silently treat it as
free. - A dry-run mode makes no paid calls.

## Milestone 3 --- Context and evidence research

Implement: - Related-signal retrieval from the prior 30--90 days. -
Context timeline. - Evidence records with supporting/contradicting
classification. - Primary-source preference and source quality
metadata. - Research report generation.

Acceptance: - Each factual claim in a report has one or more source
references. - Publication and retrieval dates are distinct. -
Unsupported claims are labelled or removed. - The report includes
missing information and limitations.

## Milestone 4 --- Connections, hypotheses and skeptic

Implement: - Candidate connection discovery. - Competing hypotheses. -
Explicit alternative explanations. - Adversarial skeptic review. -
Falsification tests. - Prediction records with measurable outcomes and
review dates.

Acceptance: - No connection is stored without an explanation and
evidence references. - Shared entities or timing alone are not accepted
as proof of coordination. - Skeptic can reject a hypothesis. - Rejected
hypotheses cannot be turned into confident editorial claims. -
Predictions can be reviewed later against actual outcomes.

## Milestone 5 --- Editorial and Telegram

Implement: - Telegram bot with allowlisted user IDs. - `/briefing`,
`/research`, `/connections`, `/challenge`, `/saved`, `/budget`,
`/status`, `/help`. - Daily digest and inline actions: save, reject,
investigate further. - Three editorial styles per approved research
report. - Feedback persistence.

Acceptance: - Only allowlisted user IDs can interact. - Telegram output
is safely escaped and split to fit message limits. - Every candidate
includes source links and uncertainty. - No automatic X publishing
exists. - Button actions are idempotent.

## Milestone 6 --- Scheduling and operational hardening

Implement: - Configurable IST schedule. - Job locks / no overlapping
runs. - Retries with exponential backoff and jitter. - Health status and
Telegram error alerts. - Database backup and restore instructions. -
Usage dashboard through `/budget`. - Prompt-injection and SSRF test
cases.

Acceptance: - Restarting the worker does not duplicate completed jobs. -
Failed jobs can be retried safely. - Monthly cost cap works across
restarts. - Backup can be restored in a test environment. - No secrets
appear in logs.

## Initial operational targets

These are targets, not guarantees: - 100--300 candidate articles/day,
depending on source availability and rate limits. - 5--10 shortlisted
signals/day. - 2--3 deep investigations/day, subject to the \$5
budget. - At least 3 useful post candidates/week. - Zero accepted
factual claims without traceable evidence. - Human approval for all
public posting.

## Release gates

Do not move to the next milestone until: 1. The current milestone's
tests pass. 2. The acceptance criteria are checked off. 3. The user
receives a concise summary of changes and limitations. 4. The user
explicitly asks to continue or approves the next milestone.
