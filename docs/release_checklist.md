# BuildHarbor Release Checklist

Use this checklist before promoting a backend/agent build to production.

## 1) Code and API Freeze
1. Merge target branch is green and frozen for release.
2. `docs/openapi.yaml` and `docs/api.md` match implemented endpoints.
3. DB schema and runtime compatibility changes are reviewed.

## 2) Quality Gate
1. Run lint/compile check:
```bash
powershell -File scripts/run-lint.ps1
```
2. Run test suite:
```bash
powershell -File scripts/run-tests.ps1
```
3. Run full preflight:
```bash
powershell -File scripts/preflight.ps1
```
4. Confirm no local uncommitted release fixes remain.

## 3) Security and Access
1. `BUILDHARBOR_ADMIN_TOKEN` and `BUILDHARBOR_AGENT_TOKEN` are set in production env files.
2. Agent tokens on build servers match backend token.
3. Admin endpoints are inaccessible without bearer token.
4. Login credentials are configured (`BUILDHARBOR_LOGIN_USERNAME`, `BUILDHARBOR_LOGIN_PASSWORD_SHA256`).

## 4) Deployment Readiness
1. `deploy/systemd/buildharbor-backend.service` and `deploy/systemd/buildharbor-agent.service` are up to date.
2. `config/seed.yaml` and `config/agent_pipeline.yaml` are validated for production.
3. Disk capacity on backend and build servers is sufficient for logs/artifacts/workspaces.
4. If `BUILDHARBOR_DATABASE_URL` points to Postgres, run `python3 -m backend.migrate` before backend restart.
5. Postgres backup/snapshot procedure is prepared before deployment window.
6. Scheduler stale-agent timeout is set for production (`--scheduler-stale-agent-timeout-sec`).
7. Retention TTLs are configured (`--retention-logs-ttl-sec`, `--retention-artifacts-ttl-sec`).

## 5) Post-Deploy Verification
1. Backend health:
```bash
curl http://127.0.0.1:8080/api/v1/health
```
2. Scheduler worker is running:
```bash
curl -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/scheduler/status
```
3. Agents are online and non-stale:
```bash
curl -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/agents
```
4. Execute one canary PR build end-to-end and verify:
   - assignment to branch-aware slot
   - step transitions
   - live logs
   - artifact upload/download
5. Run canary readiness tool:
```bash
python -m tools.canary_check --base-url http://127.0.0.1:8080 --admin-token '<admin-token>' --require-postgres --database-url "$BUILDHARBOR_DATABASE_URL"
```

## 6) Rollback Plan Confirmed
1. Previous backend and agent versions are available.
2. Systemd rollback commands are prepared.
3. Team on-call owner is assigned for release window.
