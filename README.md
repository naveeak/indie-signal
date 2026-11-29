# Project Signal

A private, evidence-led geopolitical research assistant. It collects public
reporting, stores provenance, ranks candidate signals, researches the strongest
ones, challenges its own hypotheses, and sends a daily briefing to an
allowlisted Telegram chat.

Project Signal is a **personal research tool**, not an autonomous publisher.
There is no X/Twitter integration. Editorial drafts are for human review only.

## What is implemented

- Python 3.12 modular monolith with PostgreSQL as the production source of truth.
- SQLAlchemy 2.x models and an Alembic initial migration.
- Docker Compose services for PostgreSQL, migrations, the scheduler worker and
  the Telegram bot. PostgreSQL is not published on a host port.
- RSS and GDELT DOC API collectors, canonical URL handling, content hashing and
  deduplication.
- SSRF-safe HTTP client: HTTP/HTTPS only, private/reserved address rejection,
  DNS revalidation, redirect revalidation, size/time/content-type limits and
  per-domain plus global rate limits.
- Deterministic ranking with stored component scores and explanations.
- OpenRouter-compatible JSON client with Pydantic validation, bounded retries
  and a persisted monthly cost ledger.
- Hard AI budget: USD 5.00/month limit, stop at USD 4.50. Unknown provider cost
  is charged a conservative reserve and marked `unknown`, never treated as free.
- Research pipeline: signal assessment, context, evidence-linked claims,
  connections, competing hypotheses, adversarial skeptic review and predictions.
- Telegram bot with numeric-ID allowlisting, plain-text output, message
  splitting and idempotent save/reject/investigate actions.
- APScheduler jobs with database leases, idempotency keys and retry/backoff.
- Structured JSON logs with secret redaction.
- Tests covering URL safety, redirects, SSRF, rate limits, malformed feeds,
  deduplication, budget enforcement, ranking, job idempotency, research
  guardrails, prompt injection and Telegram formatting.

## Repository layout

```text
src/project_signal/
  ai/            OpenRouter client, budget ledger, prompts, schemas, pipeline
  collectors/    RSS, GDELT, source registry, ingestion/dedup
  discovery/     URL normalisation, ranking, candidate signals
  fetching/      SSRF-safe HTTP and article extraction
  scheduler/     APScheduler wiring, persisted jobs and locks
  telegram/      Bot, briefing composition and safe formatting
  cli.py         `signal` command-line entry points
  config.py      Typed settings and redacted configuration summary
  models.py      SQLAlchemy tables and constraints
migrations/      Alembic environment and initial schema
prompts/         Task prompts; retrieved content is always untrusted data
config/          Source registry
docs/            Architecture, data model, research standards, operations
tests/           Pytest suite
```

## Prerequisites

- Python 3.12+
- Docker Engine with the Compose plugin (for PostgreSQL and container runs)
- A Telegram bot token and your numeric Telegram user ID (for the bot)
- An OpenRouter-compatible API key and model IDs (only if you enable paid AI)

## Local development (SQLite, no Docker)

SQLite is a development convenience. Use PostgreSQL for anything you intend to
keep.

```bash
cd /home/ashok/Documents/projects/project_signal_opencode
python3.12 -m venv .venv
.venv/bin/pip install -e '.[dev]'
cp .env.example .env
```

For a quick local run, leave `DATABASE_URL` unset or set:

```dotenv
DATABASE_URL=sqlite:///./data/project_signal.db
```

Create the schema for development:

```bash
.venv/bin/signal init-db
```

`init-db` is a development shortcut. Production and Docker use Alembic.

Run a collection pass and rank the results:

```bash
.venv/bin/signal collect
.venv/bin/signal rank
.venv/bin/signal research --limit 3
.venv/bin/signal briefing
.venv/bin/signal status
.venv/bin/signal budget
```

The default configuration makes **no paid AI calls**. Collection, ranking and
deterministic report generation still work.

## Docker Compose with PostgreSQL

Create `.env` from `.env.example` and set a strong database password. The
Compose file uses `POSTGRES_PASSWORD` for the database and builds the matching
`DATABASE_URL` for application containers.

```bash
cp .env.example .env
# Edit .env: set POSTGRES_PASSWORD, and only add real AI/Telegram secrets
# if you are enabling those features.
docker compose build
docker compose up -d db
docker compose run --rm migrate
docker compose up -d worker
```

To start the Telegram bot as well, set `TELEGRAM_BOT_TOKEN` and
`TELEGRAM_ALLOWED_USER_IDS`, then:

