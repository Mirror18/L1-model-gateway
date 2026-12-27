-- V3：模型能力元数据（context_window / max_output_tokens / model_types）
-- 与 embedding / rerank 计费、用量 endpoint 分类
ALTER TABLE l1.backends
    ADD COLUMN IF NOT EXISTS context_window INTEGER NOT NULL DEFAULT 0;
ALTER TABLE l1.backends
    ADD COLUMN IF NOT EXISTS max_output_tokens INTEGER NOT NULL DEFAULT 0;
ALTER TABLE l1.backends
    ADD COLUMN IF NOT EXISTS model_types JSONB NOT NULL DEFAULT '{}'::jsonb;

ALTER TABLE l1.usage
    ADD COLUMN IF NOT EXISTS endpoint TEXT NOT NULL DEFAULT 'chat';
