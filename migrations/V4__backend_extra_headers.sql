-- V4：后端自定义请求头（如 opencode-go 的 x-opencode-session / x-opencode-client）
ALTER TABLE l1.backends
    ADD COLUMN IF NOT EXISTS extra_headers JSONB NOT NULL DEFAULT '{}'::jsonb;
