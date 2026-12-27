# L1 模型网关 · HTTP API 参考

> 事实清单，无解说；原理见 [`../explanation/design.md`](../explanation/design.md)，错误码分类取舍见 `ARCHITECTURE.md` §3.2。
> 默认 `http://127.0.0.1:8100`；`GET /healthz` 免鉴权，其余路由均需鉴权。

## 鉴权规则

| 路由组 | 鉴权方式 |
|---|---|
| `/healthz` | 免鉴权 |
| `/v1/*` | `Authorization: Bearer <sk-aic-...>`（实时查 `api_keys` 表） |
| `/admin/*` | 设置 `admin_token` 时 `Authorization: Bearer <admin_token>`；未设置时仅允许 loopback（`127.0.0.1` / `::1`） |

## 端点总览

| 方法 | 路径 | 说明 |
|---|---|---|
| `GET` | `/healthz` | `200 {"status":"ok"}` |
| `GET` | `/v1/models` | 聚合所有 enabled 后端的对外模型名（去重排序） |
| `POST` | `/v1/chat/completions` | OpenAI 兼容对话补全（非流式 + SSE 逐块透传，支持 `tools`/`tool_calls` 透传） |
| `POST` | `/admin/keys` | 签发 Key（201，明文只返回一次；支持 rpm/tpm/日 token 配额/日成本预算） |
| `GET` | `/admin/keys` | 列出 Key（`?tenant=`，不含明文与哈希） |
| `PATCH` | `/admin/keys/{key_id}` | 启用/禁用 Key 或调整限流/配额/预算（status=active/disabled） |
| `DELETE` | `/admin/keys/{key_id}` | 吊销 Key（立即生效且不可恢复） |
| `GET` | `/admin/usage` | 用量明细或按 `group_by` 聚合 |
| `GET` | `/admin/costs` | 成本聚合（默认 `group_by=day`） |
| `GET` | `/admin/backends` | 后端列表（含内存冷却状态，不含明文密钥） |
| `POST` | `/admin/backends` | 动态新增上游渠道（201；写入 PG 并原子热重载路由池） |
| `PATCH` | `/admin/backends/{name}` | 部分更新渠道（含启用/禁用、权重、模型映射）；热重载 |
| `DELETE` | `/admin/backends/{name}` | 移除渠道并热重载 |
| `POST` | `/admin/backends/{name}/test` | 连通性即时探测，返回 `ok / latency_ms / models / error` |
| `GET` | `/admin/backend-presets` | 内置渠道模板（OpenAI / Anthropic / Gemini / DeepSeek / 中转 / 本地 L0） |
| `GET` | `/admin/routing` | 当前故障转移/冷却/重试策略与健康/冷却渠道分组 |
| `PATCH` | `/admin/routing` | 在线调整 `allowed_fails / fail_window_s / cooldown_s / max_attempts`（运行期生效） |
| `PUT` | `/admin/backends` | 以数组原子替换全部后端配置并刷新路由客户端 |
| `GET` | `/admin/traces` | 流式倒序读取 `$AICODING_TRACE_DIR/*.jsonl`；支持 `limit`(1–1000)/`offset`/`trace_id`/`layer`/`status`/`kind` 过滤分页 |
| `GET` | `/admin/traces/{trace_id}/tree` | 按 `span_id`/`parent_id` 重组 Span 调用树（甘特瀑布流数据源）；不存在 404 `trace_not_found` |

## `POST /v1/chat/completions` 处理顺序

```
Bearer 鉴权 401 → RPM/TPM/日成本预算/日配额检查与预扣 429 → 路由选后端（跳过冷却中的；同优先级按 weight 轮转）
  → 调后端（可用性失败回退 1 级，最多 2 次尝试）
  → 结算：释放预扣 + 记录 usage/cost → 写 Trace → 返回（流式逐块透传）
```

- 流式透传时不整段缓冲；客户端未带 `stream_options.include_usage` 时网关内部注入
  `stream_options={"include_usage": true}` 采集准确 usage，仅含 usage 的末 chunk **不转发**给未请求它的客户端。
- 流式响应一旦向客户端发出首个字节后不再回退；回退只发生在首字节之前。
- 透传/生成 `X-Trace-Id`（并透传到后端）；服务端每请求追加一条 `layer="L1", kind="llm"` 事件到 `$AICODING_TRACE_DIR/trace.jsonl`。
- 非流式成功响应带 `X-Cost-Usd` 响应头（8 位小数，由 L1 按后端单价计算，上层可直接复用，避免重复维护单价表）。

## 管理端点参数

- `/admin/keys` 创建请求体：`tenant`(必填)、`name`、`rpm_limit`(默认 60)、`tpm_limit`(默认 0=不限)、
  `daily_token_quota`(默认 1000000)、`daily_cost_budget_usd`(默认 0=不限)；
  响应含 `key` 明文、`id`、`prefix`、`tenant`、`rpm_limit`、`tpm_limit`、`daily_token_quota`、
  `daily_cost_budget_usd`、`status`、`created_at`。
