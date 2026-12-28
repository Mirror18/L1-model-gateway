# L1 模型网关 · 代码、文档与提交规范

> 架构边界见 `ARCHITECTURE.md`；目标范围见 `BOUNDARY.md`；层间契约见父仓库 `docs/integration.md`。

> **平台边界（2026-12-28）**：本规范仅约束本层原生契约与实现；外部统一入口、平台鉴权与入参/出参规范化由
> `api-gateway` 承担，内部地址与配置由 Nacos 下发。本层可整体替换为 GitHub 同类项目，替换约束见
> [`docs/layer-replacement-guide.md`](../docs/layer-replacement-guide.md)。

## 1. 代码规范

- **Python 3.12**，UTF-8，4 空格缩进，单行 ≤ 100 字符；使用 `from __future__ import annotations`。
- **类型标注**：所有公开函数/方法必须有参数与返回值类型标注；内部临时变量可省略。
- **docstring**：每个模块首行一句中文说明职责；公开函数写清输入、输出与副作用（是否写 DB / DNS 调用 / 发 HTTP）。
- **命名**：模块/函数 `snake_case`，类 `PascalCase`，常量 `UPPER_SNAKE`；私有实现前缀 `_`。
- **异步边界**：HTTP 调用（`httpx.AsyncClient`）与 FastAPI 路由全部 `async def`；
  PostgreSQL 访问经 `psycopg` 连接池同步实现，统一封在 `store/` 内，不在路由里写 SQL。
- **无隐式全局状态**：config、store、router、ratelimiter 都通过实例注入 `create_app`；
  模块级只允许只读常量与无状态纯函数。
- **依赖白名单**：运行期 `fastapi / uvicorn / httpx / pydantic / psycopg / psycopg_pool / redis` + 标准库（`tomllib`、`hashlib`、`secrets`、`asyncio`）。
  禁止 torch / transformers / tokenizers / 现成网关框架（LiteLLM、OneAPI、Kong 等）。
- **错误处理**：对外错误统一 OpenAI 错误体（`{"error": {"message", "type", "code"}}`）与明确状态码；
  内部不变量用 `assert`；禁止裸吞异常（catch 后必须记账或记录日志）。
- **密钥处理**：明文 API Key 只在签发响应中出现一次；日志/DB/Trace 里只能出现 `key_id` 或 `prefix`。

## 2. 测试规范

- 使用 `pytest`，`pytest.ini` 已设 `pythonpath = .`；从仓库根运行 `.venv/bin/python -m pytest -q`。
- 测试文件 `tests/test_<模块名>.py`，与 `gateway/` 下模块对应；每个文件配 `conftest.py` fixture
  提供 PostgreSQL 测试 schema（`l1_test`）与 Redis 测试库，以及 `TestClient`（`fastapi.testclient`）。
- **后端测试不打真实网络**：用 `httpx.MockTransport` 或本地 stub ASGI app 模拟 L0 / Ollama / 云端；
  L0 真实集成另放 `tests/test_integration_l0.py`，L0 未启动时 `pytest.skip`。
- **断言类型**（按优先级）：
  1. HTTP 状态码 + OpenAI 错误 `code` 精确匹配（401 / 429 / 404 / 502）；
  2. 状态与数值断言：路由命中后端名、`usage` 行的 token 数、`cost_usd` 与手算值 `pytest.approx` 一致；
  3. 限流/配额：第 N+1 次请求 429，吊销后立即 401；回退：主后端 503 → 请求成功且 `attempts=2`；
  4. Trace 断言：写入的 JSONL 行字段齐全、`trace_id` 贯穿、`layer="L1"`。
- **禁止**只断言「没抛异常」或「返回 200」作为核心验收。
- 测试必须可重复：不依赖运行中的外部服务（除显式跳过标记的集成测试）、不依赖真实时钟（日界/滑窗用注入时钟）。

## 3. 文档规范