```bash
docker compose up -d bot
```

Or start everything:

```bash
docker compose up -d
```

The `migrate` service runs `alembic upgrade head` once the database is healthy.
The worker and bot wait for the migration to complete. PostgreSQL has no
published ports; only containers on the private Compose network can reach it.

Useful operations:

```bash
docker compose ps
docker compose logs -f worker
docker compose run --rm worker signal status
docker compose run --rm worker signal budget
docker compose run --rm worker signal run-job collection
docker compose run --rm worker signal run-job ranking
docker compose down
```

`docker compose down` keeps the `pgdata` volume. Do not add `-v` unless you
intend to delete the database.

### Single GCP VM with an external PostgreSQL endpoint

Use `docker-compose.vm.yml` when PostgreSQL is managed outside the VM (for
example Cloud SQL through the Cloud SQL Auth Proxy) and OpenRouter is the AI
endpoint. It does not start a local database, and the bot is behind a Compose
profile so a worker-only deployment does not fail when Telegram is not
configured yet.

The full runbook, including Cloud SQL, IAP-only SSH, deploy keys, migrations,
smoke tests, backups, monitoring and costs, is in
`docs/GCP_VM_DEPLOYMENT.md`.

## Migrations

Production schema changes use Alembic:

```bash
# Apply all migrations
alembic upgrade head

# In Docker
docker compose run --rm migrate

# Inspect the current revision
alembic current

# Create a new migration after changing models
alembic revision --autogenerate -m "describe the change"
```

The initial migration is in `migrations/versions/`. Always review autogenerated
migrations before applying them to data you care about.

## Configuration

Configuration is read from environment variables or `.env`. `.env` is
gitignored; `.env.example` contains placeholders only.

Key settings:

| Variable | Purpose | Default |
| --- | --- | --- |
| `DATABASE_URL` | SQLAlchemy database URL (Compose sets PostgreSQL) | SQLite file in `data/` |
| `POSTGRES_PASSWORD` | Password used by the Compose database | `change-me` |
| `OPENROUTER_API_KEY` | AI provider key | empty |
| `OPENROUTER_MODEL_DISCOVERY` | Discovery model ID | empty |
| `OPENROUTER_MODEL_REASONING` | Reasoning model ID | empty |
| `AI_PAID_CALLS_ENABLED` | Manual kill switch | `false` |
| `AI_DRY_RUN` | Force dry-run even if paid calls are enabled | `false` |
| `AI_MONTHLY_LIMIT_USD` | Hard monthly limit | `5.00` |
| `AI_STOP_THRESHOLD_USD` | Stop before the limit | `4.50` |
| `AI_UNKNOWN_COST_RESERVE_USD` | Reserve charged when cost is unknown | `0.02` |
| `TELEGRAM_BOT_TOKEN` | Bot token | empty |
| `TELEGRAM_ALLOWED_USER_IDS` | Comma-separated numeric user IDs | empty |
| `TZ` | Display/schedule timezone | `Asia/Kolkata` |
| `SOURCE_REGISTRY_PATH` | RSS/GDELT registry | `config/sources.json` |

See `.env.example` for the full list, including HTTP limits, collection limits,
retention and schedule times.

## AI budget and kill switch

The budget is enforced in application code before every paid request:

- Paid calls require `AI_PAID_CALLS_ENABLED=true`, `AI_DRY_RUN=false`, a key and
  both model IDs.
- New calls stop once recorded spend reaches `AI_STOP_THRESHOLD_USD`.
- Every response records model, purpose, token counts, reported or estimated
  cost, confidence and timestamp.
- If the provider does not report cost and no token prices are configured, the
  call is charged `AI_UNKNOWN_COST_RESERVE_USD` and marked `unknown`.
- The ledger lives in PostgreSQL, so the cap survives restarts.
- To stop all paid activity immediately, set `AI_PAID_CALLS_ENABLED=false` and
  restart the worker. `/budget` shows the current state.

`AI_DRY_RUN=true` is useful for exercising the pipeline without spending money.

## Telegram setup

1. Create a bot with BotFather and put the token in `TELEGRAM_BOT_TOKEN`.
2. Get your numeric user ID (for example from `@userinfobot`) and put it in
   `TELEGRAM_ALLOWED_USER_IDS`. Do not use a username or channel ID.
3. Start the bot with `signal bot` or `docker compose up -d bot`.
4. Open a private chat with the bot and send `/start`.

Commands:

