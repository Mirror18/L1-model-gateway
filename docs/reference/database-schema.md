# L1 模型网关 · 数据库设计（SQLite）

> 事实清单，DDL 与代码真相源为 `gateway/store/sqlite.py:Store.init_schema`。
> 配置与运行态所有权见 [`config.md`](config.md)；Trace 落盘与层间契约见 `../../ARCHITECTURE.md` §3.8。
> 审查日期：2026-12-27。

## 1. 概览

| 项 | 值 |
|---|---|
| 数据库 | SQLite（单文件，默认 `data/gateway.db`，支持 `:memory:` 测试） |
| 日志模式 | `PRAGMA journal_mode=WAL`（`:memory:` 时跳过） |
| 连接策略 | 每次操作独立连接，`timeout=5.0`，`sqlite3.Row`，事务 `commit`/`rollback` |
| 建表方式 | `CREATE TABLE IF NOT EXISTS` + `CREATE INDEX IF NOT EXISTS`，幂等；**无迁移框架（无 alembic）** |
| 表数 | 3：`api_keys`、`backends`、`usage` |

## 2. ER 与职责

```
api_keys (1) ──────< (N) usage          key_id -> api_keys.id（逻辑外键，不建 FK 约束）
backends (1) ──────< (N) usage          backend -> backends.name（逻辑外键，不建 FK 约束）
```

| 表 | 职责 | 写入/更新 |
|---|---|---|
| `api_keys` | Key 元数据与哈希、租户、限流与配额阈值、吊销状态 | `POST /admin/keys`、`DELETE /admin/keys/{id}`、CLI `keys` |
| `backends` | 运行态后端配置（seed 之后 DB 为真相源） | `check` seed、`PUT /admin/backends`、CLI `backends set` |
| `usage` | 每笔请求用量、成本快照、状态与错误（只追加） | 每次 `/v1/chat/completions` 结算（`gateway/core/usage.py:record_usage`） |

## 3. DDL（与 `Store.init_schema` 一致）

```sql
CREATE TABLE IF NOT EXISTS api_keys (
    id TEXT PRIMARY KEY,                       -- key_<hex>
    key_hash TEXT NOT NULL UNIQUE,             -- sha256(plaintext)
    prefix TEXT NOT NULL,                      -- 展示用前 12 字符
    tenant TEXT NOT NULL,
    name TEXT NOT NULL DEFAULT '',
    rpm_limit INTEGER NOT NULL DEFAULT 60,     -- <=0 视为不限
    daily_token_quota INTEGER NOT NULL DEFAULT 1000000,  -- <=0 视为不限
    status TEXT NOT NULL DEFAULT 'active',     -- active | revoked
    created_at TEXT NOT NULL,                  -- YYYY-MM-DDTHH:MM:SSZ (UTC)
    revoked_at TEXT
);

CREATE TABLE IF NOT EXISTS backends (
    name TEXT PRIMARY KEY,
    type TEXT NOT NULL DEFAULT 'openai',
    base_url TEXT NOT NULL,
    api_key TEXT NOT NULL DEFAULT '',          -- 明文显式密钥（建议改用 api_key_env）
    api_key_env TEXT NOT NULL DEFAULT '',
    models TEXT NOT NULL DEFAULT '[]',         -- JSON 数组文本
    model_map TEXT NOT NULL DEFAULT '{}',      -- JSON 对象文本
    priority INTEGER NOT NULL DEFAULT 100,
    timeout_s REAL NOT NULL DEFAULT 60.0,
    price_input_per_1m_usd REAL NOT NULL DEFAULT 0.0,
    price_output_per_1m_usd REAL NOT NULL DEFAULT 0.0,
    enabled INTEGER NOT NULL DEFAULT 1         -- 0/1 布尔
);

CREATE TABLE IF NOT EXISTS usage (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    ts TEXT NOT NULL,                          -- UTC ISO 秒
    trace_id TEXT NOT NULL,
    key_id TEXT NOT NULL,
    tenant TEXT NOT NULL,
    requested_model TEXT NOT NULL,
    upstream_model TEXT NOT NULL,
    backend TEXT NOT NULL,
    prompt_tokens INTEGER NOT NULL DEFAULT 0,
    completion_tokens INTEGER NOT NULL DEFAULT 0,
    latency_ms REAL NOT NULL DEFAULT 0.0,
    ttft_ms REAL,
    status TEXT NOT NULL DEFAULT 'ok',         -- ok | error
    error TEXT,
    cost_usd REAL NOT NULL DEFAULT 0.0,        -- 请求时单价快照，改价不回溯
    attempts INTEGER NOT NULL DEFAULT 1,
    stream INTEGER NOT NULL DEFAULT 0
);

CREATE INDEX IF NOT EXISTS idx_usage_ts ON usage(ts);
CREATE INDEX IF NOT EXISTS idx_usage_key_ts ON usage(key_id, ts);
CREATE INDEX IF NOT EXISTS idx_usage_tenant_ts ON usage(tenant, ts);
```