- 全部中文；`docs/README.md` 为 Diátaxis 四象限导航总入口，新增文档必须登记到总索引与对应象限的 `README.md`。
- 象限职责：`docs/tutorials/`（从零上手）、`docs/how-to/`（具体任务）、`docs/reference/`（可查事实清单：API / CLI / 配置 / 数据库 schema / benchmark 说明）、
  `docs/explanation/`（原理与取舍、成熟项目借鉴对照）、`docs/phase-reports/`（P0–P6 四段式阶段报告：目标 / 做了什么 / 问题与解决 / 验收对照）。
- `docs/project_report.md` 为项目审查与架构综合报告；`docs/config.example.toml` 保持 `docs/` 原位（`tests/test_config.py` 硬编码引用）。
- `findings.md` **只记实测事实与数字**（带日期、命令、结果），不写推测；配置/环境变化就地更新，不另建真相源。
- `task_plan.md` 记阶段、验收标准、执行命令；`progress.md` 只勾阶段状态。
- `docs/explanation/design.md` 讲原理与取舍（为什么统一 OpenAI 兼容、为什么不回退 4xx、为什么单进程内存限流），不放事实清单；
  接口、配置、存储事实统一进 `docs/reference/`。
- 延迟 benchmark 数据写入 `findings.md` / `benchmark/report.md`，必须给可复现命令与原始数据表，不得手写估算值。

## 4. Git 与提交规范

- 本目录是**独立子 git**（`main` 分支），与父仓库 `/home/mirror/projects/dev/aicoding` 分离；
  父仓库只跟踪 `L1-model-gateway/BOUNDARY.md`，其余由父仓库 `.gitignore` 排除。
- Conventional Commits 风格：`feat(P3): ...` / `docs: ...` / `test: ...` / `fix: ...` / `chore: ...`。
- **按阶段提交**：每完成一个 P 阶段做一次提交，提交前必须
  1. `.venv/bin/python -m pytest -q` 全绿；
  2. `git status --short` 无意外产物（`.venv/`、`data/`、`traces/`、`gateway.toml`、`__pycache__/` 均被忽略）。
- 不提交密钥、`gateway.toml` 真实凭据、benchmark 原始 JSON 大数据。

## 5. 阶段完成定义（DoD）

| 阶段 | 必须存在 | 必须通过的验证 |
|---|---|---|
| P0 | 子 git、`ARCHITECTURE.md`、`CONVENTIONS.md`、`task_plan.md`、`findings.md`、`progress.md`、`docs/` | 子仓库提交完成；父仓库 clean |
| P1 | `.venv`、`gateway/config.py`、`gateway/store/postgres.py`、`gateway/__main__.py` | `python -m gateway check`；Store CRUD 单测（PostgreSQL 测试 schema） |
| P2 | `gateway/backends/*`、`gateway/core/router.py`、`/v1/models` | 同一网关按模型名分别路由到 L0 / Ollama / 云端的 mock 测试全绿 |
| P3 | `gateway/core/auth.py`、`gateway/core/ratelimit.py` | 无 Key/错 Key 401；吊销立即失效；RPM 429；每日配额 429 |
| P4 | `gateway/api/*`、`docs/config.example.toml` | 非流式 + SSE 流式透传；X-Trace-Id 透传；Trace JSONL 落盘 |
| P5 | `usage.py`、`cost.py`、`admin.py`、失败回退 | 用量/成本可查询且与手算一致；主后端停机自动回退并成功；管理 API 全绿 |
| P6 | 测试全量、`benchmark/`、文档收口 | 全部测试通过；网关延迟开销 < 50ms（可复现报告）；`git status` clean |

## 6. 工作区初始化检查单

```bash
cd /home/mirror/projects/dev/aicoding/L1-model-gateway
git status                       # 子仓库 clean（阶段提交后）
cd .. && git status              # 父仓库 clean
.venv/bin/python -m gateway check
.venv/bin/python -m pytest -q
```
