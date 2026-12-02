-- Upstream APScheduler 4.x PostgreSQL schema (SQLAlchemyDataStore).
CREATE TYPE joboutcome AS ENUM (
    'success',
    'error',
    'missed_start_deadline',
    'deserialization_failed',
    'cancelled',
    'abandoned'
);

CREATE TYPE coalescepolicy AS ENUM (
    'earliest',
    'latest',
    'all'
);

CREATE TABLE job_results (
    job_id UUID NOT NULL,
    outcome joboutcome NOT NULL,
    started_at TIMESTAMP WITH TIME ZONE,
    finished_at TIMESTAMP WITH TIME ZONE NOT NULL,
    expires_at TIMESTAMP WITH TIME ZONE NOT NULL,
    exception BYTEA,
    return_value BYTEA,
    PRIMARY KEY (job_id)
);

CREATE INDEX ix_job_results_expires_at ON job_results (expires_at);
CREATE INDEX ix_job_results_started_at ON job_results (started_at);

CREATE TABLE jobs (
    id UUID NOT NULL,
    task_id VARCHAR(500) NOT NULL,
    args BYTEA NOT NULL,
    kwargs BYTEA NOT NULL,
    schedule_id VARCHAR(500),
    scheduled_fire_time TIMESTAMP WITH TIME ZONE,
    executor VARCHAR(500) NOT NULL,
    jitter INTERVAL (6),
    start_deadline TIMESTAMP WITH TIME ZONE,
    result_expiration_time INTERVAL (6),
    metadata JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE NOT NULL,
    acquired_by VARCHAR(500),
    acquired_until TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (id)
);

CREATE INDEX ix_jobs_acquired_by ON jobs (acquired_by);
CREATE INDEX ix_jobs_created_at ON jobs (created_at);
CREATE INDEX ix_jobs_task_id ON jobs (task_id);
CREATE INDEX ix_jobs_schedule_id ON jobs (schedule_id);

CREATE TABLE metadata (
    schema_version INTEGER NOT NULL
);

CREATE TABLE schedules (
    id VARCHAR(500) NOT NULL,
    task_id VARCHAR(500) NOT NULL,
    trigger BYTEA,
    args BYTEA,
    kwargs BYTEA,
    paused BOOLEAN DEFAULT false NOT NULL,
    coalesce coalescepolicy NOT NULL,
    misfire_grace_time INTERVAL (6),
    max_jitter INTERVAL (6),
    job_executor VARCHAR(500) NOT NULL,
    job_result_expiration_time INTERVAL (6),
    metadata JSONB NOT NULL,
    last_fire_time TIMESTAMP WITH TIME ZONE,
    next_fire_time TIMESTAMP WITH TIME ZONE,
    acquired_by VARCHAR(500),
    acquired_until TIMESTAMP WITH TIME ZONE,
    PRIMARY KEY (id)
);

CREATE INDEX ix_schedules_task_id ON schedules (task_id);
CREATE INDEX ix_schedules_acquired_by ON schedules (acquired_by);
CREATE INDEX ix_schedules_next_fire_time ON schedules (next_fire_time);

CREATE TABLE tasks (
    id VARCHAR(500) NOT NULL,
    func VARCHAR(500),
    job_executor VARCHAR(500) NOT NULL,
    max_running_jobs INTEGER,
    misfire_grace_time INTERVAL (6),
    metadata JSONB NOT NULL,
    running_jobs INTEGER DEFAULT 0 NOT NULL,
    PRIMARY KEY (id)
);