## 4. 字段字典与枚举

| 表.字段 | 类型 | 枚举/语义 |
|---|---|---|
| `api_keys.status` | TEXT | `active`（有效）、`revoked`（已吊销，实时查库立即 401） |
| `api_keys.key_hash` | TEXT UNIQUE | `sha256(plaintext)`；明文仅在 `POST /admin/keys` 或 `keys create` 响应出现一次；管理面 `public_dict()` 不含哈希与明文 |
| `api_keys.rpm_limit` / `daily_token_quota` | INTEGER | `<= 0` 表示不限；RPM 为内存滑窗，日配额按 UTC 自然日从 `usage` 聚合 `SUM(prompt_tokens + completion_tokens)` + 内存预扣 |
| `backends.models` / `model_map` | TEXT | JSON 序列化文本；`model_map` 键须 ⊆ `models`；`"*"` 通配所有模型 |
| `backends.enabled` | INTEGER | `1` 参与路由与 `/v1/models`，`0` 禁用 |
| `backends.api_key_env` | TEXT | 优先于 `api_key`；`resolved_api_key()` 读取环境变量 |
| `usage.status` | TEXT | `ok`、`error`（错误请求也落一行，成本 0，含 `error` 文本） |
| `usage.attempts` | INTEGER | 路由尝试次数（1 或 2；`max_attempts` 可配） |
| `usage.stream` | INTEGER | `0` 非流式、`1` 流式 |
| `usage.cost_usd` | REAL | `prompt/1e6*price_input + completion/1e6*price_output`，快照，改价不回溯 |
| `usage.ttft_ms` | REAL | 流式首字节延迟（毫秒），可空 |
| `usage.upstream_model` | TEXT | 经 `model_map` 改写后的上游模型名，与 `requested_model` 并存 |

日期格式统一为 UTC `YYYY-MM-DDTHH:MM:SSZ`，`usage` 查询按 `substr(ts, 1, 10)` 做自然日分组。

## 5. 写入与查询模式

- **鉴权**：每次请求 `SELECT ... FROM api_keys WHERE key_hash = ?` 实时查库（不缓存，保证吊销立即生效）。
- **Key 签发**：`sk-aic-<32hex>`，`INSERT api_keys` 仅存哈希与 `prefix`。
- **后端 seed**：`INSERT OR IGNORE INTO backends` 按 `name`，同名保留 DB 值；`replace_backends` 在同一事务内 `DELETE` + 全量 `INSERT`。
- **用量**：`record_usage` 追加 `usage` 行；鉴权/限流/参数拒绝也记 `status='error'` 行。
- **聚合查询**：`/admin/usage` 与 `/admin/costs` 按 `key_id` / `tenant` / `requested_model` / `backend` / `since` / `until` 过滤，
  `group_by ∈ {key, tenant, model, backend, day}`（`day = substr(ts, 1, 10)`），
  三个 `idx_usage_*` 索引分别服务时间范围、按 Key、按租户的查询。
- **冷却与 RPM 不落库**：内存状态，重启清零；日配额来自 `usage` 表，重启保留。

## 6. 保留、清理与迁移

- **无迁移框架**：schema 变更需手写 `ALTER TABLE` 并同步修改 `Store.init_schema`；`CREATE TABLE IF NOT EXISTS` 不自动升级旧表。
- **保留建议**：`usage.data` 与 `data/gateway.db` 均被 `.gitignore` 忽略，属本地运行态数据；
  长期运行建议按 `ts` 定期归档/清理超过 90 天的明细行（`DELETE FROM usage WHERE ts < ?`），
  归档前先导出 `/admin/usage` 或 `python -m gateway usage` 结果。
- **密钥卫生**：`api_key` 尽量用 `api_key_env` 引用环境变量；不要把明文 Key 写入 `backends.api_key` 后提交。
