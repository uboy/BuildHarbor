# BuildHarbor Deployment

## Prerequisites
- Ubuntu 22.04 for backend and all build servers.
- Python 3.11+ and `pip`.
- Dedicated user `buildharbor`.
- Writable directories:
  - backend host: `/opt/buildharbor/data`
  - build hosts: `/data/ci/workspaces`, `/data/ci/cache`

## Backend Install
1. Copy repository to `/opt/buildharbor`.
2. Create venv and install dependencies used by runtime.
3. Ensure seed config exists at `config/seed.yaml`.
4. Optional but recommended: set API guard tokens:
```bash
export BUILDHARBOR_ADMIN_TOKEN='<admin-token>'
export BUILDHARBOR_AGENT_TOKEN='<agent-token>'
```
5. Configure Login API credentials (no hardcoded defaults):
```bash
export BUILDHARBOR_LOGIN_USERNAME='admin'
export BUILDHARBOR_LOGIN_PASSWORD_SHA256="$(python3 - <<'PY'
import hashlib
print(hashlib.sha256(b'change-me-password').hexdigest())
PY
)"
export BUILDHARBOR_LOGIN_ACCESS_TOKEN="$BUILDHARBOR_ADMIN_TOKEN"
```
6. Choose DB backend:
```bash
# default (local sqlite)
export BUILDHARBOR_SQLITE_PATH='/opt/buildharbor/data/buildharbor.db'

# production postgres (preferred)
export BUILDHARBOR_DATABASE_URL='postgresql://buildharbor:<password>@pg-host:5432/buildharbor'
```
7. If using Postgres, apply runtime migrations before backend start:
```bash
python3 -m backend.migrate --database-url "$BUILDHARBOR_DATABASE_URL"
```
8. Start backend:
```bash
python3 -m backend.main --host 0.0.0.0 --port 8080 --scheduler-poll-interval-sec 1 --scheduler-max-dispatch-per-tick 4 --scheduler-stale-agent-timeout-sec 120 --retention-poll-interval-sec 300 --retention-logs-ttl-sec 604800 --retention-artifacts-ttl-sec 1209600
```
`--scheduler-stale-agent-timeout-sec` requeues `ASSIGNED` jobs from stale agents and blocks dispatch to stale servers in scheduler worker.
Retention worker auto-starts when at least one retention TTL is > 0.
9. Validate:
```bash
curl http://127.0.0.1:8080/api/v1/health
```
10. Run canary readiness checks:
```bash
python3 -m tools.canary_check --base-url http://127.0.0.1:8080 --admin-token "$BUILDHARBOR_ADMIN_TOKEN" --database-url "$BUILDHARBOR_DATABASE_URL" --require-postgres
```

## Agent Install
1. Copy repository to build server at `/opt/buildharbor`.
2. Configure `/etc/buildharbor/agent.env` from `deploy/systemd/agent.env.example`.
   - If `BUILDHARBOR_AGENT_TOKEN` is set on backend, use the same token as `AGENT_TOKEN`.
   - Point `PIPELINE_CONFIG` to `config/agent_pipeline.yaml` (or your override).
3. Start agent manually:
```bash
python3 -m agent.runner \
  --backend-url http://backend:8080 \
  --server-name build-01 \
  --pipeline-config /opt/buildharbor/config/agent_pipeline.yaml \
  --token '<agent-token>'
```
4. Validate heartbeat on backend:
```bash
curl http://127.0.0.1:8080/api/v1/admin/agents
```

## Agent Pipeline Config
`config/agent_pipeline.yaml` defines:
1. Workspace template (`/data/ci/workspaces/{branch}/slot_{slot_no}` by default).
2. Per-repository workspace mapping (`repo_workspace_paths`).
3. Step commands, timeouts, and artifact collection rules.

Default order is:
1. `cleanup_out`
2. `repo_sync`
3. `repo_lfs_pull`
4. `prebuilts_download`
5. `apply_pr`
6. `build_rk3568`
7. `build_ohos_sdk`
8. `collect_artifacts`

## Systemd Install
1. Copy service units:
```bash
sudo cp deploy/systemd/buildharbor-backend.service /etc/systemd/system/
sudo cp deploy/systemd/buildharbor-agent.service /etc/systemd/system/
sudo cp deploy/systemd/backend-prestart.sh /opt/buildharbor/deploy/systemd/
sudo chmod +x /opt/buildharbor/deploy/systemd/backend-prestart.sh
```
2. Reload and enable:
```bash
sudo systemctl daemon-reload
sudo systemctl enable --now buildharbor-backend
sudo systemctl enable --now buildharbor-agent
```
3. Migration behavior on backend start:
  - if `BUILDHARBOR_DATABASE_URL` starts with `postgres://` or `postgresql://`, `ExecStartPre` runs `python3 -m backend.migrate` before `backend.main`.
  - if DB URL is empty or not postgres, pre-start migration is skipped.

## Zero-Downtime Update (Current)
1. Pull code on backend host.
2. If using Postgres, take DB backup/snapshot before restart.
3. Restart backend quickly:
```bash
sudo systemctl restart buildharbor-backend
```
4. Agents reconnect automatically via heartbeat loop.
5. Validate:
  - `/api/v1/health`
  - `/api/v1/admin/metrics`
  - `/api/v1/admin/agents`
  - `/api/v1/admin/scheduler/status`
  - preflight gate in repo root: `powershell -File scripts/preflight.ps1`
