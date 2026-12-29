# L1 · 签发与管理 API Key

> 目标：创建租户 Key、设置限流与日配额、实时吊销，并理解明文 Key 的安全边界。
> 原理见 [`../explanation/design.md`](../explanation/design.md) §4；表结构见 [`../reference/database-schema.md`](../reference/database-schema.md)。

## 签发

```bash
.venv/bin/python -m gateway keys create --tenant demo --name "demo-cli" \
  --rpm 60 --daily-quota 1000000
```

或管理 API（需 admin token / loopback）：

```bash
curl -s -X POST http://127.0.0.1:8100/admin/keys \
  -H 'Content-Type: application/json' \
  -d '{"tenant":"demo","name":"demo-cli","rpm_limit":60,"daily_token_quota":1000000}'
```

响应包含 `key` 明文 **`sk-aic-<32hex>`**，只在此时返回一次；DB 只存 `sha256(plaintext)` 与 `prefix`（前 12 字符）。

## 列出与吊销

```bash
.venv/bin/python -m gateway keys list --tenant demo
.venv/bin/python -m gateway keys revoke key_<id>
```

对应 `GET /admin/keys?tenant=demo`、`DELETE /admin/keys/{key_id}`（找不到返回 404 `key_not_found`）。
每次请求都实时查库校验，`status='revoked'` 或无记录立即返回 401 `invalid_api_key`，无需等待缓存过期。

## 限流与配额行为

| 限制 | 实现 | 超限响应 |
|---|---|---|
| RPM | 每 Key 单进程内存滑动窗口（`limits.rpm_window_s`，默认 60s） | 429 `rate_limit_exceeded` + `Retry-After` |
| 每日 token 配额 | UTC 自然日 `usage` 表聚合 + 内存预扣（缺省按 `limits.default_reserve_tokens=512`，不超过配额本身） | 429 `quota_exceeded` |

`rpm_limit <= 0` 或 `daily_token_quota <= 0` 视为不限。请求在调用后端**之前**做检查，
完成后在 `finally` 释放预扣并按实际 usage 记账，防止并发大请求超卖。RPM 走 Redis 滑窗（TTL 自动过期），日配额来自 PG `l1.usage` 聚合不丢。

## 安全注意

- 禁止把明文 Key 写入 DB、日志或 Trace；管理面输出只含 `id` / `prefix` 等 `public_dict()` 字段；
- 鉴权失败也会写 `status='error'` 的 usage 行与 Trace（`attrs.error_code='invalid_api_key'`）便于排障。
