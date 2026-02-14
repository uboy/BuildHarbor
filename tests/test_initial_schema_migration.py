from pathlib import Path


def test_initial_schema_contains_core_tables() -> None:
    sql = Path("db/migrations/0001_initial_schema.sql").read_text(encoding="utf-8").lower()
    required_tables = [
        "create table if not exists users",
        "create table if not exists branches",
        "create table if not exists servers",
        "create table if not exists slots",
        "create table if not exists repo_mappings",
        "create table if not exists pipeline_profiles",
        "create table if not exists jobs",
        "create table if not exists job_steps",
        "create table if not exists job_events",
        "create table if not exists job_logs",
        "create table if not exists job_artifacts",
    ]
    for table_ddl in required_tables:
        assert table_ddl in sql


def test_initial_schema_contains_scheduler_indexes() -> None:
    sql = Path("db/migrations/0001_initial_schema.sql").read_text(encoding="utf-8").lower()
    required_indexes = [
        "idx_jobs_status_branch_queued",
        "idx_jobs_branch_created_desc",
        "idx_jobs_requested_server_status_queued",
        "idx_slots_branch_state",
        "idx_slots_server_state",
        "idx_job_steps_job_status",
        "idx_job_events_job_id",
    ]
    for index_name in required_indexes:
        assert index_name in sql
