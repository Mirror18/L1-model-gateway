# L1 模型网关

> AICoding 分层架构的 **L1 编排层**：统一 OpenAI 兼容入口，提供多后端路由容灾、API Key 鉴权、限流配额、
> 用量与成本计量、流式无缓冲透传与统一 Trace。**不做推理、不加载权重**。
> 范围与验收见 [`BOUNDARY.md`](BOUNDARY.md)，约束见 [`ARCHITECTURE.md`](ARCHITECTURE.md)。

## 当前状态

- **P0–P6 全部完成**，66 项测试全绿（含真实 L0 集成）；
- 网关引入延迟：TTFT 46.28 → 53.40 ms（**+7.12 ms**，< 50 ms 验收线）；
- 3 张 PostgreSQL 表（`l1` schema，Flyway 管理）：`api_keys` / `backends` / `usage`；
- 设计借鉴 LiteLLM / one-api 等成熟项目，详见 [`docs/explanation/references.md`](docs/explanation/references.md)。

## 快速开始

```bash
cd /home/mirror/projects/dev/aicoding/L1-model-gateway
python -m venv .venv
.venv/bin/pip install -r requirements.txt
cp docs/config.example.toml gateway.toml     # 按需启用后端
.venv/bin/python -m gateway check --config gateway.toml
.venv/bin/python -m gateway serve --host 127.0.0.1 --port 8100 --config gateway.toml
.venv/bin/python -m gateway keys create --tenant demo
```

```bash
curl http://127.0.0.1:8100/healthz
curl http://127.0.0.1:8100/v1/models -H "Authorization: Bearer $AICODING_GATEWAY_KEY"
curl http://127.0.0.1:8100/v1/chat/completions \
  -H "Authorization: Bearer $AICODING_GATEWAY_KEY" -H 'Content-Type: application/json' \
  -d '{"model":"qwen3-0.6b","messages":[{"role":"user","content":"你好"}]}'
```

## 目录结构

```
L1-model-gateway/
├── BOUNDARY.md  ARCHITECTURE.md  CONVENTIONS.md
├── README.md  task_plan.md  findings.md  progress.md
├── gateway/             # 源码：__main__.py / config.py / api / core / backends / store
├── tests/               # pytest 测试 + stub 后端
├── benchmark/           # 延迟开销脚本与报告
└── docs/                # Diátaxis 四象限 + phase-reports + project_report + config.example.toml
```

## 文档导航

完整索引见 [`docs/README.md`](docs/README.md)：
`docs/tutorials/quickstart.md`、`docs/how-to/`、`docs/reference/`（含
[`database-schema.md`](docs/reference/database-schema.md)）、`docs/explanation/`、
`docs/phase-reports/P0–P6`、`docs/project_report.md`。
