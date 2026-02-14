CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    parent_job_id TEXT NULL,
    pr_url TEXT NOT NULL,
    requested_server TEXT NOT NULL,
    provider TEXT NOT NULL,
    project_path TEXT NOT NULL,
    mr_iid TEXT NOT NULL,
    target_branch TEXT NOT NULL,
    status TEXT NOT NULL,
    assigned_server TEXT NULL,
    assigned_slot_id TEXT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_jobs_target_branch ON jobs (target_branch);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs (status);
CREATE INDEX IF NOT EXISTS idx_jobs_created_at ON jobs (created_at DESC);

CREATE TABLE IF NOT EXISTS slots (
    id TEXT PRIMARY KEY,
    server_name TEXT NOT NULL,
    branch TEXT NOT NULL,
    slot_no INTEGER NOT NULL,
    state TEXT NOT NULL,
    current_job_id TEXT NULL,
    updated_at TEXT NOT NULL,
    UNIQUE (server_name, branch, slot_no)
);

CREATE INDEX IF NOT EXISTS idx_slots_branch_state ON slots (branch, state);
CREATE INDEX IF NOT EXISTS idx_slots_server_state ON slots (server_name, state);

CREATE TABLE IF NOT EXISTS job_steps (
    job_id TEXT NOT NULL,
    seq INTEGER NOT NULL,
    name TEXT NOT NULL,
    status TEXT NOT NULL,
    started_at TEXT NULL,
    finished_at TEXT NULL,
    exit_code INTEGER NULL,
    duration_ms INTEGER NULL,
    PRIMARY KEY (job_id, seq)
);

CREATE TABLE IF NOT EXISTS job_events (
    id BIGSERIAL PRIMARY KEY,
    job_id TEXT NOT NULL,
    step_seq INTEGER NULL,
    event_type TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_logs (
    job_id TEXT NOT NULL,
    chunk_seq BIGINT NOT NULL,
    step_seq INTEGER NULL,
    stream TEXT NOT NULL,
    text TEXT NOT NULL,
    created_at TEXT NOT NULL,
    PRIMARY KEY (job_id, chunk_seq)
);

CREATE TABLE IF NOT EXISTS agent_heartbeats (
    server_name TEXT PRIMARY KEY,
    agent_version TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    last_heartbeat TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS job_artifacts (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    artifact_type TEXT NOT NULL,
    file_name TEXT NOT NULL,
    content_type TEXT NULL,
    storage_path TEXT NULL,
    size_bytes BIGINT NULL,
    sha256 TEXT NULL,
    exists_flag BOOLEAN NOT NULL,
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_job_artifacts_job_id ON job_artifacts (job_id, created_at DESC);
