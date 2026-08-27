# BuildHarbor

BuildHarbor is a CI orchestration system for PR-based builds. It provides a backend API for job scheduling and observability, plus build agents that execute pipeline steps and upload logs/artifacts.

You point it at a pull request URL; the scheduler picks a build server with a free slot, an
agent there runs the pipeline, and logs and artifacts stream back while the job is still
running.

> **Status: single release, not maintained.** The repository was published as one snapshot and
> has had no iterations since. The design and the test suite are complete, but it has not been
> run in production — treat it as a reference implementation rather than a supported tool.

## Why it exists

Hosted CI assumes ephemeral runners. This is built for the opposite case: a fixed set of build
machines with expensive, long-lived workspaces per branch, where re-cloning a large tree for
every job is not an option. So the unit of scheduling is a **slot** — a specific workspace on
a specific server, bound to a branch and leased for the duration of a job.

## Design notes

- **Slot leasing.** Every slot carries a `lease_expires_at`. An agent that dies does not hold
  its workspace forever: the lease lapses and the scheduler reclaims the slot.
- **Three levels of authorization.** Public endpoints (health, login, most job reads and
  writes), admin endpoints behind `BUILDHARBOR_ADMIN_TOKEN`, and agent endpoints behind
  `BUILDHARBOR_AGENT_TOKEN`. Login is only enabled when credentials are configured, so a
  default deployment has no accidental password.
- **Versioned pipeline profiles.** Branches point at a pipeline profile with an explicit
  version, so changing a pipeline does not silently rewrite the history of past builds.
- **Retention worker.** Logs and artifacts expire on their own TTLs; a background worker
  deletes them in batches instead of one large sweep.
- **Two storage backends.** PostgreSQL for real deployments (UUID keys, `pgcrypto`, plain-SQL
  migrations under `db/migrations/`) and SQLite for local runs and tests, behind one
  repository interface.

## Stack

Python with FastAPI and uvicorn, PostgreSQL or SQLite, a plain-JavaScript frontend served by
the backend, systemd units for both services, and an OpenAPI spec as the contract of record.
26 of the repository's 62 files are tests, covering the API surface, both storage backends,
the scheduler, the retention worker, auth guards and the deploy files.

## Components

- `backend/`: FastAPI-style backend service, scheduler, retention worker, repository layer.
- `agent/`: build agent runtime and pipeline step execution.
- `config/`: seed data and agent pipeline configuration.
- `frontend/`: UI assets served by backend routes.
- `tools/`: quality gate and canary readiness checks.
- `docs/`: API, deployment, release checklist, and runbook.

## Quick Start

1. Start backend:

```bash
python -m backend.main --host 127.0.0.1 --port 8080
```

2. Start one agent:

```bash
python -m agent.runner --backend-url http://127.0.0.1:8080 --server-name local-01 --pipeline-config config/agent_pipeline.yaml
```

3. Check health:

```bash
curl http://127.0.0.1:8080/api/v1/health
```

## Development Checks

```bash
powershell -File scripts/run-lint.ps1
powershell -File scripts/run-tests.ps1
powershell -File scripts/preflight.ps1
```

## Documentation

- API guide: `docs/api.md`
- OpenAPI spec: `docs/openapi.yaml`
- Deployment: `docs/deployment.md`
- Runbook: `docs/runbook.md`
- Release checklist: `docs/release_checklist.md`

## License

This project is licensed under the MIT License. See `LICENSE`.
