# L1 模型网关 · 成熟项目借鉴对照

> 日期：2026-12-26。调研方式：直接读取各项目 GitHub 仓库 README、LiteLLM 官方文档页、
> one-api 源码（`middleware/distributor.go`、`controller/relay.go`、`model/token.go`、`model/channel.go`）。
> 本文回答「每个设计决策借自哪里、放弃了什么、为什么」，供后续迭代时回查。

## 1. 参考项目清单

| 项目 | 语言/形态 | 调研到的关键机制 |
|---|---|---|
| [BerriAI/litellm](https://github.com/BerriAI/litellm)（Proxy） | Python / FastAPI | `model_list` 中 `model_name`（对外模型名）与 `litellm_params.model`（上游模型名）分离；`router_settings` 的 `fallbacks`、`allowed_fails`（默认 3）触发 cooldown、`cooldown_time`、`num_retries`、`model_group_alias`；`general_settings.master_key` 管理主令牌；virtual key 的 `rpm_limit` / `tpm_limit` / `max_budget` / `budget_duration`；spend tracking 按模型单价计费并在 spend log 里同时记 `model_group` 与实际部署 |
| [songquanpeng/one-api](https://github.com/songquanpeng/one-api) | Go | 渠道字段 `priority` / `weight` / `model_mapping` / `status`（enabled / manually_disabled / auto_disabled） / `response_time`；`Distribute()` 按模型选渠道、无可用渠道返回 503；`shouldRetry()`：429 与 5xx 重试、400 不重试、其余默认重试，重试时换渠道并跳过刚失败的渠道；`PreConsumeTokenQuota` 先查余量并预扣、`PostConsumeTokenQuota` 按实际结算多退少补；`monitor.ShouldDisableChannel` 致命错误自动禁用渠道 |
| [Calcium-Ion/new-api](https://github.com/Calcium-Ion/new-api) | Go | 在 one-api 之上明确「模型映射、渠道优先级与权重、重试、渠道亲和、多上游 Key、配额、用量日志、缓存计费、分层定价」 |
| [Portkey-AI/gateway](https://github.com/Portkey-AI/gateway) | TS | 配置驱动的 `retry`（最多 5 次、指数退避）与 `fallbacks`（可按状态码/错误类型触发）、loadbalance、流式代理、usage analytics |
| [envoyproxy/ai-gateway](https://github.com/envoyproxy/ai-gateway) | Go / Envoy | OpenAI 兼容路由器；凭证、路由、配额（quota）、故障转移（failover）、用量归属（usage attribution）集中在网关；基于 token 的限流 |
| [Helicone/helicone](https://github.com/Helicone/helicone) | TS | 代理式异步日志、按成本/延迟维度分析、公开的 LLM 价格库 |

> 观察：这些项目的**最小共识**就是本层 BOUNDARY 的 6 件事（OpenAI 兼容入口、多后端按模型路由、
> Key 鉴权、限流配额、用量与成本、失败回退）。差异在于企业级能力（多租户计费、控制面、插件、分布式限流），
> 均被本项目 BOUNDARY 列为非目标。

## 2. 采纳的借鉴（已写入 `ARCHITECTURE.md` / `docs/design.md`）

| # | 采纳项 | 来源 | 落到本项目的形态 |
|---|---|---|---|
| 1 | **对外模型名 vs 上游模型名分离** | LiteLLM `model_name` vs `litellm_params.model`；one-api `model_mapping` | 后端配置 `models`（对外可请求的名字）+ 可选 `model_map = {对外名: 上游名}`；`usage` 同时记 `requested_model` / `upstream_model`，Trace 的 `model` 记对外名、`attrs.upstream_model` 记实际名 |
| 2 | **失败阈值触发冷却（cooldown）** | LiteLLM `allowed_fails` + cooldown；one-api auto-disable 渠道 | `[routing] allowed_fails=3`、`fail_window_s=60`、`cooldown_s=60`：窗口内失败达阈值则内存冷却，冷却期间候选排序跳过；**全部后端都在冷却时仍按 priority 尝试**，不硬失败 |
| 3 | **回退触发条件按状态码分类** | one-api `shouldRetry()`；Portkey 按错误码触发 fallback | 连接错误 / 超时 / 408 / 429 / 5xx / 上游 **401/403**（后端凭据错，属后端问题）→ 可回退；其他 4xx（400/404/422）是客户端错误 → 不回退、原样透传 |
| 4 | **重试换后端且跳过刚失败的渠道** | one-api relay 重试循环 | 不回退到同一后端；MVP 最多 2 次尝试（1 级回退），不重试同一后端 |
| 5 | **配额预扣 + 完成后结算** | one-api `PreConsume` / `PostConsume` | 请求前按 `max_tokens`（缺省 `limits.default_reserve_tokens`，并限制在配额内）在内存预留在途 token，完成后释放并按实际 usage 记账，防止并发大请求批量超卖 |
| 6 | **管理主令牌 + 虚拟 Key** | LiteLLM `master_key` + `/key/generate`；one-api token | `[server] admin_token`（env `AICODING_ADMIN_TOKEN`）保护 `/admin/*`；`/admin/keys` 签发虚拟 Key，限额字段为 `rpm_limit` + `daily_token_quota`（<=0 视为不限），明文只返回一次 |
| 7 | **按请求快照的 spend 记录** | LiteLLM spend tracking（记录 `model_group` + 实际部署）；Helicone 成本维度 | `usage` 行记 `requested_model` / `upstream_model` / `backend` / `cost_usd`，单价来自命中的后端，改价不回溯 |
| 8 | **无可用后端的状态码语义** | one-api `Distribute()` 无渠道 → 503 | 未知模型（无 enabled 候选）→ 404 `model_not_found`；有候选但全部尝试失败 → 502（429 例外：透传 429） |
| 9 | **配置与 DB 的所有权** | LiteLLM config vs DB 设置所有权（文件声明的键归文件） | 简化版：启动时把 TOML 后端 **seed 进 DB（同名不覆盖）**，之后 `PUT /admin/backends` 改 DB，TOML 删除后端不会删 DB 里的运行态配置（差异记录在 §3） |

## 3. 明确不借鉴（MVP 外）

| 不采纳 | 来源 | 理由 |
|---|---|---|
| 同后端多次重试 / 指数退避 | LiteLLM `num_retries`、Portkey retry | 会拖长尾延迟，且非幂等生成请求重试可能重复计费；BOUNDARY 只要求 1 级回退 |
| 加权/亲和/最低延迟路由、负载均衡 | one-api `weight`、new-api 渠道亲和、LiteLLM least-busy | BOUNDARY 把复杂路由列为非目标；当前用 `priority` 确定性排序，可预测、可测 |
| 渠道自动禁用写库 + 定时探活 | one-api auto-disable、`CHANNEL_TEST_FREQUENCY` | MVP 用内存冷却避免每次请求先失败再回退，不引入后台健康探测任务；重启冷却状态清零可接受 |
| 分层定价 / 表达式定价 / 缓存计费 | new-api、LiteLLM 细粒度计费 | 先支持输入/输出 1M token 线性单价；更复杂定价属后续迭代 |
| Redis 分布式限流 / Postgres / K8s 控制面 | LiteLLM、Envoy AI Gateway | BOUNDARY 明确非目标；接口预留替换点（见 `design.md` §5） |
| 语义缓存、Guardrails、管理后台 UI、MCP 网关 | LiteLLM、Portkey、Helicone | BOUNDARY 非目标 |
| 预算到期自动清零的策略表 | LiteLLM `budget_duration` | 本项目日配额按 UTC 自然日从 `usage` 实时聚合，无需额外的重置任务 |

## 4. 与父仓库契约的关系

所有借鉴都**不改变层间契约**：端口 `8100`、`/healthz`、`/v1/models`、`/v1/chat/completions`、
`/admin/*`、环境变量与 Trace JSONL 格式仍以父仓库 `docs/integration.md` 为准。
`model_map`、cooldown、配额预扣都是网关内部行为，不新增必填的对外字段。