- `PATCH /admin/keys/{id}` 可改 `status`（`active` / `disabled`）与 `rpm_limit` / `tpm_limit` /
  `daily_token_quota` / `daily_cost_budget_usd`；已吊销 Key 返回 409 `key_revoked`。
- 渠道字段：`name`、`type`（`openai | openai_compat | anthropic | gemini | deepseek | l0`）、
  `base_url`、`api_key`、`api_key_env`、`models`、`model_map`、`priority`（小值优先）、`weight`（同优先级加权轮转权重）、
  `timeout_s`、`price_input_per_1m_usd`、`price_output_per_1m_usd`、`enabled`。管理面响应不返回明文 `api_key`。
- `POST /admin/backends/{name}/test` 返回 `{name, ok, latency_ms, models, error?, status_code?}`（200）。
- `/admin/usage`、`/admin/costs` 过滤参数：`key_id`、`tenant`、`model`、`backend`、`since`、`until`；
  `group_by` ∈ `key | tenant | model | backend | day`；`/admin/usage` 另支持 `limit`(1–1000，默认 100)、`offset`(默认 0)。
  响应含 `summary`（token 数、成本、请求数等），明细响应含 `items`，聚合响应含 `rows`。
- `PUT /admin/backends` 请求体为 `BackendUpsert` 数组，字段与 `BackendRecord` 一致；
  400 `invalid_backend_config` 表示校验失败或重名。

## Trace 查询端点

- `GET /admin/traces` 返回 `{items, limit, offset, returned, has_more, files}`；`items` 按文件 mtime 倒序 + 文件内行倒序产出，
  遇非法 JSON 行跳过；多文件按 `mtime_ns` 倒序拼接。
- `GET /admin/traces/{trace_id}/tree` 返回 `{trace_id, summary, tree}`：
  - `summary`：`span_count / root_count / layers / status(ok|error) / error_count / started_at / finished_at /
    total_latency_ms / total_cost_usd / total_input_tokens / total_output_tokens / errors[]`；
  - 每个节点：`span_id/parent_id/layer/kind/name/model/status/error/ts/latency_ms/start_offset_ms/end_offset_ms/
    input_tokens/output_tokens/cost_usd/attrs/depth/children[]`，根节点按 `start_offset_ms` 排序；
  - 孤儿节点（parent 缺失）提升为根；互相引用的环会被断开择优提升为根，不会无限递归。

## 错误体与错误码

统一 OpenAI 风格错误体（上游 4xx 不回退时原样透传原始错误体）：

```json
{"error": {"message": "...", "type": "...", "code": "..."}}
```

| HTTP | `code` | 场景 |
|---:|---|---|
| 401 | `invalid_api_key` | 缺/错/已吊销/已禁用客户端 Key |
| 401 | `admin_unauthorized` | 管理面主令牌缺失或不匹配 |
| 403 | `admin_token_required` | 未配 `admin_token` 且非 loopback 访问 `/admin/*` |
| 400 | `invalid_request` | 客户端请求参数错误 |
| 400 | `invalid_backend_config` | 后端配置校验失败（type/weight/models/model_map 等） |
| 409 | `backend_exists` | `POST /admin/backends` 名称已存在 |
| 400 | `invalid_routing_config` | `PATCH /admin/routing` 参数越界 |
| 404 | `backend_not_found` | `PATCH/DELETE/test /admin/backends/{name}` 渠道不存在 |
| 404 | `key_not_found` | `DELETE/PATCH /admin/keys/{key_id}` 找不到 Key |
| 409 | `key_revoked` | 已吊销 Key 不可重新启用 |
| 404 | `model_not_found` | 无任何 enabled 候选后端命中请求模型 |
| 404 | `trace_not_found` | `/admin/traces/{trace_id}/tree` 查不到该链路事件 |
| 408 | `upstream_client_error` | 上游 408（可回退失败分类之一） |
| 429 | `rate_limit_exceeded` | 每 Key 滑动窗口 RPM 超限（带 `Retry-After`） |
| 429 | `quota_exceeded` | 当日 token 配额（含预扣）超限 |
| 429 | `tpm_limit_exceeded` | 最近 60 秒 usage token 用量达到 `tpm_limit` |
| 429 | `budget_exceeded` | 当日累计成本达到 `daily_cost_budget_usd` |
| 429 | `upstream_rate_limited` | 最后一次上游尝试为 429 |
| 400/404/422 | 上游原始错误体 | 上游客户端错误，不回退、原样透传 |
| 502 | `backend_auth_error` | 上游 401/403（后端凭据问题，回退后仍全失败） |
| 502 | `all_backends_failed` | 候选后端全部不可用 |

其他错误分类见 `gateway/core/router.py:GatewayError` 与 `gateway/api/errors.py`。
