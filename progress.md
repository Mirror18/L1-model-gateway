# 进度记录

- [x] P0 子 git 初始化、环境勘察、架构/规范/执行计划与文档骨架落盘
- [x] P1 依赖 + 配置 + SQLite 存储 + CLI check（16 项测试全绿，`gateway check` 通过）
- [x] P2 后端适配 + 模型路由/冷却/回退（`OpenAICompatClient`、`Router`、`model_map`）
- [x] P3 API Key 鉴权 + RPM 滑动窗口 + 日配额预扣（SHA-256 存储、吊销即时生效）
- [x] P4 OpenAI 兼容入口 + 流式透传 + Trace（SSE 不缓冲、内部注入 include_usage、X-Trace-Id）
- [x] P5 用量/成本统计 + 失败回退 + 管理 API + CLI（keys/usage/costs/backends）
- [x] P6 全量测试 + benchmark + 文档收口 + 提交（66 项测试全绿，TTFT 开销 +7.12 ms < 50 ms，报告落盘）

- 联调修复：`X-Trace-Id` 透传到 OpenAI 兼容后端（非流式+流式），修复 L1→L0 同链路 trace_id 断裂；补单测（68 passed）。

- 架构审计修复：非流式成功响应新增 `X-Cost-Usd` 头，上层复用成本口径；补 API 测试断言（68 passed）。

- 架构重构（父 span 传播）：新增 `X-Parent-Span-Id` 透传（入口读取 → 本层 span `parent_id` → 下传后端），响应带 `X-Span-Id`；补测试（69 passed）。