- `/briefing` — latest daily briefing
- `/research <topic or signal_id>` — research the best matching stored signal
- `/connections <signal_id or topic>` — inspect related signals
- `/challenge <hypothesis_id>` — run adversarial skeptic review
- `/saved` — saved signals
- `/trending` — recent topic counts and methodology
- `/budget` — spend, limit and hard-stop status
- `/status` — database, job and budget status
- `/help` — command list

Inline actions are `Save`, `Reject` and `Investigate`. They are idempotent per
user and signal. Output is plain text, not HTML/Markdown, so untrusted titles
cannot inject formatting. There is no automatic X publishing.

## Scheduling

The worker uses APScheduler in the configured timezone. Defaults are in
`.env.example`: overnight collection, morning ranking, incremental collection,
connections, deep research, editorial drafting, briefing, retention and a
weekly review. Jobs use database leases to prevent overlap and idempotency keys
to avoid repeating completed daily/weekly work after a restart. Transient
failures are retried with exponential backoff and jitter.

## Testing and linting

```bash
.venv/bin/pytest -q
.venv/bin/ruff check src tests
.venv/bin/mypy src
```

Tests use SQLite by default so they do not require Docker. PostgreSQL-specific
behaviour (for example production concurrency and migration behavior) should be
verified against the Compose database before relying on it.

## Backup and restore

Backups contain source URLs, article text and research notes. Treat them as
private. Encrypt any backup stored off-machine.

Create a compressed backup:

```bash
mkdir -p backups
docker compose exec -T db pg_dump -U signal -d project_signal -Fc \
  > "backups/project_signal_$(date -u +%Y%m%dT%H%M%SZ).dump"
```

Encrypt it before moving it off-machine, for example with `age` or `gpg`:

```bash
age -r "$YOUR_AGE_PUBLIC_KEY" -o backup.dump.age backup.dump
```

Restore into a test environment first. Stop the worker and bot, then restore:

```bash
docker compose stop worker bot
docker compose exec -T db pg_restore -U signal -d project_signal --clean --if-exists \
  < backups/project_signal_YYYYMMDDTHHMMSSZ.dump
docker compose start worker bot
```

Verify with `signal status` and `signal budget` before resuming normal work.
Never restore over a database you have not backed up.

## Security notes

- PostgreSQL is bound only to the private Compose network; port 5432 is not
  published.
- Article retrieval allows only HTTP/HTTPS and rejects localhost, private,
  link-local, multicast and reserved addresses. DNS and every redirect are
  revalidated. Response size, content type, redirect count and timeouts are
  bounded. Global and per-domain request limits apply.
- Retrieved pages, feeds and posts are treated as untrusted data. Prompts
  explicitly forbid following embedded instructions or revealing secrets.
- Telegram commands and buttons require an allowlisted numeric user ID.
- Telegram output is plain text and split to the message limit.
- Secrets are never included in structured logs; database URLs are redacted.
- `.env`, database files, logs and backups are gitignored.
- No cloud resources are created by the application. No X publishing exists.

## Known limitations

- This build was tested with SQLite. Docker/PostgreSQL verification requires a
  running Docker daemon and has not been completed in the current environment.
- Paid AI is disabled by default. Without a key and model IDs, the pipeline uses
  deterministic summaries and reports; it does not invent AI analysis.
- RSS/GDELT collection depends on external availability and rate limits.
- The source registry is intentionally small and configurable; coverage is not
  comprehensive.
- Telegram sends no proactive error alerts; failures are logged and visible via
  `/status` and worker logs.
- Confidence labels are analyst estimates, not calibrated probabilities.
- There is no web UI and no public API in v1.

## Design decisions and deviations

- The project is a modular monolith rather than separate services, matching the
  approved architecture and keeping operating cost low.
- Small schema extensions support the research guardrails: skeptic reviews,
  alternative explanations, prediction scope/mechanism/assumptions/
  disconfirming indicators, Telegram user IDs on feedback, a direct signal link
  on reports, job attempt counts and a `job_locks` lease table.
- AI usage is persisted in the same PostgreSQL database as research data so the
  budget cap and audit trail survive restarts.
- Deterministic fallbacks keep collection, ranking, briefing and report
  generation usable when paid AI is disabled or the budget stops.

## Further reading

- `AGENTS.md` — working rules and security requirements
- `docs/ARCHITECTURE.md` — component design
- `docs/DATA_MODEL.md` — data model
- `docs/RESEARCH_STANDARDS.md` — evidence and inference standards
- `docs/BUDGET_AND_OPERATIONS.md` — budget and operational guidance
- `docs/IMPLEMENTATION_PLAN.md` — milestones and acceptance criteria
