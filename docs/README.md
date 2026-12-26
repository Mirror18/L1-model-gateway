# L1 文档索引

| 文档 | 内容 |
|---|---|
| `../BOUNDARY.md` | 目标、最小 MVP 范围、验收标准、前置依赖、层间契约（父仓库也跟踪） |
| `../ARCHITECTURE.md` | 分层、依赖方向、模块接口、请求生命周期、SQLite 模型、禁止黑盒约束 |
| `../CONVENTIONS.md` | 代码 / 测试 / 文档 / 提交规范、阶段 DoD、初始化检查单 |
| `../task_plan.md` | P0–P6 阶段计划、目录规划、执行命令、风险 |
| `../findings.md` | 实测事实与数字（环境勘察、延迟 benchmark、上游行为） |
| `../progress.md` | 阶段勾选状态 |
| `design.md` | 原理与取舍：统一 OpenAI 兼容后端、路由与回退边界、鉴权哈希与即时吊销、内存限流 + 日配额、流式透传与 usage 采集、成本快照、单进程取舍 |
| `references.md` | 成熟项目借鉴对照：LiteLLM / one-api / new-api / Portkey / Envoy AI Gateway / Helicone，采纳项与不采纳项
| `config.example.toml` | 网关配置示例：L0 引擎 / Ollama / 云端 OpenAI 兼容后端 + 鉴权/服务/存储/限额/路由项 |
| `benchmark.md` | P6：网关引入的延迟开销报告（直连 L0 vs 经 L1，TTFT / 总延迟） |
| `project_report.md` | 项目审查与架构综合报告（基于原理、实现、问题攻坚与实测指标） |

> 父仓库跨层文档：`../../docs/integration.md`（端口/API/环境变量/Trace/冒烟验收）、`../../docs/adr/`。
