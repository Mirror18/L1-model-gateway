# L1 · 配置后端、模型映射与回退

> 目标：把 L0 / Ollama / 云端 OpenAI 兼容后端接入网关，设置 `model_map`、优先级、冷却与单价。
> 原理见 [`../explanation/design.md`](../explanation/design.md) §2–§3；字段表见 [`../reference/config.md`](../reference/config.md)。

## 1. 通过 TOML seed 初始后端

复制 `docs/config.example.toml` 为 `gateway.toml`，按需启用 `[[backends]]`，然后：

```bash
.venv/bin/python -m gateway check --config gateway.toml
```

`seed_backends` 使用 `INSERT OR IGNORE`：仅插入 DB 中不存在的后端名，**同名保留 DB 值**。
seed 之后 DB 是运行态真相源，TOML 不再覆盖已有后端。

## 2. 运行时替换后端

```bash
.venv/bin/python -m gateway backends list
.venv/bin/python -m gateway backends set backends.json
```

或 `PUT /admin/backends`（请求体为数组）原子替换全部后端并刷新路由客户端。校验失败（重名、非法 `base_url`、
`model_map` 键不在 `models` 中等）返回 400 `invalid_backend_config`，不写入 DB。

## 3. 模型名映射与优先级

- 候选后端 = `enabled=1` 且 `models` 命中请求的 `model`（支持 `"*"` 通配），按 `priority` 升序；
- `model_map = { "对外名" = "上游名" }` 命中后改写发给后端的 `model`；`usage` 同时记录
  `requested_model` 与 `upstream_model`；
- `GET /v1/models` 聚合所有 enabled 后端的对外模型名（去重排序）。

## 4. 回退与冷却

- 可回退：连接错误 / 超时 / 上游 408 / 429 / 5xx / 上游 401、403（后端凭据问题，统一转 502 `backend_auth_error`）；
- 不回退：其他 4xx（400/404/422）→ 原样透传状态码与错误体；流式首字节发出后不再回退；
- 不对同一后端重试；`routing.max_attempts=2` 即最多 1 级回退；
- 冷却：`fail_window_s=60` 内可回退失败达 `allowed_fails=3` 次后冷却 `cooldown_s=60` 秒；
  冷却中排到候选末尾但不删除（全部冷却仍按 priority 尝试）；成功即清空失败计数与冷却。
  `GET /admin/backends` 返回内存冷却状态 `cooldown_remaining_s` / `failing_count`，不落库。

## 5. 密钥与单价

- 优先 `api_key_env` 引用环境变量，避免明文入库；管理面只返回 `has_api_key`；
- `price_input_per_1m_usd` / `price_output_per_1m_usd` 在请求时快照进 `usage.cost_usd`，改价不回溯历史。
