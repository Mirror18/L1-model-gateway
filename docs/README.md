# L1 文档索引（Diátaxis）

> 三层加载：顶层约束（`ARCHITECTURE.md` / `CONVENTIONS.md` / `BOUNDARY.md`）→ 本索引 → 四象限正文。
> 实测事实见 `../findings.md`；配置变化就地更新，不另建真相源文件。

## 顶层约束与计划

| 文档 | 内容 |
|---|---|
| `../README.md` | 项目概览、快速开始、目录结构与文档导航 |
| `../BOUNDARY.md` | 目标、最小 MVP 范围、验收标准、前置依赖、层间契约（父仓库也跟踪） |
| `../ARCHITECTURE.md` | 分层、依赖方向、模块接口、请求生命周期、PostgreSQL `l1` 数据模型、禁止黑盒约束、文档架构 |
| `../CONVENTIONS.md` | 代码 / 测试 / 文档 / 提交规范、阶段 DoD、初始化检查单 |
| `../task_plan.md` | P0–P6 阶段计划、目录结构、执行命令、风险与验收对照 |
| `../findings.md` | 实测事实与数字（环境勘察、延迟 benchmark、上游行为） |
| `../progress.md` | 阶段勾选状态 |
| `project_report.md` | 项目审查与架构综合报告 |

> 父仓库跨层文档：`../../docs/integration.md`（端口/API/环境变量/Trace/冒烟验收）、`../../docs/adr/`。

## 教程（从零上手）：[`tutorials/`](tutorials/README.md)

- [`tutorials/quickstart.md`](tutorials/quickstart.md)：配置 → `check` → `serve` → 签发 Key → 首次调用 → 用量查询。

## 操作指南（完成具体任务）：[`how-to/`](how-to/README.md)

- [`how-to/issue-manage-keys.md`](how-to/issue-manage-keys.md)：签发/列出/吊销 Key 与限流配额。
- [`how-to/configure-backends.md`](how-to/configure-backends.md)：TOML seed、`model_map`、冷却与 `PUT /admin/backends`。
- [`how-to/query-usage-and-costs.md`](how-to/query-usage-and-costs.md)：用量明细、聚合与成本快照查询。

## 参考（事实清单）：[`reference/`](reference/README.md)

- [`reference/api.md`](reference/api.md)：`/healthz`、`/v1/*`、`/admin/*`、错误体与错误码表。
- [`reference/cli.md`](reference/cli.md)：`python -m gateway serve|check|keys|usage|costs|backends`。
- [`reference/config.md`](reference/config.md)：TOML 各节、环境变量、校验规则、TOML 与 DB 所有权。
- [`reference/database-schema.md`](reference/database-schema.md)：3 表 ER / DDL / 索引 / 字段字典 / 写入查询模式 / 保留策略。
- [`reference/benchmark.md`](reference/benchmark.md)：网关延迟开销说明（TTFT +7.12 ms）。

## 解释（原理与取舍）：[`explanation/`](explanation/README.md)

- [`explanation/design.md`](explanation/design.md)：统一 OpenAI 兼容后端、路由与回退边界、鉴权哈希与即时吊销、内存限流 + 日配额、流式透传与 usage 采集、成本快照、单进程取舍。
- [`explanation/references.md`](explanation/references.md)：成熟项目借鉴对照（LiteLLM / one-api / new-api / Portkey / Envoy AI Gateway / Helicone）。
- [`explanation/testing-architecture.md`](explanation/testing-architecture.md)：测试设计、测试目录架构、PG/Redis 隔离夹具与 FakeClient 替身。

## 阶段报告：[`phase-reports/`](phase-reports/README.md)

`P0` 子 git 与架构骨架 · `P1` 配置/存储/CLI · `P2` 后端适配与路由 · `P3` 鉴权与限流配额 · `P4` OpenAI API 与流式 Trace · `P5` 用量/成本/回退/管理面 · `P6` 全量测试与 benchmark。

## 保留在原位的示例文件

- `config.example.toml`：网关配置示例（`tests/test_config.py` 硬编码引用，保持原位）。
