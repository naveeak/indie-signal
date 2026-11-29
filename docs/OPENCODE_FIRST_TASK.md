# First Task for OpenCode

Paste the following into OpenCode after opening this project folder:

------------------------------------------------------------------------

Read `AGENTS.md` and all files in `docs/` before making changes.

We are starting Project Signal. Do not implement the entire project yet.

**Task: Milestone 0 --- inspect the current workspace and runtime.**

1.  Inspect the repository and identify existing files, languages,
    tooling and uncommitted changes.
2.  Inspect available Python, Docker and Compose versions.
3.  If running on the user's VM, inspect CPU, memory, disk and OS using
    read-only commands.
4.  Do not print environment variables, secrets, API keys, tokens or
    credential files.
5.  Do not install packages globally, change system services, alter
    firewall/IAM, create GCP resources or incur charges.
6.  Compare the current environment with the architecture and report
    compatibility.
7.  Identify any existing services or projects that could conflict with
    Project Signal.
8.  Recommend the smallest safe next step.

Return: - Environment inventory. - Existing repository inventory. -
Architecture gaps. - Security concerns. - Estimated resource
constraints. - A concrete Milestone 1 task plan.

Do not modify files in this milestone unless the user explicitly
approves the proposed changes.

------------------------------------------------------------------------

## Prompt for Milestone 1 after inspection

Implement only Milestone 1 from `docs/IMPLEMENTATION_PLAN.md`.

Before editing, present a short file-change plan. Then implement: -
project package structure; - configuration and `.env.example`; - Docker
Compose with private PostgreSQL; - SQLAlchemy models and Alembic
migration; - RSS collector; - GDELT adapter; - safe HTTP retrieval and
SSRF protections; - canonical URL and content-hash deduplication; -
tests and README.

Do not add AI calls or Telegram yet. Run the tests and report exact
results. Do not deploy to GCP. Do not expose PostgreSQL publicly. Do not
access paid services.

## Prompt for each subsequent milestone

Read `AGENTS.md` and `docs/IMPLEMENTATION_PLAN.md`. Implement only the
next milestone whose prerequisites have passed. First state the planned
changes. Do not skip acceptance criteria. Run tests, report actual
results, and wait for user approval before proceeding to the following
milestone.
