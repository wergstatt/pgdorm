-- Upstream LangGraph AsyncPostgresStore schema (langgraph-checkpoint-postgres).
CREATE TABLE store_migrations (
    v INTEGER PRIMARY KEY
);

CREATE TABLE store (
    prefix TEXT NOT NULL,
    key TEXT NOT NULL,
    value JSONB NOT NULL,
    created_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP WITH TIME ZONE DEFAULT CURRENT_TIMESTAMP,
    expires_at TIMESTAMP WITH TIME ZONE,
    ttl_minutes INTEGER,
    PRIMARY KEY (prefix, key)
);

CREATE INDEX store_prefix_idx ON store USING btree (prefix text_pattern_ops);
CREATE INDEX idx_store_expires_at ON store (expires_at) WHERE expires_at IS NOT NULL;
