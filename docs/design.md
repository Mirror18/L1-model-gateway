# L1 模型网关 · 设计原理与取舍

> 目标是**可查的事实之外**的「为什么这样做」：关键决策、被放弃的替代方案、以及 MVP 边界内的让步。
> 模块/依赖/字段级约束见 `../ARCHITECTURE.md`；实测数字见 `../findings.md` 与 `../benchmark/report.md`。

## 1. 定位：编排层，不是推理层

L1 只做「把一次 OpenAI 协议调用，安全、可控、可计量地转给某个后端」，不做任何推理、不加载权重、不碰
tokenizer。这样带来三个直接约束：

- 不引入 torch / transformers：网关只需 CPU 与很少内存，可以和后端（可能占满显存）共存于同一台机器。
- 后端能力差异（模型名、上下文长度、是否思考）**不**由网关解释，一律透传由后端处理。
- 若接入新的模型提供方，只要它遵守 OpenAI 兼容协议，就只是新增一段配置。

## 2. 后端抽象：单一 `OpenAICompatClient`

L0 引擎、Ollama、云端 API 在协议层已经对齐到 OpenAI 风格：L0 本身就是 OpenAI 兼容 API，
Ollama 提供 `/v1/chat/completions`，主流云端也是同协议。因此网关只实现**一个** httpx 客户端，
差异全部收敛到配置字段（`base_url`、`api_key_env`、`models`、`priority`、单价、超时）。

- 被放弃的方案：为每类后端写独立 adapter + 能力协商（tools/vision/stream 支持矩阵）。
  代价是成倍分支与测试面，而 MVP 只需要 chat + models + stream。
- 代价：个别后端细节（如 Ollama 原生 API 的 `keep_alive`）无法配置。可接受：需要时用标准 OpenAI 字段表达，
  或者未来在 `backends/` 下新增适配器而不改 `core/`。

## 3. 路由与回退：只对「可用性失败」回退

- 候选后端 = `enabled` 且 `models` 命中请求模型（含 `"*"` 通配），按 `priority` 升序。
- **回退触发**：连接失败、超时、上游 5xx、上游 429。这些都是「后端本身不可用或过载」。
- **不回退**：上游 4xx（400 参数错误、401 后端凭据错、404 模型不在该后端）。这些是确定性错误，
  重试另一个后端会掩盖问题、放大延迟，甚至对同一请求产生不一致结果；直接透传原始状态码与错误信息，
  排障更清晰。
- **流式首字节后不回退**：SSE 一旦向客户端输出了内容，再换后端会导致两个模型响应拼接、客户端无法解析。
  因此回退只在「尚未向客户端发送任何字节」时进行；流式实现上先完成建连与上游状态码检查，再开始 yield。
- MVP 限 **1 级回退**（最多 2 次尝试）：与 BOUNDARY 一致，避免级联重试拖长尾延迟；
  `attempts` 字段落库，方便后续如果把回退链拉长，可以用数据证明是否值得。

## 4. 鉴权：哈希存储 + 不缓存 = 即时吊销

- Key 明文 `sk-aic-<32 hex>` 只在签发响应里返回一次；DB 存 `sha256` 与 `prefix`（展示用）。
  这是「DB 泄露不等于 Key 泄露」的最小成本做法，且无需可逆加密。
- 校验时实时查 DB、不缓存：吊销是安全动作，**立即生效优先于省一次内存/数据库查询**。
  单进程 SQLite 点查在这个量级（MVP、本地/单人部署）不是瓶颈；接入 Redis/Postgres 时缓存才有意义。
- `tenant` 绑在 Key 上：上层按租户统计、按 Key 限流都从 Key 推导，客户端无法通过请求体伪造租户。
- 管理接口与业务接口分离令牌：客户端 Key 不能调 `/admin/*`；`AICODING_ADMIN_TOKEN` 未设置时只允许
  loopback 访问管理接口，保证本地开箱可用，同时在公网部署时强制配置。

## 5. 限流与配额：内存滑窗 + 按日聚合，接受单进程

- **RPM**：每 Key 一个 60s 滑动窗口（deque 时间戳），内存实现，检查在后端调用之前。
  选滑动窗口而非固定桶：避免用户在桶边界打满两倍请求。
- **每日 token 配额**：从 `usage` 表按 UTC 自然日 `SUM(prompt+completion)`。选 DB 聚合而非内存计数器：
  重启不丢、与用量报表同源、不需要额外的一致性维护；代价是每次 chat 前一次索引 SUM，单进程 SQLite 可接受。
