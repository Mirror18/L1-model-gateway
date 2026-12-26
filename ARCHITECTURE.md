# L1 模型网关 · 架构约定

> 本文是**代码与模块结构的约束**，不是实现说明。目标：`BOUNDARY.md`；层间契约：父仓库 `docs/integration.md`。
> 任何新增模块必须能对应到下表的一格，并遵守依赖方向与可验证原则。

## 1. 分层与依赖方向

```
gateway/__main__.py        CLI 入口（serve / check / keys / usage / backends）
        │
        ▼
gateway/api/               HTTP 协议层 + 管理 API + Trace                 [P4/P5]
  app.py                   应用工厂 + /healthz
  openai.py                /v1/models、/v1/chat/completions（流式透传）
  admin.py                 /admin/keys、/admin/usage、/admin/costs、/admin/backends
  trace.py                 写 $AICODING_TRACE_DIR JSONL + X-Trace-Id
        │
        ▼
gateway/core/              网关核心（纯逻辑，与 HTTP / SDK 无关）
  auth.py                  API Key 签发 / 校验 / 吊销（绑定租户）      [P3]
  ratelimit.py             每 Key 滑动窗口 RPM + 每日 token 配额       [P3]
  router.py                按模型名选后端 + 失败回退（1 级）           [P2/P5]
  usage.py                 请求用量落库与聚合查询                      [P5]
  cost.py                  按后端单价快照计算成本                      [P5]
        ├──────────────▶ gateway/backends/   后端适配（OpenAI 兼容协议） [P2]
        │                 base.py             BackendClient 协议 + 数据类
        │                 openai_compat.py    httpx 客户端（非流式 + SSE）
        └──────────────▶ gateway/store/      持久化（SQLite）             [P1]
                          sqlite.py           keys / backends / usage 三张表
        │
        ▼
gateway/config.py          只读配置（TOML + 环境变量覆盖，无上游依赖） [P1]
```

**依赖只能向下，禁止反向和跨层：**

- `api` 只调 `core` / `config` / `trace`；**不直接 `httpx` 调后端**，不写 SQL。
- `core` 不 import `fastapi`，不碰 `Request` / `Response` / `StreamingResponse`；
  路由和回退核心用纯 async 函数 + 数据类，便于单测不起 HTTP 服务。
- `backends` 只依赖 `httpx` 与配置数据类，**不依赖 `core`、`store`、`api`**。
- `store` 只依赖标准库 `sqlite3` 与配置，不依赖 `core`（返回普通 dataclass/dict）。
- `config` 不 import 任何 `gateway.*` 模块。
- `trace` 是横切工具，只依赖标准库；`api` 调它，`core` 不调（core 与追踪解耦，由 api 层统一落事件）。

## 2. 模块职责与公开接口

| 模块 | 文件 | 公开接口 | 阶段 |
|---|---|---|---|
| 配置 | `gateway/config.py` | `GatewayConfig.load(path?)`；`BackendConfig`、`ServerConfig`；env 覆盖 | P1 |
| 入口 | `gateway/__main__.py` | `main()` → `serve` / `check` / `keys` / `usage` / `backends` | P1 |
| 存储 | `gateway/store/sqlite.py` | `Store`：`init_schema`；keys / backends / usage 的 CRUD 与聚合 | P1 |
| 后端协议 | `gateway/backends/base.py` | `BackendClient` 协议：`list_models()`、`chat_completion(payload)`、`chat_completion_stream(payload)`；`BackendError` | P2 |
| 后端实现 | `gateway/backends/openai_compat.py` | `OpenAICompatClient(base_url, api_key, timeout)`，覆盖 L0 / Ollama / 云端 | P2 |
| 路由 | `gateway/core/router.py` | `Router.candidates(model)`（按 priority 排序）、`Router.chat(...)`（含 1 级回退） | P2/P5 |
| 鉴权 | `gateway/core/auth.py` | `issue_key(...)` / `verify_key(plaintext)` / `revoke_key(key_id)` | P3 |
| 限流配额 | `gateway/core/ratelimit.py` | `check_rpm(key_id, limit)`；`check_daily_quota(key_id, limit, today_tokens)` | P3 |
| 用量 | `gateway/core/usage.py` | `record(usage_row)`；`query(filters)`；`aggregate(...)` | P5 |
| 成本 | `gateway/core/cost.py` | `compute_cost(prompt_tokens, completion_tokens, price)` | P5 |
| 追踪 | `gateway/api/trace.py` | `emit_llm_event(...)`，字段遵守 `docs/integration.md` 的 Trace 格式 | P4 |
| OpenAI API | `gateway/api/openai.py` | `GET /v1/models`、`POST /v1/chat/completions`（流式/非流式） | P4 |
| 管理 API | `gateway/api/admin.py` | `/admin/keys`、`/admin/usage`、`/admin/costs`、`/admin/backends` | P5 |
| 应用工厂 | `gateway/api/app.py` | `create_app(config, store) -> FastAPI`；`GET /healthz`；`run_server()` | P4 |

