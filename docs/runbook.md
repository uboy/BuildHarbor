# BuildHarbor Runbook

## Quick Health Check
1. Backend:
```bash
curl -s http://127.0.0.1:8080/api/v1/health
```
2. Agent inventory:
```bash
curl -s http://127.0.0.1:8080/api/v1/admin/agents | jq
```
3. Queue and slot metrics:
```bash
curl -s http://127.0.0.1:8080/api/v1/admin/metrics | jq
```
4. Scheduler worker:
```bash
curl -s http://127.0.0.1:8080/api/v1/admin/scheduler/status | jq
```
5. Canary readiness check:
```bash
python -m tools.canary_check --base-url http://127.0.0.1:8080 --admin-token '<admin-token>' --require-postgres --database-url "$BUILDHARBOR_DATABASE_URL"
```

## Add Server
1. Add server entry to `config/seed.yaml` under `servers`.
2. Deploy code/config to backend and restart backend service.
3. Install and start agent on new server with `SERVER_NAME=<new server>`.
4. Verify:
  - `GET /api/v1/servers` includes the server.
  - `GET /api/v1/admin/agents` shows recent heartbeat.
  - `GET /api/v1/admin/slots?server_name=<new server>` shows slots for all active branches.

## Add Branch
1. Add branch in `config/seed.yaml` under `branches`.
2. Restart backend.
3. Verify:
  - `GET /api/v1/branches` includes new branch.
  - `GET /api/v1/admin/slots?branch=<new branch>` returns slots for each server.
4. Submit test PR targeting the new branch.

## Change Slots Per Server
1. Update `slots_per_branch` for target server(s) in `config/seed.yaml`.
2. Restart backend; slot inventory auto-expands for new slot count.
3. For reduced slot count:
  - extra slots remain in DB for now (no automatic shrink in MVP),
  - schedule cleanup window before manual DB cleanup.

## Reprovision Slots After Environment Change
1. Bump version in pipeline profile config (future DB-backed profile flow).
2. For current MVP, run manual maintenance on each server:
```bash
sudo rm -rf /data/ci/workspaces/<branch>/slot_<n>
```
3. Restart agent; next claim recreates working state in slot.

## Change Build Commands / Timeouts
1. Edit `config/agent_pipeline.yaml`.
2. Update step command/timeout/artifact rules.
3. Roll out file to all build servers.
4. Restart `buildharbor-agent` on each server.
5. Validate with one canary job before full rollout.

## Rotate Login Credentials
1. Generate new password hash:
```bash
python3 - <<'PY'
import hashlib
print(hashlib.sha256(b'new-password').hexdigest())
PY
```
2. Update `/etc/buildharbor/backend.env`:
  - `BUILDHARBOR_LOGIN_USERNAME`
  - `BUILDHARBOR_LOGIN_PASSWORD_SHA256`
  - `BUILDHARBOR_LOGIN_ACCESS_TOKEN` (usually same as `BUILDHARBOR_ADMIN_TOKEN`)
3. Restart backend:
```bash
sudo systemctl restart buildharbor-backend
```

## Database Migrations (Postgres)
1. Export backend DB URL:
```bash
export BUILDHARBOR_DATABASE_URL='postgresql://buildharbor:<password>@pg-host:5432/buildharbor'
```
2. Apply migrations:
```bash
python3 -m backend.migrate --database-url "$BUILDHARBOR_DATABASE_URL"
```
3. Verify no pending migrations:
```bash
python3 -m backend.migrate --database-url "$BUILDHARBOR_DATABASE_URL"
```
Expected output: `No new migrations to apply.`
4. In systemd deployment, migrations run automatically via backend `ExecStartPre` script.

## Retention Cleanup
1. Configure backend start args:
  - `--retention-logs-ttl-sec` (0 disables log cleanup)
  - `--retention-artifacts-ttl-sec` (0 disables artifact cleanup)
  - `--retention-poll-interval-sec`
2. Check retention worker status:
```bash
curl -s -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/retention/status | jq
```
3. Trigger manual sweep:
```bash
curl -s -X POST -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/retention/run | jq
```

## Backend Rollback (Postgres)
1. Stop backend:
```bash
sudo systemctl stop buildharbor-backend
```
2. Restore previous application version on `/opt/buildharbor`.
3. Restore DB from backup if rollback requires schema/data rewind.
4. Start backend:
```bash
sudo systemctl start buildharbor-backend
```
5. Validate:
  - `GET /api/v1/health`
  - `GET /api/v1/admin/scheduler/status`
  - `GET /api/v1/admin/agents`

## Stuck Job
1. Check job details and step status:
```bash
curl -s http://127.0.0.1:8080/api/v1/jobs/<job_id> | jq
```
2. Check live logs:
```bash
curl -N "http://127.0.0.1:8080/api/v1/jobs/<job_id>/logs/stream?follow=true"
```
3. Cancel if needed:
```bash
curl -X POST http://127.0.0.1:8080/api/v1/jobs/<job_id>/cancel
```
4. Retry:
```bash
curl -X POST http://127.0.0.1:8080/api/v1/jobs/<job_id>/retry -H 'Content-Type: application/json' -d '{}'
```

## Scheduler Control
1. Check status:
```bash
curl -s -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/scheduler/status | jq
```
2. Stop worker:
```bash
curl -s -X POST -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/scheduler/stop | jq
```
3. Start worker:
```bash
curl -s -X POST -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/scheduler/start | jq
```

## Diagnostics Bundle
Collect:
1. Backend logs (`journalctl -u buildharbor-backend`).
2. Agent logs on affected server (`journalctl -u buildharbor-agent`).
3. API snapshots:
  - `/api/v1/admin/metrics`
  - `/api/v1/admin/slots`
  - `/api/v1/admin/agents`
  - `/api/v1/jobs/<job_id>`
4. Canary output:
  - `python -m tools.canary_check ...`
