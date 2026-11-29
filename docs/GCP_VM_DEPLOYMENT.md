# Deploy Project Signal on a single GCP VM

This runbook deploys the worker and optional Telegram bot on one small Linux
VM, with PostgreSQL managed outside the VM (recommended: Cloud SQL through the
Cloud SQL Auth Proxy) and OpenRouter as the AI endpoint.

The VM only needs **outbound** internet access. Do not open PostgreSQL, HTTP or
the bot to inbound traffic. Telegram uses long polling, so no webhook or public
port is required.

## 0. Values used below

```bash
export PROJECT_ID="your-gcp-project"
export REGION="asia-south1"
export ZONE="asia-south1-a"
export VM="signal-vm"
export DB_INSTANCE="signal-db"
export REPO="git@github.com:naveeak/indie-signal.git"
export BUCKET="your-signal-backups-bucket"
```

Run the commands from a trusted workstation with `gcloud` authenticated, unless
a step says "on the VM".

## 1. Enable APIs and create a least-privilege service account

```bash
gcloud config set project "$PROJECT_ID"

gcloud services enable \
  compute.googleapis.com \
  sqladmin.googleapis.com \
  iap.googleapis.com

gcloud iam service-accounts create signal-vm \
  --display-name="Project Signal VM"

export VM_SA="signal-vm@${PROJECT_ID}.iam.gserviceaccount.com"

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${VM_SA}" \
  --role="roles/cloudsql.client"
```

If you later install the Cloud Ops Agent, also grant:

```bash
gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${VM_SA}" \
  --role="roles/logging.logWriter"

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="serviceAccount:${VM_SA}" \
  --role="roles/monitoring.metricWriter"
```

## 2. Create the VM

`e2-small` is a reasonable starting point for one worker plus a bot. Do not use
a machine smaller than 2 GB RAM unless you have measured it.

```bash
gcloud compute instances create "$VM" \
  --zone="$ZONE" \
  --machine-type=e2-small \
  --image-family=ubuntu-2404-lts-amd64 \
  --image-project=ubuntu-os-cloud \
  --boot-disk-size=30GB \
  --boot-disk-type=pd-balanced \
  --service-account="$VM_SA" \
  --scopes=https://www.googleapis.com/auth/cloud-platform \
  --tags=signal-vm \
  --metadata=enable-oslogin=TRUE
```

Allow SSH only through Identity-Aware Proxy, not the whole internet:

```bash
gcloud compute firewall-rules create allow-iap-ssh \
  --direction=INGRESS \
  --action=ALLOW \
  --rules=tcp:22 \
  --source-ranges=35.235.240.0/20 \
  --target-tags=signal-vm

gcloud projects add-iam-policy-binding "$PROJECT_ID" \
  --member="user:YOUR_GOOGLE_ACCOUNT_EMAIL" \
  --role="roles/iap.tunnelResourceAccessor"
```

Connect:

```bash
gcloud compute ssh "$VM" --zone="$ZONE" --tunnel-through-iap
```

Do **not** create firewall rules for 5432, 80, 443 or 8000. Project Signal has
no public web endpoint.

## 3. Install Docker on the VM

Run these on the VM:

```bash
sudo apt-get update
sudo apt-get install -y ca-certificates curl gnupg git

sudo install -m 0755 -d /etc/apt/keyrings
curl -fsSL https://download.docker.com/linux/ubuntu/gpg \
  | sudo gpg --dearmor -o /etc/apt/keyrings/docker.gpg
sudo chmod a+r /etc/apt/keyrings/docker.gpg

echo \
  "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.gpg] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "$VERSION_CODENAME") stable" \
  | sudo tee /etc/apt/sources.list.d/docker.list >/dev/null

sudo apt-get update
sudo apt-get install -y docker-ce docker-ce-cli containerd.io \
  docker-buildx-plugin docker-compose-plugin

sudo systemctl enable --now docker
sudo usermod -aG docker "$USER"
newgrp docker
docker compose version
```

## 4. Create Cloud SQL PostgreSQL

Skip this section if you already have a reachable PostgreSQL endpoint.

