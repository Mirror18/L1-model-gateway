# L1 · P1 阶段报告：配置、SQLite 存储与 CLI

## 目标

实现只读 TOML 配置（环境变量覆盖与校验）、SQLite WAL 三表持久化与 `gateway check` CLI。

## 做了什么

- `gateway/config.py`：`GatewayConfig.load`、`validate_config` / `validate_backend`，`[server]`/`[limits]`/`[routing]`/`[[backends]]`。
- `gateway/store/sqlite.py`：`Store.init_schema` 建 `api_keys` / `backends` / `usage` 三表与 3 个 `idx_usage_*` 索引；Key/后端/用量 CRUD 与聚合。
- `gateway/__main__.py`：`check` 校验配置、建表、seed 后端并输出 JSON 摘要。
- 16 项 Store/配置单测。

## 遇到的问题与解决

- TOML seed 与运行态所有权冲突：确定 `INSERT OR IGNORE` 仅插入新后端名，seed 后 DB 为真相源，改动走 `PUT /admin/backends`。

## 验收对照

| 验收项 | 结果 |
|---|---|
| `python -m gateway check --config docs/config.example.toml` | ✅ `status=ok`，seed 3 个后端 |
| Store 建表 + CRUD 单测 | ✅ 16 项全绿 |
