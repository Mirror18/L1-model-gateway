# L1 模型网关 · 测试设计文档

> 说明 L1 测试的设计思路、测试目录架构、夹具隔离与运行方式。
> 入口：`cd L1-model-gateway && .venv/bin/python -m pytest -q`（或根目录 `./scripts/test-all.sh`）。

## 1. 设计原则

1. **外部依赖可替身、内部链路尽量真实**：
   - 上游模型后端用 `tests/stubs.py:FakeClient` 脚本化替身（可编排成功/失败/流式事件），保证路由、回退、计费测试确定性；
   - 存储用真实 PostgreSQL（测试 schema `l1_test`），限流/配额用真实 Redis（测试库 `db15`），不使用内存假实现。
2. **HTTP 契约优先**：对外行为通过 FastAPI `TestClient` 端到端验证（鉴权、限流、流式透传、管理 API、Trace），
   不直接调用路由函数内部实现。
3. **隔离与可重复**：
   - 测试 schema 只存在于 `l1_test`，session 结束 DROP；每个用例前后 TRUNCATE + 清空 Redis db15；
   - 配置优先通过 `GatewayConfig.from_dict` / 临时 TOML 显式注入测试库与测试 Redis；
   - `.env` 只作本地兜底，测试显式覆盖，避免污染业务 schema `l1`。
4. **按关注点分文件**：配置、存储、鉴权、限流、路由、协议适配、HTTP API、CLI、真实 L0 联调各自独立。

## 2. 测试分层与标记

| 层级 | 目标 | 文件 |
|---|---|---|
| 单元测试 | 配置校验、鉴权哈希/解析、路由规则、HTTP 客户端错误映射、纯存储 CRUD | `test_config.py`、`test_auth.py`、`test_router.py`、`test_openai_compat.py`、`test_store.py` |
| 集成测试 | 真实 PostgreSQL Store、真实 Redis 限流/配额、完整 FastAPI 应用 + 管理 API + 计费/Trace、CLI | `test_store.py`、`test_ratelimit.py`、`test_api.py`、`test_cli.py` |
| 端到端（e2e） | L1 对接真实 L0 引擎（L0 未启动自动 skip） | `test_integration_l0.py` |

`pytest.ini` 注册 `unit` / `integration` / `e2e` 标记，`test_integration_l0.py` 标记为 `e2e`。

## 3. 测试目录架构

```text
L1-model-gateway/
├── pytest.ini
├── migrations/V1__init_schema.sql     # 测试按同一份 Flyway DDL 在 l1_test 重建
└── tests/
    ├── conftest.py                    # 测试 schema 建/清/删、Redis db15 清理、PG store fixture、Store 实例回收
    ├── stubs.py                       # FakeClient、默认 OpenAI/SSE 响应、make_store、make_router
    ├── test_config.py                 # TOML/环境变量/校验规则/.env 兜底/示例配置加载
    ├── test_store.py                  # schema 校验、backends seed/替换、Key CRUD、usage 查询与聚合、日期
    ├── test_auth.py                   # Key 签发/校验/吊销/明文不落库、Bearer 解析
    ├── test_router.py                 # 候选选择、model_map、冷却/回退、流式首字节前回退、client 刷新
    ├── test_openai_compat.py          # 上游 OpenAI 兼容客户端：请求头/错误码映射/流式切分/重试判定
    ├── test_ratelimit.py              # Redis Lua：RPM 滑动窗口、在途配额预扣/释放、跨日/不限
    ├── test_api.py                    # 应用级端到端：/v1/* 与 /admin/* 全路径、流式、配额、回退、Trace
    ├── test_cli.py                    # check/keys/usage/costs/backends 子命令与退出码
    └── test_integration_l0.py         # 对接真实 L0 (:8000) 非流式/流式/用量/Trace（无 L0 则 skip）
```

### 关键夹具与替身

- `tests/conftest.py`
  - `TEST_DB_URL` / `TEST_SCHEMA=l1_test` / `TEST_REDIS_URL=redis://127.0.0.1:6379/15`；
  - session 级 autouse：读取 `migrations/V1__init_schema.sql`（替换 schema 名）创建 `l1_test`，结束时 `DROP SCHEMA`；
  - 用例级 autouse：`TRUNCATE usage, api_keys, backends RESTART IDENTITY CASCADE` + Redis `FLUSHDB`；
    用例结束后关闭本用例创建的全部 `Store` 连接池，避免泄漏；
  - `store` fixture：已校验 schema 的 `Store(TEST_DB_URL, schema=l1_test)`。
- `tests/stubs.py`
  - `FakeClient`：记录请求 payload/trace_id/parent_span_id，按脚本返回 dict、异常或流式事件；
  - `backend()` / `make_store()` / `make_router()` / `make_env()`（`test_api.py` 中）快速组装配置与依赖；
  - 响应构造辅助：`default_completion`、`default_stream_events`、`sse_event`。
- 真实基础设施：PostgreSQL 与 Redis 由 `scripts/infra-up.sh` 启动；未启动时先执行该脚本。

## 4. 覆盖重点

- **鉴权/管理面**：Key 明文仅返回一次、哈希校验、吊销立即 401、无 admin token 仅允许 loopback、防令牌泄漏；
- **限流与配额**：Redis 原子滑动窗口、`Retry-After`、日配额在途预扣拒绝、请求结束释放（含流式生成器 finally）；
- **路由**：优先级、`model_map`、`*` 通配、仅可重试错误（5xx/429/connect/timeout/401/403）回退、400 不重试、冷却与恢复；
- **流式**：SSE 原事件透传、usage chunk 默认隐藏/显式请求透传、首字节前回退、失败请求记账；
- **计费/Trace**：usage 行与成本快照、`X-Trace-Id` 生成与透传、`X-Parent-Span-Id` 串联、Trace JSONL 契约；
- **存储**：UPSERT seed、原子替换、聚合/过滤/分页语义。

## 5. 扩展规范

- 新增上游错误类型：先在 `test_openai_compat.py` 补状态码映射，再在 `test_router.py` 补是否回退决策；
- 改动路由/限流/计费：必须同步补 `test_api.py` 的端到端断言与 `test_store.py` 持久化断言；
- 新配置项：补 `test_config.py` 的默认值、环境变量覆盖、非法值拒绝与 `.env` 兜底检查；
- 新 CLI 子命令：在 `test_cli.py` 使用临时 TOML + `capsys` 验证 JSON 输出/退出码。