```bash
gcloud sql instances create "$DB_INSTANCE" \
  --database-version=POSTGRES_16 \
  --tier=db-f1-micro \
  --region="$REGION" \
  --storage-size=10GB \
  --storage-auto-increase \
  --backup-start-time=18:30
```

`db-f1-micro` is the cheapest shared-core option and is suitable for a personal
low-traffic instance. Use `db-g1-small` or larger if you see slow queries or
memory pressure.

Create the database and application user. Avoid putting the password in shell
history:

```bash
gcloud sql databases create project_signal --instance="$DB_INSTANCE"

read -rsp "Database password: " DB_PASSWORD; echo
gcloud sql users create signal \
  --instance="$DB_INSTANCE" \
  --password="$DB_PASSWORD"
unset DB_PASSWORD
```

Get the connection name:

```bash
gcloud sql instances describe "$DB_INSTANCE" \
  --format='value(connectionName)'
```

The value looks like `PROJECT_ID:REGION:INSTANCE_NAME`.

### Recommended: connect through the Cloud SQL Auth Proxy

The proxy uses the VM service account and the Cloud SQL Admin API. It avoids
authorizing the VM's IP address and avoids exposing PostgreSQL directly.

On the VM, create the shared Docker network first:

```bash
docker network create signal_vm 2>/dev/null || true
```

Start the proxy:

```bash
export CLOUDSQL_CONNECTION_NAME="PROJECT_ID:REGION:INSTANCE_NAME"

docker run -d \
  --name cloudsql-proxy \
  --restart unless-stopped \
  --network signal_vm \
  -p 127.0.0.1:5432:5432 \
  gcr.io/cloud-sql-connectors/cloud-sql-proxy:2.14.1 \
  "$CLOUDSQL_CONNECTION_NAME"
```

Check it:

```bash
docker logs cloudsql-proxy
```

Then use this in `.env`:

```dotenv
DATABASE_URL=postgresql+psycopg://signal:URL_ENCODED_PASSWORD@cloudsql-proxy:5432/project_signal
```

The host `cloudsql-proxy` works because the worker containers join the
`signal_vm` network. The `127.0.0.1:5432` mapping is only for local `psql` on
the VM.

### Alternative: direct endpoint

If your PostgreSQL endpoint is already reachable from the VM, set:

```dotenv
DATABASE_URL=postgresql+psycopg://signal:URL_ENCODED_PASSWORD@DB_HOST:5432/project_signal
```

For Cloud SQL public IP, prefer the Auth Proxy. If you must use a direct public
IP, authorize only the VM's external IP, require SSL, and do not open the
database to `0.0.0.0/0`.

## 5. Clone the repository on the VM

Create a read-only GitHub deploy key on the VM:

```bash
ssh-keygen -t ed25519 -C "signal-vm" -f ~/.ssh/id_ed25519 -N ""
cat ~/.ssh/id_ed25519.pub
```

Add the public key in GitHub: repository **Settings → Deploy keys → Add deploy
key**, with write access disabled.

Then:

```bash
ssh-keyscan github.com >> ~/.ssh/known_hosts
git clone "$REPO" ~/indie-signal
cd ~/indie-signal
```

If your repository is still empty, push the local commit first from your
workstation. This runbook assumes the repository contains
`docker-compose.vm.yml`.

## 6. Create `.env` on the VM

```bash
cd ~/indie-signal
cp .env.example .env
chmod 600 .env
nano .env
```

Set at least:

```dotenv
# External PostgreSQL. Use cloudsql-proxy for the Auth Proxy path.
DATABASE_URL=postgresql+psycopg://signal:URL_ENCODED_PASSWORD@cloudsql-proxy:5432/project_signal

# OpenRouter or an OpenRouter-compatible endpoint.
OPENROUTER_API_KEY=...
OPENROUTER_BASE_URL=https://openrouter.ai/api/v1
OPENROUTER_MODEL_DISCOVERY=...
OPENROUTER_MODEL_REASONING=...

# Start safe: no paid calls until the smoke test passes.
AI_PAID_CALLS_ENABLED=false
AI_DRY_RUN=true
AI_MONTHLY_LIMIT_USD=5.00
AI_STOP_THRESHOLD_USD=4.50

# Telegram is optional for the first smoke test.
TELEGRAM_BOT_TOKEN=
TELEGRAM_ALLOWED_USER_IDS=

TZ=Asia/Kolkata
LOG_LEVEL=INFO
```

