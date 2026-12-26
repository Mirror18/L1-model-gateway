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

## 2026-12-26 · 成熟网关项目调研（借鉴设计依据）

调研方式：`curl` 读取 GitHub raw README / LiteLLM 官方文档页 / one-api 源码（本机外网可达，GitHub API 匿名限流 403，
未使用 API）。完整对照见 `docs/references.md`。

| 项目 | 实测/读取到的具体机制 |
|---|---|
| LiteLLM Proxy | `model_list` 中 `model_name`（对外收到名）与 `litellm_params.model`（发上游名）分离；`router_settings.allowed_fails: 3` 在 `cooldown_time` 内失败达阈值即冷却部署；`fallbacks` 按 model group 映射；`num_retries`；`model_group_alias`；`general_settings.master_key`；virtual key 有 `rpm_limit` / `tpm_limit` / `max_budget` / `budget_duration`，`/key/generate` 签发；spend log 记录 `model_group` 与实际服务部署 |
| one-api 源码 | `model/channel.go`：Channel 字段含 `priority`、`weight`、`model_mapping`、`base_url`、`status`（enabled=1 / manually_disabled=2 / auto_disabled=3）、`response_time`；`middleware/distributor.go`：按模型选渠道、无可用渠道 503、设置 model mapping 与上游 Key；`controller/relay.go` `shouldRetry`：429→true、5xx→true、400→false、2xx→false、其余→true，重试换渠道且跳过上次失败渠道；`model/token.go`：`PreConsumeTokenQuota`（余量不足拒绝并预扣）、`PostConsumeTokenQuota`（按实际多退少补），`UnlimitedQuota` 开关 |
| new-api | README：模型映射（model mappings）、渠道优先级与权重、重试、渠道亲和、多上游 Key；配额/订阅/用量日志/缓存计费/表达式分层定价 |
| Portkey Gateway | README：config-driven `retry`（最多 5 次、指数退避）与 `fallbacks`（可按错误触发）、loadbalance、streaming proxy、usage analytics |
| Envoy AI Gateway | README：OpenAI 兼容路由器；凭证/路由/配额/failover/usage attribution 集中在网关 |
| Helicone | README：代理式异步日志、cost & latency tracking、开源 LLM 价格库（300+ 模型） |

结论：上述项目的功能交集 = 本项目 BOUNDARY 的 6 项 MVP；企业级能力（多租户计费、控制面、插件、分布式限流）
均为 BOUNDARY 非目标。已把 9 项可低成本借鉴的机制写入 `ARCHITECTURE.md` / `docs/design.md`（见 `docs/references.md` §2）。

## 2026-12-25 · 父仓库层间契约（参考事实）

- 端口约定：L1 = `8100`；L0 = `8000`。
- 上层接入变量：`AICODING_GATEWAY_URL=http://127.0.0.1:8100/v1`、`AICODING_GATEWAY_KEY`。
- Trace：`$AICODING_TRACE_DIR`（默认 `./traces/`）JSONL；事件字段 `ts/trace_id/span_id/parent_id/layer/kind/name/model/input_tokens/output_tokens/cost_usd/latency_ms/status/error/attrs`。
- 管理 API：`/admin/keys`、`/admin/usage`、`/admin/costs`、`/admin/backends`。
