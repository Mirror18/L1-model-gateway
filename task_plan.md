# L1 模型网关 · 执行计划

> 目标见 `BOUNDARY.md`；层间契约见父仓库 `docs/integration.md`。
> 状态：**P0–P6 全部完成**。66 项测试全绿（含真实 L0 集成）；benchmark TTFT 开销 +7.12 ms
> （< 50 ms 验收线）；已借鉴 LiteLLM / one-api 等成熟设计（`docs/explanation/references.md`）。

## 架构选型

- 单进程 Python 3.12 + FastAPI + httpx；配置 TOML（标准库 `tomllib`）+ 环境变量覆盖。
- 后端统一 OpenAI 兼容协议：L0 引擎 / Ollama / 云端 API 共用 `OpenAICompatClient`，差异只在配置。
- 存储：SQLite（WAL，默认 `data/gateway.db`）三张表 `api_keys` / `backends` / `usage`；
  MVP 不引入 Redis / PostgreSQL（BOUNDARY 明确排除分布式限流）。
- 限流：每 Key 内存滑动窗口 RPM + SQLite 按 UTC 日聚合的 token 配额。
- 成本：后端单价（USD / 1M token）在请求时快照进 `usage.cost_usd`。
- 回退：按模型名匹配候选后端（priority 升序、支持 `model_map` 对外名→上游名），
  可用性失败（connect/timeout/408/429/5xx/上游 401/403）回退 1 级（最多 2 次尝试）；
  其他 4xx（400/404/422）不回退；流式首字节后不回退。
- 冷却（借鉴 LiteLLM / one-api）：`routing.allowed_fails=3` / `fail_window_s=60` / `cooldown_s=60`，
  内存计数达阈值冷却，冷却中排到候选末尾但不删除；全部冷却仍按 priority 尝试。
- 配额预扣（借鉴 one-api PreConsume/PostConsume）：请求前按 `max_tokens`（缺省 `limits.default_reserve_tokens`，
  不超过配额）在内存预留在途 token，完成后 `finally` 释放并记账，防并发超卖。`<=0` 限额视为不限。
- Trace：`layer="L1"`、`kind="llm"` JSONL 写入 `$AICODING_TRACE_DIR/trace.jsonl`，`X-Trace-Id` 透传。

## 目录结构（规划）

```
L1-model-gateway/
├── BOUNDARY.md           # 父仓库也跟踪
├── README.md         # 项目概览与文档导航
├── ARCHITECTURE.md  CONVENTIONS.md
├── task_plan.md  findings.md  progress.md
├── gateway/
│   ├── __init__.py
│   ├── __main__.py       # python -m gateway serve|check|keys|usage|costs|backends
│   ├── config.py         # TOML + env 只读配置
│   ├── api/              # app.py / openai.py / admin.py / trace.py
│   ├── core/             # auth.py / ratelimit.py / router.py / usage.py / cost.py
│   ├── backends/         # base.py / openai_compat.py
│   └── store/            # sqlite.py
├── tests/                # test_<模块>.py + stub 后端
├── docs/
│   ├── README.md            # Diátaxis 导航总入口
│   ├── project_report.md    # 项目审查与架构综合报告
│   ├── config.example.toml  # 配置示例（保持原位）
│   ├── tutorials/quickstart.md
│   ├── how-to/
│   ├── reference/           # api / cli / config / database-schema / benchmark
│   ├── explanation/         # design / references
│   └── phase-reports/       # P0–P6
└── benchmark/            # run.py + report.md（results.json gitignored）
```

## 阶段与验收

| 阶段 | 内容 | 执行要点 | 验收 |
|---|---|---|---|
| P0 | 子 git + 环境勘察 + 架构/文档骨架 | `git init -b main`；写 `.gitignore` / `requirements.txt` / `pytest.ini`；写 `ARCHITECTURE.md`、`CONVENTIONS.md`、`task_plan.md`、`findings.md`、`progress.md`、`docs/README.md`、`docs/explanation/design.md`、`docs/config.example.toml`；占位包 `gateway/` | ✅ 子仓库提交；父仓库 clean；文档索引与架构约束齐备 |
| P1 | 依赖 + 配置 + SQLite 存储 + CLI | `.venv` 装 `requirements.txt`；`config.py`（TOML + env + `[limits]`/`[routing]` + `model_map` 校验）；`store/sqlite.py` 建表与 CRUD；`python -m gateway check` 校验配置/盖章 DB | ✅ `gateway check` 通过；Store 单测（建表/Key/后端/用量 CRUD/聚合）全绿 |
| P2 | 后端适配 + 模型路由 | `backends/base.py` + `openai_compat.py`（httpx，非流式/SSE 事件级切分）；`core/router.py` 按 `models` + `priority` 选候选、`model_map` 改写上游 model、冷却状态；`GET /v1/models` 聚合 | ✅ stub 后端单测：同网关按模型名路由到 L0 / Ollama / 云端 mock 均成功，模式名映射与未知模型 404 覆盖 |
| P3 | API Key 鉴权 + 限流配额 | `auth.py`（签发/校验/吊销、SHA-256 存储、绑定 tenant）；`ratelimit.py`（内存滑窗 RPM + 日配额预扣/释放 + 注入时钟）；admin 主令牌 `AICODING_ADMIN_TOKEN` | ✅ 无/错 Key 401；吊销立即 401；RPM 超限 429；日配额超限 429；预扣防并发超卖；时钟注入单测可复现 |
| P4 | OpenAI 兼容入口 + 流式透传 + Trace | `api/app.py`（`/healthz` + `create_app`）；`api/openai.py`（非流式 + SSE 逐块透传、内部注入 `include_usage`）；`api/trace.py`；`X-Trace-Id` 透传/生成 | ✅ TestClient + stub 后端：非流式/流式协议正确、usage  drained 且不泄漏给未请求方、Trace JSONL 字段齐全 |
| P5 | 用量/成本统计 + 失败回退 + 管理 API + CLI | `usage.py` / `cost.py`；Router 接入 1 级回退 + 冷却（含管理面状态）；`api/admin.py`（keys/usage/costs/backends，PUT 替换）；CLI `keys` / `usage` / `costs` / `backends` | ✅ 用量与成本查询与手算一致；主后端 503 回退成功且 `attempts=2`；4xx 不回退；冷却生效且全冷却仍尝试；管理 API 全绿 |
| P6 | 全量测试 + benchmark + 文档收口 + 提交 | 延迟开销 benchmark（直连 L0 vs 经 L1，TTFT/总延迟）；`docs/reference/benchmark.md` + `benchmark/report.md`；对照 BOUNDARY 验收表逐项验证；分阶段 git commit | ✅ 全部测试通过；网关引入延迟 < 50ms（可复现命令 + 原始表）；boundary 验收项逐条有证据；`git status` clean |