Notes:

- URL-encode special characters in the database password. Alphanumeric
  passwords avoid this problem.
- `AI_PAID_CALLS_ENABLED=false` is the manual kill switch.
- `AI_DRY_RUN=true` exercises the pipeline without sending paid requests.
- The bot needs a BotFather token and your **numeric** Telegram user ID. A
  username is not accepted.

## 7. Build, migrate and smoke-test

```bash
cd ~/indie-signal

docker compose -f docker-compose.vm.yml config --quiet
docker compose -f docker-compose.vm.yml build
docker compose -f docker-compose.vm.yml run --rm migrate

docker compose -f docker-compose.vm.yml run --rm worker signal status
docker compose -f docker-compose.vm.yml run --rm worker signal budget
```

Expected: migration applies cleanly, `status` shows zero signals/documents, and
`budget` shows `$5.00` limit and `$0.00` spent.

Run one collection and ranking pass:

```bash
docker compose -f docker-compose.vm.yml run --rm worker signal run-job collection
docker compose -f docker-compose.vm.yml run --rm worker signal run-job ranking
docker compose -f docker-compose.vm.yml run --rm worker signal status
```

Print a briefing without sending it:

```bash
docker compose -f docker-compose.vm.yml run --rm worker signal briefing
```

## 8. Start the worker

```bash
docker compose -f docker-compose.vm.yml up -d worker
docker compose -f docker-compose.vm.yml logs -f worker
```

Look for `scheduler_started`. The worker runs the configured IST schedule and
uses database leases so jobs cannot overlap.

## 9. Start the Telegram bot (optional)

After setting `TELEGRAM_BOT_TOKEN` and `TELEGRAM_ALLOWED_USER_IDS` in `.env`:

```bash
docker compose -f docker-compose.vm.yml --profile bot up -d bot
docker compose -f docker-compose.vm.yml logs -f bot
```

The bot is behind a Compose profile, so a worker-only deployment does not crash
when the token is missing. Send `/start` from the allowlisted account.

## 10. Enable paid AI only after the smoke test

When collection, ranking, migration and budget checks look correct:

```dotenv
AI_PAID_CALLS_ENABLED=true
AI_DRY_RUN=false
```

Then restart the worker:

```bash
docker compose -f docker-compose.vm.yml up -d worker
docker compose -f docker-compose.vm.yml run --rm worker signal budget
```

Keep the monthly limit at `5.00` and the stop threshold at `4.50`. To stop all
paid calls immediately, set `AI_PAID_CALLS_ENABLED=false` and restart the
worker. Check `/budget` from Telegram or run `signal budget`.

## 11. Updates

Do not edit code on the VM. Keep only `.env` there.

```bash
cd ~/indie-signal
git pull --ff-only
docker compose -f docker-compose.vm.yml build
docker compose -f docker-compose.vm.yml run --rm migrate
docker compose -f docker-compose.vm.yml up -d worker
docker compose -f docker-compose.vm.yml --profile bot up -d bot
```

Review migrations before applying them if the release contains schema changes.

## 12. Backups

Cloud SQL automated backups are enabled by `--backup-start-time`. Create an
on-demand backup before risky changes:

```bash
gcloud sql backups create --instance="$DB_INSTANCE"
gcloud sql backups list --instance="$DB_INSTANCE"
```

Export a logical backup to a private, restricted GCS bucket:

```bash
gcloud sql export sql "$DB_INSTANCE" \
  "gs://${BUCKET}/project_signal_$(date -u +%Y%m%dT%H%M%SZ).sql" \
  --database=project_signal
```

Restore into a **separate test instance** first:

