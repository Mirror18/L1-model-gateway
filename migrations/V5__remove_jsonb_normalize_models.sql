-- L1 模型网关关系化改造：移除 backends 中的 4 个 JSONB 字段，拆分出明细模型表与专有头表
-- 1. 新建后端模型明细表（支持别名映射与能力类型）
CREATE TABLE IF NOT EXISTS l1.backend_models (
    id BIGSERIAL PRIMARY KEY,
    backend_name TEXT NOT NULL REFERENCES l1.backends(name) ON DELETE CASCADE,
    model_name TEXT NOT NULL,
    alias_name TEXT,
    model_type TEXT NOT NULL DEFAULT 'chat',
    context_window INT NOT NULL DEFAULT 12288,
    max_output_tokens INT NOT NULL DEFAULT 4096,
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_backend_model UNIQUE (backend_name, model_name)
);

CREATE INDEX IF NOT EXISTS idx_backend_models_alias ON l1.backend_models(alias_name);
CREATE INDEX IF NOT EXISTS idx_backend_models_type ON l1.backend_models(model_type, is_active);

-- 2. 新建后端 HTTP 认证与专有请求头表
CREATE TABLE IF NOT EXISTS l1.backend_headers (
    id BIGSERIAL PRIMARY KEY,
    backend_name TEXT NOT NULL REFERENCES l1.backends(name) ON DELETE CASCADE,
    header_name TEXT NOT NULL,
    header_value TEXT NOT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    CONSTRAINT uq_backend_header UNIQUE (backend_name, header_name)
);

-- 3. 移除 l1.backends 的旧 JSONB 字段
ALTER TABLE l1.backends 
  DROP COLUMN IF EXISTS models,
  DROP COLUMN IF EXISTS model_map,
  DROP COLUMN IF EXISTS model_types,
  DROP COLUMN IF EXISTS extra_headers;
