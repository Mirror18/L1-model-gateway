# 进度记录

- [x] P0 子 git 初始化、环境勘察、架构/规范/执行计划与文档骨架落盘
- [x] P1 依赖 + 配置 + SQLite 存储 + CLI check（16 项测试全绿，`gateway check` 通过）
- [x] P2 后端适配 + 模型路由/冷却/回退（`OpenAICompatClient`、`Router`、`model_map`）
- [x] P3 API Key 鉴权 + RPM 滑动窗口 + 日配额预扣（SHA-256 存储、吊销即时生效）
- [x] P4 OpenAI 兼容入口 + 流式透传 + Trace（SSE 不缓冲、内部注入 include_usage、X-Trace-Id）
- [x] P5 用量/成本统计 + 失败回退 + 管理 API + CLI（keys/usage/costs/backends）
- [x] P6 全量测试 + benchmark + 文档收口 + 提交（66 项测试全绿，TTFT 开销 +7.12 ms < 50 ms，报告落盘）