```bash
gcloud sql instances create "${DB_INSTANCE}-test" \
  --database-version=POSTGRES_16 \
  --tier=db-f1-micro \
  --region="$REGION"

gcloud sql backups restore BACKUP_ID \
  --restore-instance="${DB_INSTANCE}-test" \
  --backup-instance="$DB_INSTANCE"
```

Backups contain source URLs, article text and research notes. Restrict bucket
IAM, enable retention/versioning, and use CMEK if required. Never commit dumps
or `.env`.

## 13. Monitoring and operations

```bash
docker compose -f docker-compose.vm.yml ps
docker compose -f docker-compose.vm.yml logs --tail=200 worker
docker compose -f docker-compose.vm.yml run --rm worker signal status
docker compose -f docker-compose.vm.yml run --rm worker signal budget
docker stats --no-stream
df -h
```

Optional: install the Google Cloud Ops Agent for VM metrics and journald
collection. Docker JSON logs are rotated by the Compose logging settings.

A useful log-based alert is any structured log with `"level": "ERROR"` from the
worker. Create a Cloud Logging metric and an alert policy if you want email or
SMS notification.

## 14. Security checklist

- SSH only through IAP; no inbound 5432/80/443.
- Cloud SQL reached through the Auth Proxy or a private/authorized endpoint.
- `.env` is `chmod 600`, gitignored and never printed.
- Docker group membership is root-equivalent; restrict VM access.
- Keep `AI_PAID_CALLS_ENABLED=false` until you are ready to spend.
- Rotate the database password, OpenRouter key and Telegram token if exposed.
- Enable OS updates and reboot during a maintenance window.
- Backups are encrypted at rest and restricted by IAM.
- No automatic X publishing exists in this codebase.

## 15. Rough monthly cost

Verify current prices in the GCP calculator. Approximate, low-traffic setup:

| Item | Rough cost |
| --- | --- |
| `e2-small` VM in `asia-south1` | USD 12–18 |
| 30 GB balanced disk | USD 3 |
| Cloud SQL `db-f1-micro` + 10 GB | USD 8–12 |
| Backups, logs, egress | USD 1–5 |
| OpenRouter | capped at USD 5 |

Plan for roughly **USD 25–40/month** before any larger Cloud SQL tier. The AI
cap is enforced in application code, not by GCP billing.

## 16. Troubleshooting

**`migrate` cannot connect**

```bash
docker logs cloudsql-proxy
docker compose -f docker-compose.vm.yml logs migrate
```

Confirm `DATABASE_URL` uses `cloudsql-proxy` and that the proxy is on the
`signal_vm` network.

**`DATABASE_URL` is missing**

Compose fails fast with `Set DATABASE_URL in .env`. Add it to `.env`.

**`Can't load plugin: sqlalchemy.dialects:postgres` or `postgres.psycopg`**

The URL uses a scheme SQLAlchemy does not recognize. Current releases normalize
`postgres://`, `postgresql://`, `postgres+psycopg://`,
`postgres+psycopg2://`, `postgresql+psycopg2://` and
`postgresql+psycopg://` to the installed Psycopg 3 driver. The image must be
rebuilt after pulling. You can also fix `.env` immediately:

```dotenv
DATABASE_URL=postgresql+psycopg://signal:PASSWORD@DB_HOST:5432/project_signal
```

Then rerun:

```bash
docker compose -f docker-compose.vm.yml build
docker compose -f docker-compose.vm.yml run --rm migrate
```

**Bot does not respond**

- Check `TELEGRAM_BOT_TOKEN`.
- Check `TELEGRAM_ALLOWED_USER_IDS` contains your numeric ID.
- Check `docker compose -f docker-compose.vm.yml logs bot`.
- Confirm the VM has outbound HTTPS access.

**AI calls are refused**

- `AI_PAID_CALLS_ENABLED=true`
- `AI_DRY_RUN=false`
- `OPENROUTER_API_KEY`, both model IDs and a valid base URL are set.
- Budget has not reached the USD 4.50 stop threshold.

**Disk filling up**

```bash
docker system df
docker image prune
```

Do not prune volumes unless you have a verified backup.
