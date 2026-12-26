# L1 · P4 阶段报告：OpenAI API、流式透传与 Trace

## 目标

提供 `/healthz`、`/v1/models`、`/v1/chat/completions`（非流式 + SSE 逐块透传），统一 Trace 与 `X-Trace-Id`。

## 做了什么

- `gateway/api/app.py` + `openai.py` + `trace.py` + `errors.py` + `context.py`。
- SSE 事件级透传不缓冲；客户端未请求 `include_usage` 时内部注入 `stream_options.include_usage=true` 采集 usage，仅含 usage 的末 chunk 不转发给客户端。
- 透传/生成 `X-Trace-Id`，每请求追加 `layer="L1", kind="llm"` 事件到 `$AICODING_TRACE_DIR/trace.jsonl`。

## 遇到的问题与解决

- 流式 usage 采集与客户端协议兼容：内部注入 + 选择性吞掉 usage chunk，保证 token 记账准确且不改变未请求方的响应形态。
- 测试中 `TestClient` 跑真实 httpx 连接池报 `Event loop is closed`：改用 `with TestClient(app)` 单事件循环（记入 `findings.md`）。

## 验收对照

| 验收项 | 结果 |
|---|---|
| 非流式 + SSE 透传 | ✅ TestClient + stub 后端全绿 |
| `X-Trace-Id` 与 Trace JSONL 字段 | ✅ 贯穿且字段齐全 |
| 流式 usage 不泄漏 | ✅ `test_stream_passthrough_hides_usage_chunk_by_default` |
