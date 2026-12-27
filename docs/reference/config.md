# L1 模型网关 · 配置参考

> 事实清单；配置类与校验逻辑见 `gateway/config.py`，示例见 `docs/config.example.toml`（保持原位，被测试引用）。
> 后端与 Key 的运行态真相源是 PostgreSQL（`l1` schema，Flyway 迁移 `migrations/`）；TOML 仅在启动时 seed 后端。

## TOML 结构

### `[server]`

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `host` | str | `"127.0.0.1"` | 监听地址 |
| `port` | int | `8100` | 监听端口，校验 `0 < port < 65536` |
| `database_url` | str | `"postgresql://aicoding:aicoding@127.0.0.1:55432/aicoding"` | PostgreSQL 连接串 |
| `db_schema` | str | `"l1"` | 本层 schema |
| `redis_url` | str | `"redis://127.0.0.1:6379/0"` | Redis（限流/配额共享状态） |
| `trace_dir` | str | `"./traces"` | Trace JSONL 目录 |
| `admin_token` | str | `""` | 管理面主令牌；留空则 `/admin/*` 仅允许 loopback |

### `[limits]`

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `default_reserve_tokens` | int | `512` | 未提供 `max_tokens` 时的配额预扣量，必须 > 0 |
| `rpm_window_s` | int | `60` | 每 Key 内存滑窗秒数，必须 > 0 |

### `[routing]`

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `allowed_fails` | int | `3` | `fail_window_s` 内可回退失败达此数即进入冷却，必须 > 0 |
| `fail_window_s` | int | `60` | 失败计数窗口（秒） |
| `cooldown_s` | int | `60` | 冷却时长（秒） |
| `max_attempts` | int | `2` | 最多尝试候选数（2 = 1 级回退），必须 ≥ 1 |

### `[[backends]]`

| 字段 | 类型 | 默认 | 说明 |
|---|---|---|---|
| `name` | str | — | 必填、唯一 |
| `type` | str | `"openai"` | `openai` / `openai_compat` / `anthropic` / `gemini` / `deepseek` / `l0`；除 `anthropic` 外均走 OpenAI 兼容协议 |
| `base_url` | str | `""` | 必须是 `http://` 或 `https://` |
| `api_key` | str | `""` | 显式密钥（优先用 `api_key_env`） |
| `api_key_env` | str | `""` | 环境变量名；解析优先级：环境变量 > `api_key` |
| `models` | list[str] | `[]` | 非空、不可重复；支持 `"*"` 通配 |
| `model_map` | dict[str,str] | `{}` | 对外名 → 上游名；键必须是 `models` 子集 |
| `priority` | int | `100` | 升序优先（小值先试），不可为负 |
| `weight` | int | `1` | 同优先级渠道的加权轮转权重，必须 >= 1 |
| `timeout_s` | float | `60.0` | 必须 > 0 |
| `price_input_per_1m_usd` | float | `0.0` | 输入单价（USD / 1M token），不可为负 |
| `price_output_per_1m_usd` | float | `0.0` | 输出单价，不可为负 |
| `enabled` | bool | `true` | 是否参与路由与 `/v1/models` 聚合 |

## 路径解析与环境变量

`GatewayConfig.load(path?)` 的 path 顺序：显式参数 > `AICODING_GATEWAY_CONFIG` > `./gateway.toml`（存在才读）。
显式路径或环境变量指定的文件不存在时抛 `ConfigError`；默认路径不存在返回默认配置。

| 环境变量 | 覆盖字段 |
|---|---|
| `AICODING_GATEWAY_CONFIG` | TOML 配置路径 |
| `AICODING_GATEWAY_HOST` | `server.host` |
| `AICODING_GATEWAY_PORT` | `server.port`（非整数抛 `ConfigError`） |
| `AICODING_L1_DATABASE_URL` | `server.database_url`（兜底 `AICODING_DATABASE_URL`） |
| `AICODING_L1_DB_SCHEMA` | `server.db_schema` |
| `AICODING_REDIS_URL` | `server.redis_url` |
| `AICODING_TRACE_DIR` | `server.trace_dir`（同时影响 Trace 落盘） |
| `AICODING_ADMIN_TOKEN` | `server.admin_token` |

## 校验规则汇总

`validate_config` / `validate_backend`：端口范围、限额正数、后端名唯一、type ∈ 支持集合、weight >= 1、
`base_url` 协议、models 非空且无重复、`model_map` 键 ⊆ models、`timeout_s > 0`、`priority >= 0`、单价非负。
非法抛 `ConfigError`；`PUT /admin/backends` 复用 `validate_backend` 并返回 400 `invalid_backend_config`。

## TOML 与 DB 所有权

- `python -m gateway check`：`Store.verify_schema()` 校验 Flyway 已迁移；`seed_backends` 以 `ON CONFLICT (name) DO NOTHING` 仅插入 DB 中不存在的后端名，**同名保留 DB 值**。
- seed 之后 DB 是运行态真相源；改后端用 `PUT /admin/backends`（原子替换）或 `python -m gateway backends set`。
- 冷却状态在内存（重启清零）；RPM/配额预扣在 Redis 共享；TPM 与日成本预算按 PostgreSQL `usage` 表实时统计；
- 动态渠道管理：`POST/PATCH/DELETE /admin/backends*` 写入 PG 后原子 `router.refresh()` 热重载；内置模板见 `gateway/presets.py`。

表结构详见 [`database-schema.md`](database-schema.md)。
