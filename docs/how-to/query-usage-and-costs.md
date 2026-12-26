# L1 · 查询用量与成本

> 目标：按租户/Key/模型/后端/时间过滤用量明细与聚合，查看成本快照，理解口径。
> 事实清单见 [`../reference/api.md`](../reference/api.md) 与 [`../reference/database-schema.md`](../reference/database-schema.md)。

## CLI 查询

```bash
.venv/bin/python -m gateway usage --tenant demo --since 2026-12-27T00:00:00Z --limit 50
.venv/bin/python -m gateway usage --group-by day
.venv/bin/python -m gateway costs --group-by backend
```

公共过滤参数：`--key-id`、`--tenant`、`--model`（对应 `requested_model`）、`--backend`、`--since`、`--until`。
`--group-by` ∈ `key | tenant | model | backend | day`（`day = substr(ts, 1, 10)`，UTC 自然日）。
`usage` 不带 `--group-by` 返回 `items` 明细（支持 `limit` 1–1000 / `offset`），带 `--group-by` 返回 `rows` 聚合。

## 管理 API 查询

```bash
curl -s 'http://127.0.0.1:8100/admin/usage?tenant=demo&group_by=day' \
  -H "Authorization: Bearer $AICODING_ADMIN_TOKEN"
curl -s 'http://127.0.0.1:8100/admin/costs?group_by=backend' \
  -H "Authorization: Bearer $AICODING_ADMIN_TOKEN"
```

响应均含 `summary`（总 token 数、总 `cost_usd`、请求数等）；`/admin/costs` 另含 `total_cost_usd` 与 `rows`。

## 口径说明

- `usage` 表**只追加**，成功与错误请求都会落行（`status='ok'|'error'`，错误行 `cost_usd=0`，`error` 含 `code: message`）；
- `prompt_tokens` / `completion_tokens` 来自上游响应或流式 `usage` chunk；
  网关在客户端未要求 `include_usage` 时仍内部注入该参数采集 usage，但不把 usage chunk 转发给客户端；
- `cost_usd = prompt/1e6 * price_input_per_1m_usd + completion/1e6 * price_output_per_1m_usd`，
  使用请求时后端单价快照，后续改价不回溯；
- `ttft_ms` 仅流式有值；`attempts` 记录路由尝试次数；`upstream_model` 为经 `model_map` 改写后的模型名；
- 日配额按 UTC 自然日聚合 `SUM(prompt_tokens + completion_tokens)`，并叠加内存预扣（在途请求）。

## 保留与清理

`data/gateway.db` 与 `traces/` 均被 `.gitignore` 忽略。长期运行可按 `ts` 归档/清理超过 90 天的 `usage` 明细
（先导出所需报表再 `DELETE FROM usage WHERE ts < ?`）。无自动清理任务。