## BOUNDARY 验收对照

| 验收项 | 实现 | 证据（测试 / 实测） |
|---|---|---|
| 路由：同一网关按模型名分别路由 L0/Ollama/云端 | `core/router.py` + `backends/openai_compat.py` + `model_map` | `tests/test_router.py::test_route_by_model_name_to_three_backends`、`test_model_map_rewrites_upstream_model`；`tests/test_integration_l0.py` 真实 L0；Ollama/云端用 stub（本机未安装/无 Key） |
| 鉴权：无/错 Key 401，吊销立即失效 | `core/auth.py` SHA-256 + 实时查库 | `tests/test_api.py::test_admin_key_lifecycle_and_immediate_revocation`、`tests/test_auth.py` |
| 限流：超 RPM 429；超日配额 429 | `core/ratelimit.py` 滑动窗口 + 预扣 | `test_rpm_limit_returns_429_with_retry_after`、`test_daily_token_quota_pre_reserve_and_reject`、`tests/test_ratelimit.py` |
| 统计：token/耗时/成本可查且与手算一致 | `core/cost.py` + `core/usage.py` + `/admin/usage` `/admin/costs` | `test_non_stream_success_records_usage_cost_and_trace`（成本 0.002 手算）、`test_admin_usage_filters_aggregate_and_costs` |
| 回退：主后端停机自动回退并成功 | `Router.chat/chat_stream` + 冷却 | `test_non_stream_fallback_records_attempts_and_backend_cost`（attempts=2）、`test_stream_fallback_before_first_byte_and_4xx_no_fallback`、`test_cooldown_visible_in_admin_backends` |
| 流式：透传正常，TTFT 增加 < 50ms | `api/openai.py` SSE 逐事件透传 | `test_stream_passthrough_hides_usage_chunk_by_default` 等；`benchmark/report.md`：TTFT 46.28→53.40 ms（+7.12 ms） |
| 管理 API + CLI | `api/admin.py` + `__main__.py` | `tests/test_api.py` 管理面用例、`tests/test_cli.py`、`gateway check` |

## 风险与对策

1. **上游 streaming usage 不统一**：已在架构约定里内部注入 `stream_options.include_usage=true`；
   L0 已实测支持（`l0/api/app.py` 有 `include_usage` 分支）；若某后端忽略该参数则记为 0 token 并写 `attrs.usage_source="unknown"`，不估算。
2. **Ollama 本机未安装/未运行**：P2 用 stub 后端覆盖路由验收；真实 Ollama 联调可在任何机器按 `docs/config.example.toml` 接入，不作为阻塞。
3. **云端 API 无 Key**：同样用 stub / OpenAI 兼容 mock 验收；`api_key_env` 引用环境变量，避免密钥入库。
4. **限流单进程内存**：MVP 内明确接受；重启清零只影响 RPM 窗口，日配额来自 SQLite 不丢。
5. **流式回退与延迟**：首字节前回退避免重复输出；逐块 yield 不做聚合，P6 benchmark 实测验证 < 50ms 要求。
6. **父仓库跟踪 `BOUNDARY.md`**：子 git 接管后父仓库不再提交 L1 目录其他文件，保持父仓库 clean。

## 执行命令速查

```bash
cd /home/mirror/projects/dev/aicoding/L1-model-gateway
python -m venv .venv
.venv/bin/pip install -r requirements.txt
.venv/bin/python -m gateway check --config docs/config.example.toml
.venv/bin/python -m gateway serve --host 127.0.0.1 --port 8100 --config gateway.toml
curl http://127.0.0.1:8100/healthz
curl http://127.0.0.1:8100/v1/models -H "Authorization: Bearer $AICODING_GATEWAY_KEY"
```
