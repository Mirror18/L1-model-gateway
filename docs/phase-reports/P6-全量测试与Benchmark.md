# L1 · P6 阶段报告：全量测试与延迟 Benchmark

## 目标

全量测试通过、实测网关引入延迟 < 50 ms、文档收口并逐项核对 BOUNDARY 验收表。

## 做了什么

- 补齐 CLI 测试、延迟开销脚本 `benchmark/run.py` 与报告，形成 `docs/benchmark.md`（现 [`../reference/benchmark.md`](../reference/benchmark.md)）与 `docs/project_report.md`。
- 逐项核对 `task_plan.md` 的 BOUNDARY 验收对照表；清理 CLI 未使用辅助函数。

## 遇到的问题与解决

- 本机无 Ollama / 云端 Key：以 stub 后端覆盖路由与回退验收，真实 L0 由 `tests/test_integration_l0.py` 验证。

## 验收对照

| 验收项 | 结果 |
|---|---|
| 全量测试 | ✅ **66 passed**（含真实 L0 集成） |
| 延迟开销 | ✅ 直连 vs 经 L1：TTFT 中位数 46.28 → 53.40 ms（**+7.12 ms** < 50 ms）；总延迟 683.70 → 683.53 ms |
| 真实 L0 集成 | ✅ 非流式/流式 200，`backend=l0-local`、`ttft_ms` 非空、Trace `layer=L1` |
| `git status` | ✅ clean |
