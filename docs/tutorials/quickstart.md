# L1 · 快速上手：启动网关并发出首次请求

> 前置：Python 3.12、已安装 `requirements.txt`；若要用 L0 后端，先按 L0 `docs/tutorials/quickstart.md` 启动 `:8000`。
> 配置字段见 [`../reference/config.md`](../reference/config.md)。

## 1. 准备配置并检查

```bash
cd /home/mirror/projects/dev/aicoding/L1-model-gateway
cp docs/config.example.toml gateway.toml
.venv/bin/python -m gateway check --config gateway.toml
```

`check` 校验 TOML、创建 SQLite 三张表（`data/gateway.db`，WAL）、把 TOML 后端 seed 进 DB（同名保留 DB 值），
输出 JSON 摘要。

## 2. 启动服务

```bash
.venv/bin/python -m gateway serve --host 127.0.0.1 --port 8100 --config gateway.toml
```

## 3. 签发 API Key

```bash
.venv/bin/python -m gateway keys create --tenant demo --rpm 60 --daily-quota 1000000
# 明文 key 只输出一次；导出为环境变量
export AICODING_GATEWAY_KEY='sk-aic-...'
```

## 4. 首次调用与流式请求

```bash
curl -s http://127.0.0.1:8100/healthz
curl -s http://127.0.0.1:8100/v1/models -H "Authorization: Bearer $AICODING_GATEWAY_KEY"
curl -s http://127.0.0.1:8100/v1/chat/completions \
  -H "Authorization: Bearer $AICODING_GATEWAY_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-0.6b","messages":[{"role":"user","content":"你好"}],"stream":false}'
```

响应头含 `X-Trace-Id`；事件追加到 `./traces/trace.jsonl`（`layer="L1"`）。

## 5. 查看用量与成本

```bash
.venv/bin/python -m gateway usage --tenant demo --group-by day
.venv/bin/python -m gateway costs --group-by backend
```

## 6. 管理面鉴权

`/admin/*` 默认仅允许 loopback；公网部署必须设置 `AICODING_ADMIN_TOKEN`，并用
`Authorization: Bearer <admin_token>` 访问管理 API。

## 下一步

- 签发与吊销 Key：[`../how-to/issue-manage-keys.md`](../how-to/issue-manage-keys.md)
- 配置后端与回退：[`../how-to/configure-backends.md`](../how-to/configure-backends.md)
- 用量与成本查询：[`../how-to/query-usage-and-costs.md`](../how-to/query-usage-and-costs.md)
