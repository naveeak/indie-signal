# Budget, Operations and Deployment

## AI budget

Hard monthly AI spend limit: USD 5.00.

Application stop threshold: USD 4.50, leaving USD 0.50 for variance.

Suggested planning envelope (not a quote): - Signal
classification/extraction: \$0.50 - Deep research: \$2.50 - Skeptic
review: \$1.00 - Editorial and reserve: \$1.00

Enforce this in code, not only in prompts. Persist usage records across
restarts. Use provider-reported costs where available. If cost is
unknown, mark it unknown and apply a conservative configured estimate or
block paid calls. Add a manual disable switch.

Do not assume free models are always available, stable or suitable. Use
them as optional fallback. Cache outputs and keep paid calls for the top
few candidates.

## Infrastructure

Preferred: reuse the user's existing GCP VM after inspection.

Suggested target: - Ubuntu 24.04 LTS - 2 vCPU preferred - 2--4 GB RAM -
30 GB disk - no GPU

An e2-micro may be eligible for certain Google Cloud free-tier benefits
in selected US regions, but has limited memory and is not equivalent to
e2-small. Verify current pricing, region, disk, egress, logging and
other charges before deployment.

Do not create or resize cloud resources without explicit approval.

## Docker Compose

Expected services: - PostgreSQL with persistent named volume and health
check. - Worker process. - Telegram bot process, if separated from
worker. - Optional one-shot migration service.

PostgreSQL should not publish a public host port. Use a private Docker
network.

## Secrets

`.env.example` should contain placeholders only: - DATABASE_URL -
OPENROUTER_API_KEY - OPENROUTER_MODEL_DISCOVERY -
OPENROUTER_MODEL_REASONING - TELEGRAM_BOT_TOKEN -
TELEGRAM_ALLOWED_USER_IDS - AI_MONTHLY_LIMIT_USD=5.00 -
AI_STOP_THRESHOLD_USD=4.50 - TZ=Asia/Kolkata

Never commit `.env`.

## Operational requirements

-   Health checks and clear status reporting.
-   Database backups and tested restore instructions.
-   Structured logs with secret redaction.
-   Per-domain and global HTTP rate limits.
-   HTTP timeouts and response-size caps.
-   Retry transient failures with exponential backoff and jitter.
-   Persist job state and prevent overlapping jobs.
-   Idempotent Telegram actions.
-   Monitor disk usage and database growth.
-   Retain enough evidence to audit reports without storing unlimited
    article text.

## GCP deployment safety

Before deployment: 1. Inspect current VM and existing services. 2.
Estimate recurring costs. 3. Explain firewall and IAM changes. 4. Obtain
user approval for any cloud-side mutation. 5. Deploy with least
privilege. 6. Verify the bot and worker. 7. Confirm no public database
exposure. 8. Configure billing alerts in the user's GCP console; do not
claim an alert exists unless verified.