- UTC 日界：避免时区/DST 歧义，和 `ts` 字段的 UTC 存储一致。
- MVP 明确不做分布式限流（BOUNDARY 非目标）。让位方案是后续把 `ratelimit.py` 实现替换为 Redis
  滑动窗口，接口（`check_rpm`）不变；`core/` 不依赖 `store/` 的细节，替换成本可控。

## 6. 流式透传与 usage 采集的矛盾与解法

要求是「不缓冲、首 token 延迟增加 < 50ms」，但成本/配额统计需要准确的 prompt/completion token 数。

- 拒绝的方案 A：网关自己 tokenize 请求和输出。需要引入 tokenizer，且不同后端 tokenizer 不同，数值不准。
- 拒绝的方案 B：按字符数估算。成本统计失真，违背「统计与实际一致」的验收标准。
- 采用方案：**内部注入 `stream_options={"include_usage": true}`**。OpenAI 兼容后端（含 L0）会在
  最后一个 chunk 返回精确 usage。网关在透传流时旁路该 chunk：
  - 客户端没要求 `include_usage` → usage chunk 被吞掉，不污染客户端的 chunk 序列；
  - 客户端要求了 → 原样转发，同时用于记账。
  这样既不缓冲、又不估算，`ttft` 也能从首 chunk 到达时间直接测量。
- 代价：依赖后端支持该字段。L0 已支持；对忽略该字段的后端，网关如实记 0 并标注 `usage_source="unknown"`，
  不编造数字。

## 7. 成本：按后端单价快照计价

单价属于「后端 + 模型」的经济属性，挂在后端配置（`price_input_per_1m_usd` / `price_output_per_1m_usd`），
不放在网关全局。每次请求按**实际命中的后端**和**请求时刻的单价**计算 `cost_usd` 并随 `usage` 行快照落库。

- 为什么快照而不在查询时 join 当前单价：改价后历史成本不应被改写；报表要可复盘。
- 为什么按 1M token 计价：与业界报价口径一致，避免小数位精度问题；落库统一美元。

## 8. 存储：SQLite 三张表

- 选 SQLite（WAL）而不是 PostgreSQL：MVP 单进程，零运维、单文件、有事务和 SQL 聚合，
  足以支撑 keys / backends / usage 三类查询；避免为了 MVP 引入外部服务依赖。
- 三张表分工：`api_keys`（身份与限额）、`backends`（运行时可管理配置）、`usage`（不可变事件流）。
  `usage` 只追加、不改写；聚合查询靠 `(ts)` / `(key_id, ts)` / `(tenant, ts)` 索引。
- 后端配置「TOML seed + DB 权威」：首次启动把 TOML 里的后端写入 DB，之后 `PUT /admin/backends` 改 DB，
  避免重启时被 TOML 覆盖手动修改。TOML 是初始值来源，不是每次启动的强制同步源。

## 9. 追踪：与上层同构的 JSONL

网关的 Trace 事件直接采用父仓库 `docs/integration.md` 的统一格式，`layer="L1"`、`kind="llm"`：
`trace_id` 继承自上游请求头（缺失则生成），并下传后端与响应头，使 L2→L1→L0 的事件能按 `trace_id`
串成一棵树。`attrs` 里补网关特有信息（`backend`、`key_id`、`tenant`、`attempts`、`ttft_ms`、`stream`），
不新增顶层字段，保证 L5 评测读取 Trace 时无需按层分支解析。

- 为什么写文件而不接 OTel：BOUNDARY 明确把 OTel 放在非目标；JSONL 零依赖、天然可读，L5 可直接消费。
- Trace 写失败不能影响业务返回（与 L0 的处理一致：打警告继续）。

## 10. 明确不做（MVP 之外）与演进方向

| 暂不做 | 原因 | 将来如何接 |
|---|---|---|
| 语义缓存 / 精确缓存 | BOUNDARY 排在后续迭代 | 在 `router` 前加 `cache` 层，键为归一化的请求体哈希 |
| OTel 全链路追踪 | 先 JSONL 满足 L5 消费 | `trace.py` 内部换 exporter，接口不变 |
| 管理后台 UI | 管理 API + CLI 已满足验收 | 任何前端都可直接对接 `/admin/*` |
| 多租户计费/支付 | 非目标 | `usage`/`costs` 聚合已按 tenant 分组 |
| 复杂路由（按难度/成本路由） | 非目标 | `Router` 的候选排序策略可替换 |
| 多实例 HA / Redis 分布式限流 | 非目标 | 见 §5，替换 `ratelimit.py` 实现 |
