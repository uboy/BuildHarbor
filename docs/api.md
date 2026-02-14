# BuildHarbor API Guide

`docs/openapi.yaml` is the source of truth for request/response contracts.

## Auth Model
1. Public endpoints: no token required (`/health`, `/auth/login`, most `/jobs` read/write APIs).
2. Admin endpoints: require `Authorization: Bearer <BUILDHARBOR_ADMIN_TOKEN>`.
3. Agent endpoints: require `Authorization: Bearer <BUILDHARBOR_AGENT_TOKEN>`.
4. `/auth/login` is enabled only when `BUILDHARBOR_LOGIN_USERNAME` and `BUILDHARBOR_LOGIN_PASSWORD_SHA256` are configured.

## Main User Flow
1. Submit job:
```bash
curl -X POST http://127.0.0.1:8080/api/v1/jobs \
  -H "Content-Type: application/json" \
  -d '{"pr_url":"https://gitcode.com/openharmony/arkui_ace_engine/merge_requests/123","requested_server":"AUTO"}'
```
2. Poll/list jobs:
```bash
curl "http://127.0.0.1:8080/api/v1/jobs?branch=master&status=QUEUED"
```
3. Read job details:
```bash
curl http://127.0.0.1:8080/api/v1/jobs/<job_id>
```
4. Stream logs/events:
```bash
curl -N "http://127.0.0.1:8080/api/v1/jobs/<job_id>/logs/stream?follow=true"
```
5. Cancel/retry:
```bash
curl -X POST http://127.0.0.1:8080/api/v1/jobs/<job_id>/cancel
curl -X POST http://127.0.0.1:8080/api/v1/jobs/<job_id>/retry -H "Content-Type: application/json" -d '{}'
```

## Artifacts
1. List artifacts:
```bash
curl http://127.0.0.1:8080/api/v1/jobs/<job_id>/artifacts
```
2. Download artifact:
```bash
curl -L -o artifact.bin http://127.0.0.1:8080/api/v1/jobs/<job_id>/artifacts/<artifact_id>/download
```

## Admin Operations
1. Metrics:
```bash
curl -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/metrics
```
2. Scheduler worker:
```bash
curl -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/scheduler/status
curl -X POST -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/scheduler/start
curl -X POST -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/scheduler/stop
```
3. Retention:
```bash
curl -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/retention/status
curl -X POST -H "Authorization: Bearer <admin-token>" http://127.0.0.1:8080/api/v1/admin/retention/run
```

## Agent Flow
1. `POST /api/v1/agent/heartbeat`
2. `POST /api/v1/agent/assignments/claim`
3. For each step:
   - `POST /api/v1/agent/jobs/{job_id}/steps/{step_seq}/status`
   - `POST /api/v1/agent/jobs/{job_id}/logs`
   - optional `POST /api/v1/agent/jobs/{job_id}/events`
4. Upload artifacts:
   - `POST /api/v1/agent/jobs/{job_id}/artifacts`
5. Finalize:
   - `POST /api/v1/agent/jobs/{job_id}/finish`

## Notes
1. Status values are uppercase (`QUEUED`, `RUNNING`, `SUCCESS`, etc.).
2. SSE stream event types: `job.status`, `log.chunk`, `job.event`, `job.finished`.
3. Missing artifact files are represented with `exists_flag=false`.
