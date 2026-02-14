CREATE EXTENSION IF NOT EXISTS pgcrypto;

CREATE TABLE IF NOT EXISTS users (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    username TEXT NOT NULL UNIQUE,
    password_hash TEXT NOT NULL,
    role TEXT NOT NULL CHECK (role IN ('viewer', 'operator', 'admin')),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS pipeline_profiles (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    environment_version TEXT NOT NULL,
    config_json JSONB NOT NULL,
    version INTEGER NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS branches (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    pipeline_profile_id UUID REFERENCES pipeline_profiles (id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS servers (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    name TEXT NOT NULL UNIQUE,
    host TEXT NOT NULL,
    max_parallel_jobs INTEGER NOT NULL CHECK (max_parallel_jobs > 0),
    status TEXT NOT NULL CHECK (status IN ('online', 'offline', 'draining', 'error')),
    last_heartbeat TIMESTAMPTZ,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS slots (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    server_id UUID NOT NULL REFERENCES servers (id),
    branch_id UUID NOT NULL REFERENCES branches (id),
    slot_no INTEGER NOT NULL CHECK (slot_no > 0),
    workspace_path TEXT NOT NULL,
    state TEXT NOT NULL CHECK (state IN ('idle', 'reserved', 'provisioning', 'running', 'draining', 'offline', 'error')),
    current_job_id UUID,
    lease_expires_at TIMESTAMPTZ,
    workspace_revision TEXT,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (server_id, branch_id, slot_no)
);

CREATE TABLE IF NOT EXISTS repo_mappings (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    provider TEXT NOT NULL,
    host TEXT NOT NULL,
    project_path TEXT NOT NULL UNIQUE,
    fetch_url TEXT NOT NULL,
    workspace_rel_path TEXT NOT NULL,
    is_active BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS jobs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    parent_job_id UUID REFERENCES jobs (id),
    pr_url TEXT NOT NULL,
    provider TEXT NOT NULL,
    project_path TEXT NOT NULL,
    mr_iid TEXT NOT NULL,
    target_branch_id UUID NOT NULL REFERENCES branches (id),
    requested_server_id UUID REFERENCES servers (id),
    assigned_server_id UUID REFERENCES servers (id),
    assigned_slot_id UUID REFERENCES slots (id),
    status TEXT NOT NULL CHECK (status IN ('queued', 'assigned', 'provisioning', 'running', 'canceling', 'success', 'failed', 'canceled')),
    queue_reason TEXT,
    failure_reason TEXT,
    created_by UUID REFERENCES users (id),
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    queued_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    cancel_requested_at TIMESTAMPTZ
);

ALTER TABLE slots
    ADD CONSTRAINT slots_current_job_fk
        FOREIGN KEY (current_job_id) REFERENCES jobs (id);

CREATE TABLE IF NOT EXISTS job_steps (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id UUID NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    seq INTEGER NOT NULL CHECK (seq > 0),
    name TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('pending', 'running', 'success', 'failed', 'canceled', 'timed_out', 'skipped')),
    command TEXT NOT NULL,
    started_at TIMESTAMPTZ,
    finished_at TIMESTAMPTZ,
    exit_code INTEGER,
    duration_ms BIGINT,
    timeout_sec INTEGER,
    UNIQUE (job_id, seq)
);

CREATE TABLE IF NOT EXISTS job_events (
    id BIGSERIAL PRIMARY KEY,
    job_id UUID NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    step_id UUID REFERENCES job_steps (id) ON DELETE SET NULL,
    event_type TEXT NOT NULL,
    payload_json JSONB NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS job_logs (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id UUID NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    chunk_seq BIGINT NOT NULL CHECK (chunk_seq >= 0),
    byte_offset BIGINT NOT NULL CHECK (byte_offset >= 0),
    storage_uri TEXT NOT NULL,
    size_bytes BIGINT NOT NULL CHECK (size_bytes >= 0),
    sha256 TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    UNIQUE (job_id, chunk_seq)
);

CREATE TABLE IF NOT EXISTS job_artifacts (
    id UUID PRIMARY KEY DEFAULT gen_random_uuid(),
    job_id UUID NOT NULL REFERENCES jobs (id) ON DELETE CASCADE,
    artifact_type TEXT NOT NULL,
    storage_uri TEXT,
    size_bytes BIGINT CHECK (size_bytes >= 0),
    sha256 TEXT,
    exists_flag BOOLEAN NOT NULL DEFAULT FALSE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS idx_jobs_status_branch_queued
    ON jobs (status, target_branch_id, queued_at);

CREATE INDEX IF NOT EXISTS idx_jobs_branch_created_desc
    ON jobs (target_branch_id, created_at DESC);

CREATE INDEX IF NOT EXISTS idx_jobs_requested_server_status_queued
    ON jobs (requested_server_id, status, queued_at);

CREATE INDEX IF NOT EXISTS idx_slots_branch_state
    ON slots (branch_id, state);

CREATE INDEX IF NOT EXISTS idx_slots_server_state
    ON slots (server_id, state);

CREATE INDEX IF NOT EXISTS idx_job_steps_job_status
    ON job_steps (job_id, status);

CREATE INDEX IF NOT EXISTS idx_job_events_job_id
    ON job_events (job_id, id);
