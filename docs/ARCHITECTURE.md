# Architecture

## 1. Product behaviour

Project Signal is a private research assistant. It continuously collects
public information at a modest rate, identifies candidate developments,
and runs deeper analysis only on a small shortlist. It sends a daily
Telegram briefing. The user decides what to investigate, save, reject or
turn into a public post.

The system should optimise for **interesting, defensible observations**,
not maximum article volume or maximum post output.

## 2. High-level flow

``` text
Public sources
  ├── GDELT DOC API
  ├── Configured RSS feeds
  ├── Official government / central-bank / regulator sources
  ├── Think tanks and research institutions
  └── Public datasets and reports
          |
          v
Collectors -> URL/content normalisation -> SSRF-safe retrieval
          |
          v
PostgreSQL: sources, documents, entities, signals, evidence
          |
          v
Deterministic filtering / deduplication / topic classification
          |
          v
AI-assisted signal assessment
          |
          v
Context research -> connection discovery -> skeptic review
          |
          v
Editorial drafts + citations + confidence + counterarguments
          |
          v
Telegram briefing and human feedback
```

## 3. Design style

Use a **modular monolith** with clear module boundaries and one worker
process initially. Do not create separate microservices or multiple
always-running agents. "Agents" are specialised prompt-and-code stages
called by a deterministic orchestrator.

Potential modules:

-   `collectors`: GDELT, RSS, official-source feeds.
-   `fetching`: safe retrieval and article extraction.
-   `discovery`: normalisation, deduplication, candidate generation and
    ranking.
-   `research`: source expansion, context timelines and evidence
    extraction.
-   `analysis`: connections, hypotheses, skeptic review and predictions.
-   `editorial`: candidate posts and quality gate.
-   `telegram`: private bot interface.
-   `database`: models, repositories and migrations.
-   `budget`: token/cost ledger and hard-stop logic.
-   `scheduler`: persisted jobs, leases and run history.

## 4. Technology

-   Python 3.12+
-   PostgreSQL
-   SQLAlchemy 2.x and Alembic
-   `httpx`
-   `feedparser`
-   `trafilatura`
-   `python-telegram-bot`
-   OpenRouter-compatible model API
-   Docker Compose
-   APScheduler or a simple database-backed scheduler

Use FastAPI only if an HTTP endpoint is needed later. Telegram long
polling is sufficient for v1. A GPU is not required.

## 5. Source strategy

### Discovery layer

-   GDELT DOC API for broad news discovery.
-   Curated RSS feeds from reputable publishers.
-   Official press-release and publication feeds.
-   Research institution feeds.

### Verification layer

For each candidate, seek primary material relevant to the claim: -
Government policies and official statistics. - Central bank and
regulator publications. - Company filings and official investor
announcements. - Trade and customs statistics. - Parliamentary and court
documents. - Original research papers and institutional reports.

Search results and snippets are leads only. The agent must retrieve the
original page or document where lawful and technically permitted.

### Coverage taxonomy

-   International relations and diplomacy.
-   India and South Asia.
-   US, China, Russia and Europe.
-   Middle East and Africa.
-   Manufacturing and supply chains.
-   AI, semiconductors and technology policy.
-   Trade, sanctions and industrial policy.
-   Energy and critical minerals.
-   Finance, currencies and debt.
-   Defence and security.
-   Institutions, lobbying and political influence.

Use a configurable source registry. Do not hardcode the entire research
worldview into prompts.

## 6. Research pipeline

### Stage 1: Ingest

Fetch sources on a schedule with domain-specific rate limits. Persist
raw metadata and extraction status. Deduplicate by canonical URL and
content hash.

### Stage 2: Candidate signals

Use deterministic rules first: recency, source quality, duplicate count,
entity coverage and topic relevance. Use a low-cost model only for
classification and concise extraction.

### Stage 3: Context

Retrieve prior related signals and source documents from a 30--90 day
window. Build a dated timeline. Keep publication date separate from
retrieval date.

### Stage 4: Connection discovery

Find candidate relationships using shared entities, topic overlap,
chronology and explicit references. Ask the model to explain each
proposed link and identify missing evidence. Do not infer coordination
from correlation.

### Stage 5: Hypothesis generation

Generate multiple competing explanations: - conventional explanation; -
alternative explanation; - contrarian explanation.

Each must state supporting evidence, contradictory evidence,
assumptions, missing information and a falsification test.

### Stage 6: Skeptic review

Run a separate adversarial review. The skeptic may reject the hypothesis
or label it insufficiently supported. Do not let the writer override a
rejection.

### Stage 7: Prediction

Only produce predictions when there is a clear causal chain. Each
prediction needs: - measurable outcome; - time horizon; - assumptions; -
confidence; - review date; - what would invalidate it.

### Stage 8: Editorial

Generate analytical, contrarian and concise/provocative draft styles. Do
not add claims not present in the approved evidence set. Attach source
links separately.

### Stage 9: Telegram and feedback

Send a digest with source links, confidence, counterarguments and
actions. Record user feedback and use it to improve ranking, not to
distort factual conclusions.

## 7. Ranking

Use a transparent, configurable score. Suggested initial weights:

-   Significance: 25%
-   Novelty: 20%
-   Evidence quality: 25%
-   Strategic relevance: 15%
-   Connection potential: 10%
-   Underreported factor: 5%

These are prioritisation heuristics, not objective truth scores. Store
component scores and explanations. Never rank a weakly sourced
allegation highly merely because it is provocative.

## 8. Telegram commands

-   `/briefing` --- latest daily briefing.
-   `/research <topic>` --- create a research job.
-   `/connections <topic or signal_id>` --- inspect related signals.
-   `/challenge <hypothesis_id>` --- run skeptic review.
-   `/saved` --- saved signals.
-   `/trending` --- emerging topics, with methodology.
-   `/budget` --- monthly AI spend, remaining cap and unknown-cost
    warnings.
-   `/status` --- worker, database and last successful collection
    status.
-   `/help` --- command help.

Restrict every command to an allowlisted Telegram user ID. Long polling
is preferred for v1.

## 9. Scheduling

Suggested IST schedule, configurable: - 06:30 --- overnight
collection. - 07:30 --- morning signal ranking. - 12:30 --- incremental
collection. - 13:00 --- update signal relationships. - 18:00 --- deep
research on the best candidates. - 19:00 --- skeptic review and
editorial drafts. - 20:00 --- Telegram briefing. - Weekly --- one longer
investigation and prediction review.

Avoid overlapping jobs. Persist job status and use a database lease or
lock.

## 10. Deployment

Docker Compose with: - `db`: PostgreSQL, private network only. -
`worker`: collectors and research orchestration. - `bot`: Telegram
long-polling process (may be combined with worker initially if simpler).

Persist database data in a named volume. Add health checks, restart
policies, log rotation and backups. Do not expose PostgreSQL publicly.
No public web dashboard is required for v1.

## 11. Explicit exclusions

No automatic X publishing, no paid X API dependency, no scraping behind
access controls, no Kubernetes, Kafka, Spark, vector database or graph
database in v1.
