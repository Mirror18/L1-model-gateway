# L1 · P0 阶段报告：子 git 与环境勘察

## 目标

建立独立子 git，勘察环境与依赖，确立最小 MVP 边界、架构约定、规范与文档骨架。

## 做了什么

- `git init -b main`（`15b6eef`），父仓库仅跟踪 `BOUNDARY.md`。
- 写 `ARCHITECTURE.md`、`CONVENTIONS.md`、`task_plan.md`、`findings.md`、`progress.md`、`docs/README.md`、`docs/design.md`、`docs/config.example.toml`。
- 调研 LiteLLM / one-api / new-api / Portkey / Envoy AI Gateway / Helicone，形成借鉴对照（现 [`../explanation/references.md`](../explanation/references.md)）。

## 遇到的问题与解决

- 系统 site-packages 缺少 fastapi/httpx/pydantic/pytest：新建独立 `.venv`，不复用 L0 的（含 torch）venv。
- Ollama 未安装、无云端 Key：路由验收改用 stub 后端覆盖，真实 L0 由集成测试验证。

## 验收对照

| 验收项 | 结果 |
|---|---|
| 子仓库提交 | ✅ `15b6eef` |
| 父仓库 clean | ✅ |
| 文档索引与架构约束齐备 | ✅ |