## 3. 关键设计约束（实现前先读 `docs/design.md`）

### 3.1 请求生命周期（固定顺序）

```
鉴权 401 → 限流/配额 429 → 路由选后端 → 调后端（失败回退 1 级）
  → 记录 usage + cost → 写 Trace → 返回（流式逐块透传）
```

- 限流在调用后端**之前**检查，避免无效上游开销；token 配额在请求**完成后**按实际 usage 记账，
  下一请求前置校验当日累计。
- 鉴权失败 / 限流失败也应写一条 Trace（`status="error"`）用于排障。

### 3.2 路由与回退

- 后端统一是「OpenAI 兼容」类型：L0 引擎、Ollama、云端 API 走**同一个** `OpenAICompatClient`。
- 候选后端 = `enabled` 且 `models` 命中请求的 `model`（支持 `"*"` 通配），按 `priority` 升序。
- 回退触发条件：连接错误 / 超时 / 上游 5xx / 上游 429（可用性类失败）。
- **不回退**：上游 4xx 客户端错误（400/401/404 等，是请求本身的问题），直接透传错误。
- 流式响应**一旦向客户端发出首个字节就不再回退**；回退只发生在首字节之前。
- MVP 最多尝试 **2 个候选**（1 级回退）；`usage`/Trace 里记录 `backend` 与 `attempts`。
- 没有任何候选后端 → 404 `model_not_found`。

### 3.3 鉴权与 Key 生命周期

- Key 明文形如 `sk-aic-<32 hex>`，**只在签发响应中出现一次**；DB 只存 `sha256(plaintext)` 与展示用 `prefix`（前 12 字符）。
- 每次请求实时查 DB 校验（不缓存），保证**吊销立即生效**：`status=revoked` 或无记录 → 401。
- Key 绑定 `tenant`；管理员主令牌用 `AICODING_ADMIN_TOKEN`（Bearer），未设置时仅允许 loopback 访问 `/admin/*`。

### 3.4 限流与配额（MVP 取舍）

- **RPM**：单进程内存滑动窗口（per key deque，60s），超限返回 429 `rate_limit_exceeded` + `Retry-After`。
- **每日 token 配额**：从 `usage` 表按 UTC 自然日 `SUM(prompt_tokens + completion_tokens)` 聚合，
  下一请求前检查，超限返回 429 `quota_exceeded`。
- MVP 明确接受单进程内存/单文件 SQLite；Redis 分布式限流与 PostgreSQL 属于后续迭代，不在 MVP 内。

### 3.5 流式透传与用量

- 流式严格逐块转发 SSE，**不整段缓冲**，保证首 token 延迟增加 < 50ms。
- 客户端未带 `stream_options.include_usage` 时，网关在发给后端的请求里**内部注入**
  `stream_options={"include_usage": true}` 以拿到准确 usage；该 usage chunk **不转发**给未请求它的客户端。
- 客户端显式要求 `include_usage` 时，usage chunk 正常转发，同时用于记账。
- L0 后端已支持 `include_usage`（见父仓库 `docs/integration.md`），无需估算 token。

### 3.6 成本统计

- 单价挂在后端配置上：`price_input_per_1m_usd`、`price_output_per_1m_usd`（美元 / 百万 token）。
- 每笔 `usage` 记录**快照** `cost_usd` = `prompt/1e6*input_price + completion/1e6*output_price`；
  后续改价不回溯历史。

### 3.7 持久化模型（SQLite，WAL 模式，默认 `data/gateway.db`）

| 表 | 关键列 |
|---|---|
| `api_keys` | `id`(PK, `key_xxx`), `key_hash`(UNIQUE), `prefix`, `tenant`, `name`, `rpm_limit`, `daily_token_quota`, `status`(active/revoked), `created_at`, `revoked_at` |
| `backends` | `name`(PK), `type`(openai), `base_url`, `api_key_env`, `api_key`, `models`(JSON), `priority`, `timeout_s`, `price_input_per_1m_usd`, `price_output_per_1m_usd`, `enabled` |
| `usage` | `id`(PK autoinc), `ts`, `trace_id`, `key_id`, `tenant`, `model`, `backend`, `prompt_tokens`, `completion_tokens`, `latency_ms`, `ttft_ms`, `status`, `error`, `cost_usd`, `attempts`, `stream` |

