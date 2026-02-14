# BuildHarbor

BuildHarbor is a CI orchestration system for PR-based builds. It provides a backend API for job scheduling and observability, plus build agents that execute pipeline steps and upload logs/artifacts.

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
