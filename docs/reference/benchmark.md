# L1 网关延迟开销 Benchmark 说明

> 交付物之一：验证 BOUNDARY 验收项「流式响应经网关透传正常，首 token 延迟增加 < 50ms」。
> 实现原理与取舍见 `../explanation/design.md` §6；完整数据见 `../../benchmark/report.md`。

## 测什么

- **TTFT（Time To First Token）**：从发出 HTTP 请求到收到第一个带 `delta.content` / `delta.reasoning_content`
  的 SSE chunk 的耗时（毫秒）。
- **总延迟**：从发出请求到收到 `data: [DONE]` 的耗时（毫秒）。
- 对照：直连 L0（`:8000`）与经 L1 网关（临时本地端口）**同一请求体**，warmup 1 次后正式采样 5 次。

## 怎么跑

```bash
cd /home/mirror/projects/dev/aicoding/L1-model-gateway
# 前置：L0 引擎在 http://127.0.0.1:8000 运行
.venv/bin/python benchmark/run.py --samples 5 --out benchmark/results.json
```

- 脚本生成临时 `gateway.toml`（共享 PostgreSQL `l1` schema + 临时 trace 目录）、在随机空闲端口启动临时网关、签发
  `rpm_limit=0, daily_token_quota=0`（不限）的测试 Key，测完终止子进程。
- 输出 JSON 到 `benchmark/results.json`（gitignored）；TTFT 中位数开销 `< --max-overhead-ms`（默认 50ms）时
  退出码 0，否则退出码 1（可接 CI）。
- 可调参数：`--direct-url`、`--model`、`--samples`、`--warmup`、`--max-tokens`。

## 本次结果摘要（2026-12-26）

| 指标（中位数） | 直连 L0 | 经 L1 | 开销 |
|---|---:|---:|---:|
| TTFT | 46.28 ms | 53.40 ms | **+7.12 ms**（< 50 ms，通过） |
| 总延迟 | 683.70 ms | 683.53 ms | -0.17 ms（噪声内） |

原始采样表、复现命令与限制见 `../../benchmark/report.md`。
