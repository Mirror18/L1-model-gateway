-- L1 模型网关 schema（Flyway 管理）
CREATE TABLE IF NOT EXISTS l1.api_keys (
    id TEXT PRIMARY KEY,
    key_hash TEXT NOT NULL UNIQUE,
    prefix TEXT NOT NULL,
    tenant TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    rpm_limit INTEGER NOT NULL DEFAULT 60,
    daily_token_quota INTEGER NOT NULL DEFAULT 1000000,
    status TEXT NOT NULL DEFAULT 'active',
    created_at TEXT NOT NULL,
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS l1.backends (
    name TEXT PRIMARY KEY,
    type TEXT NOT NULL DEFAULT 'openai',
    base_url TEXT NOT NULL,
    api_key TEXT NOT NULL DEFAULT '',
    api_key_env TEXT NOT NULL DEFAULT '',
    models JSONB NOT NULL DEFAULT '[]'::jsonb,
    model_map JSONB NOT NULL DEFAULT '{}'::jsonb,
    priority INTEGER NOT NULL DEFAULT 100,
    timeout_s DOUBLE PRECISION NOT NULL DEFAULT 60.0,
    price_input_per_1m_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    price_output_per_1m_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    enabled BOOLEAN NOT NULL DEFAULT TRUE
);

CREATE TABLE IF NOT EXISTS l1.usage (
    id BIGSERIAL PRIMARY KEY,
    ts TEXT NOT NULL,
    trace_id TEXT NOT NULL,
    key_id TEXT NOT NULL,
    tenant TEXT NOT NULL,
    requested_model TEXT NOT NULL,
    upstream_model TEXT NOT NULL,
    backend TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    ttft_ms DOUBLE PRECISION,
    status TEXT NOT NULL DEFAULT 'ok',
    error TEXT,
    cost_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0,
    attempts INTEGER NOT NULL DEFAULT 1,
    stream BOOLEAN NOT NULL DEFAULT FALSE
);

CREATE INDEX IF NOT EXISTS idx_usage_ts ON l1.usage(ts);
CREATE INDEX IF NOT EXISTS idx_usage_key_ts ON l1.usage(key_id, ts);
CREATE INDEX IF NOT EXISTS idx_usage_tenant_ts ON l1.usage(tenant, ts);
