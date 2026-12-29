> **历史快照**：本报告数据为 2026-12-26 实测（当时网关使用临时 SQLite）；现存储已统一 PostgreSQL `l1` schema，延迟数据仍具参考性，运行方式见 [`../docs/reference/benchmark.md`](../docs/reference/benchmark.md)。

# L1 网关延迟开销 Benchmark 报告

- 日期：2026-12-26
- 模型：`qwen3-0.6b`（L0 引擎，运行于 `http://127.0.0.1:8000`）
- 对比：直连 L0 `POST /v1/chat/completions` vs 经 L1 网关（随机本地端口，临时 SQLite）
- 请求：`stream=true`、`max_tokens=32`、`temperature=0`、`enable_thinking=false`、
  `stream_options.include_usage=true`、prompt=「用一句话介绍北京。」
- 采样：warmup 1 次 + 正式 5 次（单机回环，串行请求）
- 复现命令：

```bash
cd /home/mirror/projects/dev/aicoding/L1-model-gateway
.venv/bin/python benchmark/run.py --samples 5 --out benchmark/results.json
```

> `benchmark/results.json` 为 gitignored 原始数据；下表数据来自本次实测。

## 汇总（ms）

| 指标 | 直连 L0 中位数 | 经 L1 中位数 | 开销（中位数差） | 直连 mean / min / max | L1 mean / min / max |
|---|---:|---:|---:|---|---|
| **TTFT（首 token）** | 46.28 | 53.40 | **+7.12** | 49.23 / 42.17 / 58.78 | 51.84 / 42.20 / 56.48 |
| 总延迟（到 `[DONE]`） | 683.70 | 683.53 | **-0.17** | 680.39 / 665.76 / 692.07 | 680.11 / 663.88 / 690.27 |

## 原始采样

| 序号 | 直连 TTFT | 直连总延迟 | L1 TTFT | L1 总延迟 |
|---:|---:|---:|---:|---:|
| 1 | 46.05 | 688.44 | 56.48 | 690.27 |
| 2 | 58.78 | 672.00 | 54.53 | 683.53 |
| 3 | 42.17 | 665.76 | 52.59 | 673.11 |
| 4 | 52.89 | 683.70 | 42.20 | 663.88 |
| 5 | 46.28 | 692.07 | 53.40 | 689.76 |

每请求 chunk 数直连/经网关均为 20（网关逐事件透传，无丢块/无合并）。

## 结论

- **TTFT 中位数开销 +7.12 ms，远低于 BOUNDARY 的 `< 50 ms` 验收线**（verdict: pass，脚本退出码 0）。
- 总延迟中位数差 -0.17 ms，落在测量噪声内：网关逐块透传、不缓冲，不改变生成速度。
- 采样波动约 ±10 ms（L0 调度/GPU 抖动），单次结果仅供参考；但 5 次采样的 TTFT 差值最大也未接近 50 ms。
- 局限：单机回环、串行 5 次、未覆盖并发/大 payload；并发与多后端切换的延迟开销留给后续迭代测量。
