# L1 模型网关 · 实测事实与发现

> 只记实测事实与数字（带日期、命令、结果），不写推测。配置/环境变化就地更新。

## 2026-12-26 · P0 环境勘察

| 项 | 命令 | 实测结果 |
|---|---|---|
| Python | `python3 --version` | Python 3.12.16（pyenv shim），pip 25.0.1 |
| 系统 site-packages | `python3 -c "importlib.util.find_spec(...)"` | fastapi / uvicorn / httpx / pydantic / yaml / pytest / redis 均 **未安装**；sqlite3 可用（标准库） |
| L0 子项目 venv | `ls L0-inference-engine/.venv/bin/python` | 存在（L1 不复用，网关不需要 torch） |
| L0 引擎运行态 | `curl :8000/healthz`、`curl :8000/v1/models` | 运行中：`{"status":"ok"}`；模型 `qwen3-0.6b`（owned_by `l0`） |
| L0 流式 usage 支持 | `grep include_usage L0-inference-engine/l0/api/app.py` | 支持 `stream_options.include_usage`，末 chunk 带 `usage` |
| Ollama | `which ollama`、`curl :11434/api/tags` | 未安装、端口无响应 → 本机不可作真实后端；路由验收用 stub |
| 云端 API 凭据 | `env \| grep -iE 'openai\|api_key\|ollama\|AICODING'` | 未设置任何云端 API Key；`AICODING_*` 环境变量未设置（用默认值） |
| 父仓库状态 | `cd .. && git status --short` | clean；父仓库 `.gitignore` 忽略 `/L[0-5]-*/*` 仅放行 `BOUNDARY.md` |
| 磁盘 | `df -h .` | 853G 可用 |

## 2026-12-25 · 父仓库层间契约（参考事实）

- 端口约定：L1 = `8100`；L0 = `8000`。
- 上层接入变量：`AICODING_GATEWAY_URL=http://127.0.0.1:8100/v1`、`AICODING_GATEWAY_KEY`。
- Trace：`$AICODING_TRACE_DIR`（默认 `./traces/`）JSONL；事件字段 `ts/trace_id/span_id/parent_id/layer/kind/name/model/input_tokens/output_tokens/cost_usd/latency_ms/status/error/attrs`。
- 管理 API：`/admin/keys`、`/admin/usage`、`/admin/costs`、`/admin/backends`。
