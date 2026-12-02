-- Upstream Python eventsourcing PostgreSQL ApplicationRecorder schema.
CREATE TABLE stored_events (
    id BIGSERIAL PRIMARY KEY,
    originator_id UUID NOT NULL,
    originator_version BIGINT NOT NULL,
    topic TEXT NOT NULL,
    state BYTEA NOT NULL,
    UNIQUE (originator_id, originator_version)
);
