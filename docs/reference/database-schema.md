# L1 模型网关 · 数据库设计（PostgreSQL schema `l1`）

> 事实清单，DDL 真相源为 `migrations/V1–V5`（Flyway 管理）；运行库 5 张表、0 个 `jsonb` 列。
> 所有层共用一个 PostgreSQL 库 `aicoding`，本层独占 schema `l1`；连接搜索路径 `l1,public`。
> 核对日期：2026-12-29。

## 1. 概览

| 项 | 值 |
|---|---|
| 数据库 | PostgreSQL 17（`pgvector/pgvector` 镜像），共享库 `aicoding`，schema `l1` |
| 访问方式 | `gateway/store/postgres.py:Store`，同步 psycopg3 `ConnectionPool`，schema 由 Flyway 迁移 |
| 迁移 | `migrations/V1__init_schema.sql` … `V5__remove_jsonb_normalize_models.sql`（历史表 `l1.flyway_schema_history`） |
| 表数 | 5：`api_keys`、`backends`、`backend_models`、`backend_headers`、`usage` |
| 共享状态 | Redis：RPM 滑动窗口、日配额在途预扣、日成本预算计数（`gateway/core/ratelimit.py`，不可用时硬失败 503） |

## 2. 表与职责

| 表 | 职责 |
|---|---|
| `l1.api_keys` | Key 哈希/前缀/租户/限额（`rpm_limit` / `tpm_limit` / `daily_token_quota` / `daily_cost_budget_usd`）/状态（active/disabled/revoked，明文不落库） |
| `l1.backends` | 渠道主表：`name` PK、`type`、`base_url`、`api_key`、`api_key_env`、`priority`、`weight`、`timeout_s`、单价、`context_window`、`max_output_tokens`、`enabled` |
| `l1.backend_models` | 渠道模型明细（V5 从 `backends.models`/`model_map`/`model_types` 拆出）：`model_name`、`alias_name`、`model_type`（chat/embedding/rerank）、`context_window`、`max_output_tokens`、`is_active` |
| `l1.backend_headers` | 渠道专有请求头（V4/V5）：`backend_name` + `header_name` + `header_value`，唯一键 `(backend_name, header_name)` |
| `l1.usage` | 每笔请求用量与成本快照（只追加；`id BIGSERIAL`；含 `endpoint` 区分 chat/embeddings/rerank） |

## 3. 迁移与存储约定

- V1 建 `api_keys` / `backends` / `usage`；V2 加 `backends.weight`、`api_keys.tpm_limit`、`api_keys.daily_cost_budget_usd`；
  V3 加 `backends.context_window` / `max_output_tokens` / `model_types`、`usage.endpoint`；
  V4 加 `backends.extra_headers`；V5 删除 4 个 JSONB 列并拆出 `backend_models` / `backend_headers`。
- 应用启动执行 `Store.verify_schema()` 检查核心表存在（`api_keys` / `backends` / `usage`）；未迁移时提示执行 `./scripts/db-migrate.sh`。
- 每次操作使用 psycopg 连接池，`search_path` 固定为 `l1,public`；占位符 `%s`。
- 对外 `BackendRecord.models` / `model_map` / `model_types` / `extra_headers` 只是边界聚合视图，
  仓储层读写时与 `backend_models` / `backend_headers` 双向映射（对外 JSON 形状不变，DB 无 JSONB 列）。
- 限流/配额状态移到 Redis（共享、跨进程、TTL 自动清理），不再依赖单进程内存。
- 日聚合 `day` 使用 `left(ts, 10)`。

## 4. 保留与清理

长期运行建议按 `ts` 归档清理 `l1.usage` 超过 90 天的明细；Trace 在 `file` 模式写
`$AICODING_TRACE_DIR/trace.jsonl`，微服务/`db` 模式直写 PG `traces.spans` + `traces.span_attributes`。
