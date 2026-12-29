# L1 模型网关 · CLI 参考

> 入口：`python -m gateway <command>`（`gateway/__main__.py`）。
> 所有子命令均接受 `--config <TOML>`（默认读 `AICODING_GATEWAY_CONFIG` 或 `./gateway.toml`）。

## 命令总览

| 命令 | 说明 |
|---|---|
| `check` | 校验配置与 PostgreSQL schema（`l1`）、seed TOML 后端，输出 JSON 摘要 |
| `serve` | 启动 HTTP 服务（`--host` / `--port` 覆盖配置） |
| `keys create` | 签发 Key（明文只在输出中出现一次） |
| `keys list` | 列出 Key（`--tenant` 过滤） |
| `keys revoke <key_id>` | 吊销 Key |
| `usage` | 查询用量明细/聚合 |
| `costs` | 查询成本聚合 |
| `backends list` | 列出后端（含冷却状态） |
| `backends set <file.json>` | 用 JSON 数组（或 `{"backends": [...]}`）原子替换后端列表 |

## 参数明细

| 命令 | 参数 | 默认 | 说明 |
|---|---|---|---|
| `serve` | `--host` / `--port` | 配置值 | 覆盖 `server.host` / `server.port` |
| `keys create` | `--tenant`（必填） | — | 绑定租户 |
| | `--name` | `""` | Key 名称 |
| | `--rpm` | `60` | 每 Key 滑动窗口 RPM 上限 |
| | `--daily-quota` | `1000000` | 每日 token 配额 |
| `keys list` | `--tenant` | 全部 | 按租户过滤 |
| `usage` | `--key-id` / `--tenant` / `--model` / `--backend` / `--since` / `--until` | — | 过滤条件 |
| | `--group-by` | 无（明细） | `key` / `tenant` / `model` / `backend` / `day` |
| | `--limit` / `--offset` | `100` / `0` | 明细分页 |
| `costs` | 同 `usage` 过滤条件 | — | — |
| | `--group-by` | `day` | 同上枚举 |
| `backends set` | `<file>`（位置参数） | — | 校验失败时不写入 DB |

输出统一为 JSON（stdout）；错误打印到 stderr。

## 退出码

| 码 | 含义 |
|---:|---|
| `0` | 成功 |
| `1` | 配置/参数/文件错误（`ConfigError`、`ValueError`、key 不存在、后端 JSON 非法） |
| `2` | 子命令参数不完整（`argparse`） |
| `130` | `KeyboardInterrupt` |

## 速查

```bash
.venv/bin/python -m gateway check --config docs/config.example.toml
.venv/bin/python -m gateway serve --host 127.0.0.1 --port 8100 --config gateway.toml
.venv/bin/python -m gateway keys create --tenant demo --rpm 60 --daily-quota 1000000
.venv/bin/python -m gateway usage --group-by day
.venv/bin/python -m gateway costs --group-by backend
.venv/bin/python -m gateway backends list
```