- `usage` 建索引：`(ts)`、`(key_id, ts)`、`(tenant, ts)`，支撑 `/admin/usage`、`/admin/costs` 聚合查询。
- 后端配置启动时从 TOML **seed** 进 DB（同名已存在则保留 DB 值，`PUT /admin/backends` 改 DB）。

### 3.8 追踪与层间契约

- 端口 `8100`；`GET /healthz` → `200 {"status":"ok"}`；`GET /v1/models`、`POST /v1/chat/completions`。
- 透传上游 `X-Trace-Id`；缺失时生成 `tr_<16hex>` 并下传给后端与响应头。
- 每请求追加一条 JSONL 到 `$AICODING_TRACE_DIR/trace.jsonl`（默认 `./traces/`），
  `layer="L1"`、`kind="llm"`、字段与 `docs/integration.md` 完全一致，
  `attrs` 至少含 `backend`、`key_id`、`tenant`、`stream`、`ttft_ms`、`attempts`。
- 错误响应统一 OpenAI 风格：`{"error": {"message": ..., "type": ..., "code": ...}}`。

## 4. 禁止黑盒（硬约束）

1. **只做编排，不做推理**：`gateway/` 下禁止加载模型权重、禁止引入 torch / transformers / tokenizers。
2. **后端协议统一**：不允许为 L0 / Ollama / 云端写三套分支逻辑，差异只体现在配置（`base_url` / 模型名 / 单价）。
3. **流式不缓冲**：禁止把 SSE 收集成完整响应再返回。
4. **不在 `core/` import `fastapi` 或 `httpx`**；禁止在 `api/` 里写 SQL 或直连后端。
5. **鉴权/限流不缓存到绕过吊销**：Key 校验必须实时查 DB；禁止把明文 Key 写入 DB 或日志。
6. **不硬编码**端口、DB 路径、密钥、单价：走 `gateway.toml` / 环境变量 / CLI 参数。
7. **新模块必须配断言测试**：状态码、路由命中、配额拒绝、成本数值、回退路径，不接受「跑起来没报错」。
8. **未实现的阶段只用 `__init__.py` 占位并注明阶段**，不创建会被误调用的空壳实现。
9. **实测数字入档**：延迟开销、吞吐、内存写入 `findings.md` / `benchmark/report.md`，不写估算值。

## 5. 目录规范

```
L1-model-gateway/
├── BOUNDARY.md          # 目标、MVP 范围、验收标准、层间契约（父仓库也跟踪）
├── ARCHITECTURE.md      # 本文件：架构与依赖约束
├── CONVENTIONS.md       # 代码 / 文档 / 测试 / 提交规范
├── task_plan.md         # 阶段计划、执行命令、风险
├── findings.md          # 实测事实与数字（带日期）
├── progress.md          # 阶段勾选
├── requirements.txt     # 依赖清单
├── pytest.ini           # pythonpath = .
├── .gitignore           # 忽略 .venv / data / traces / gateway.toml
├── gateway/             # 网关源码（Python 包）
│   ├── __init__.py
│   ├── __main__.py      # P1：CLI
│   ├── config.py        # P1
│   ├── api/             # P4：app / openai / admin / trace
│   ├── core/            # P2/P3/P5：auth / ratelimit / router / usage / cost
│   ├── backends/        # P2：base / openai_compat
│   └── store/           # P1：sqlite
├── tests/               # pytest 测试，test_<模块>.py
├── docs/
│   ├── README.md        # 文档索引
│   ├── design.md        # 原理与取舍
│   ├── config.example.toml  # 配置示例（L0 / Ollama / 云端）
│   └── benchmark.md     # P6：网关延迟开销报告（由 benchmark/ 产出数据）
└── benchmark/           # P6：run.py + report.md（results.json gitignored）
```

## 6. 与外层契约的关系

- 被 L2 / L3 / L4 / L5 以 OpenAI SDK 接入：`AICODING_GATEWAY_URL=http://127.0.0.1:8100/v1`
  + `AICODING_GATEWAY_KEY=<签发的 Key>`。
- 作为 L0 / Ollama / 云端的下游客户端：后端 `base_url` 指向各 OpenAI 兼容端点。
- Trace 字段、错误码、端口、环境变量严格遵守父仓库 `docs/integration.md`。
