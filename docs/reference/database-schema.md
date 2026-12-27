# L1 模型网关 · 数据库设计（PostgreSQL schema `l1`）

> 事实清单，DDL 真相源为 `migrations/V1__init_schema.sql`（Flyway 管理）。
> 所有层共用一个 PostgreSQL 库 `aicoding`，本层独占 schema `l1`；连接搜索路径 `l1,public`。
> 审查日期：2026-12-27。

## 1. 概览

| 项 | 值 |
|---|---|
| 数据库 | PostgreSQL 17（`pgvector/pgvector` 镜像），共享库 `aicoding`，schema `l1` |
| 访问方式 | `gateway/store/postgres.py:Store`，同步 psycopg3 `ConnectionPool`，schema 由 Flyway 迁移 |
| 迁移 | Flyway `flyway-l1`（`V1__init_schema.sql` + `V2__channels_weight_and_key_limits.sql`；历史表 `l1.flyway_schema_history`） |
| 表数 | 3：`api_keys`、`backends`、`usage` |
| 共享状态 | Redis：RPM 滑动窗口、日配额在途预扣（`gateway/core/ratelimit.py`） |

## 2. 表与职责

| 表 | 职责 |
|---|---|
| `l1.api_keys` | Key 哈希/前缀/租户/限额（rpm/tpm/日 token/日成本预算）/状态（active/disabled/revoked，明文不落库） |
| `l1.backends` | 运行态渠道配置；TOML seed 后 DB 为真相源；`models`/`model_map` 为 JSONB；`weight` 为同优先级加权轮转权重 |
| `l1.usage` | 每笔请求用量与成本快照（只追加；`id BIGSERIAL`） |

## 3. 关键变化（相对旧 SQLite 版）

- `INTEGER AUTOINCREMENT` → `BIGSERIAL`；`enabled`/`stream` → `BOOLEAN`；JSON 文本 → `JSONB`。
- 应用启动执行 `Store.verify_schema()` 检查三张表存在；未迁移时提示执行 `./scripts/db-migrate.sh`。
- 每次操作使用 psycopg 连接池，`search_path` 固定为 `l1,public`；占位符 `%s`。
- 限流/配额状态移到 Redis（共享、跨进程、TTL 自动清理），不再依赖单进程内存。
- 日聚合 `day` 使用 `left(ts, 10)`。
- V2 新增：`l1.backends.weight INTEGER NOT NULL DEFAULT 1`、`l1.api_keys.tpm_limit INTEGER NOT NULL DEFAULT 0`、`l1.api_keys.daily_cost_budget_usd DOUBLE PRECISION NOT NULL DEFAULT 0.0`。

## 4. 保留与清理

长期运行建议按 `ts` 归档清理 `l1.usage` 超过 90 天的明细；Trace 仍在 `$AICODING_TRACE_DIR/trace.jsonl`。
