# L1 模型网关 · 设计原理与取舍

> 目标是**可查的事实之外**的「为什么这样做」：关键决策、被放弃的替代方案、以及 MVP 边界内的让步。
> 模块/依赖/字段级约束见 `../../ARCHITECTURE.md`；成熟项目来源与采纳/不采纳对照见 `references.md`；
> 实测数字见 `../../findings.md` 与 `../../benchmark/report.md`。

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
- 模型名解耦：对外名与上游名可能不同（如对外 `qwen3-0.6b`、上游 `qwen2.5:7b`），
  借鉴 LiteLLM 的 `model_name` / `litellm_params.model` 分离与 one-api 的 `model_mapping`，
  给后端加可选的 `model_map`。不建全局模型别名表：别名归属后端，避免多个后端争抢同一个对外名时语义模糊。

## 3. 路由、冷却与回退：只对后端问题回退

- 候选后端 = `enabled` 且 `models` 命中请求模型（含 `"*"` 通配），按 `priority` 升序（数字小的先试）。
- **回退触发**（借鉴 one-api `shouldRetry()` 与 Portkey 按错误码回退）：
  - 连接失败 / 超时 / 上游 408 / 429 / 5xx：后端不可用或过载；
  - 上游 **401 / 403**：说明该后端的凭据或权限配错了，是**后端问题**，不能当成客户端 Key 错误，
    也不应把 401 透传给客户端（会误导排障）；回退到其他后端，全部失败则返回 502 `backend_auth_error`。
- **不回退**：上游 400 / 404 / 422 等客户端错误——请求本身有问题，重试另一个后端会掩盖问题、
  放大延迟，甚至产生不一致结果；原样透传状态码与错误体。
- **不对同一后端重试**（放弃 LiteLLM `num_retries` / Portkey retry）：生成类请求非幂等，
  同后端重试可能重复计费并拖长尾延迟；MVP 只需换到下一个候选后端。
- **冷却（借鉴 LiteLLM `allowed_fails` + cooldown、one-api 自动禁用渠道）**：
  内存记录每后端在 `fail_window_s` 内的可回退失败次数，达 `allowed_fails`（默认 3）后冷却 `cooldown_s`（默认 60s）。
  冷却不删候选、只把它们排到未冷却后端之后：若所有候选都在冷却仍按 priority 尝试，不以冷却为由直接失败。
  为什么不把自动禁用写进 DB（one-api 的做法）：那需要后台探活/恢复机制，MVP 不做；内存冷却只在进程内生效，
  重启即恢复，语义简单且不影响单进程验收。
- **流式首字节后不回退**：SSE 一旦向客户端输出了内容，再换后端会导致两个模型响应拼接、客户端无法解析。
  因此回退只在「尚未向客户端发送任何字节」时进行；流式实现上先完成建连、检查上游状态码并读到首个事件，
  才算建连成功并返回流。
- MVP 限 **1 级回退**（`max_attempts=2`）：与 BOUNDARY 一致；`attempts` 落库，后续若要拉长回退链可用数据证明是否值得。

## 4. 鉴权：哈希存储 + 不缓存 = 即时吊销

- Key 明文 `sk-aic-<32 hex>` 只在签发响应里返回一次；DB 存 `sha256` 与 `prefix`（展示用）。
  这是「DB 泄露不等于 Key 泄露」的最小成本做法，且无需可逆加密。
- 校验时实时查 DB、不缓存：吊销是安全动作，**立即生效优先于省一次缓存查询**。
  `l1.api_keys` 按 `key_hash` 唯一索引点查，本地 PG 延迟可接受；Key 变更频率低，暂不做进程内缓存。
- `tenant` 绑在 Key 上：上层按租户统计、按 Key 限流都从 Key 推导，客户端无法通过请求体伪造租户。
- 管理接口与业务接口分离令牌：客户端 Key 不能调 `/admin/*`；`AICODING_ADMIN_TOKEN` 未设置时只允许
  loopback 访问管理接口，保证本地开箱可用，同时在公网部署时强制配置。

## 5. 限流与配额：内存滑窗 + 按日聚合 + 预扣，接受单进程

- **RPM**：每 Key 一个滑动窗口（deque 时间戳，窗口 `limits.rpm_window_s` 默认 60s），内存实现，检查在后端调用之前。
  选滑动窗口而非固定桶：避免用户在桶边界打满两倍请求。
- **每日 token 配额**：已用 token 从 `usage` 表按 UTC 自然日 `SUM(prompt+completion)`。选 DB 聚合而非内存计数器：
  重启不丢、与用量报表同源、不需要额外的一致性维护；代价是每次 chat 前一次 `usage` 索引 SUM（现已由 Redis 在途预扣 + PG 聚合组合承担）。
- **预扣 + 结算（借鉴 one-api `PreConsumeTokenQuota` / `PostConsumeTokenQuota`）**：
  如果只做「请求前查已用、完成后记账」，并发的大请求可以同时通过校验而批量超卖配额。
  因此在内存中维护每 Key 当日的「在途预扣 token」：请求前按 `max_tokens`（未给则用
  `limits.default_reserve_tokens`，并限制在配额本身内）预扣，校验 `已用 + 在途 + 本次 > 配额` 即拒绝；
  完成后在 `finally` 里释放预扣，并写入实际 usage 行。故意不做 tokenizer 估算：网关不加载 tokenizer，
  用 `max_tokens` 是上界且零成本；不知道 `max_tokens` 时保守预扣默认值，属于可预期的误拒，可调配置。
- UTC 日界：避免时区/DST 歧义，和 `ts` 字段的 UTC 存储一致。
- `rpm_limit <= 0` / `daily_token_quota <= 0` 表示不限（借鉴 one-api `UnlimitedQuota`）：方便本地开发 Key 与
  「只统计不拦」的场景，避免为了跑通流程必须伪造一个大配额。
- MVP 明确不做分布式限流（BOUNDARY 非目标）。让位方案是后续把 `ratelimit.py` 实现替换为 Redis
  滑动窗口，接口（`check_rpm` / `reserve_quota` / `release_quota`）不变；`core/` 不依赖 `store/` 的细节。
- 为什么不把配额做成 DB 表里的「剩余额度」实时扣减（one-api 的 RemainQuota）：本项目的配额是「每日 token 配额」，
  自然日重置 + 以 `usage` 为唯一真相源，避免同一事实两处存储不一致；一天的边界靠 `ts` 前缀查询天然实现。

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

- 为什么快照而不在查询时 join 当前单价：改价后历史成本不应被改写；报表要可复盘
  （同 LiteLLM spend log 把 `model_group` 与实际部署都记下来的做法，我们也同时记 `requested_model` 与 `upstream_model`）。
- 为什么按 1M token 计价：与业界报价口径一致，避免小数位精度问题；落库统一美元。
- 为什么不采纳 new-api / LiteLLM 的分层定价、缓存计费、表达式定价：MVP 只统计输入/输出 token 线性单价，
  分层与缓存维度字段（`prompt_tokens_details` 等）留待后续迭代。

## 8. 存储：PostgreSQL `l1` schema（5 张表）+ Redis 短期状态

- 存储已统一收口到共享 PostgreSQL（`l1` schema，Flyway `migrations/V1–V5` 管理）；API Key 限额、渠道配置、
  用量账本都持久化在 PG，缓存/限流/配额在途预扣放 Redis（`aicoding:l1:rpm:*`、`aicoding:l1:quota:*`）。
- 五张表分工：`api_keys`（身份与限额）、`backends`（渠道主表）、`backend_models`（模型明细/别名/能力）、
  `backend_headers`（渠道专有请求头）、`usage`（不可变事件流，含 `endpoint` 区分 chat/embedding/rerank）。
  `usage` 只追加、不改写；聚合查询靠 `(ts)` / `(key_id, ts)` / `(tenant, ts)` 索引。
- 关系化拆分（V5）：从 `backends` 删除 `models` / `model_map` / `model_types` / `extra_headers` 四个 JSONB 列，
  改由子表承载；`BackendRecord` 在仓储层聚合回原字段，对外 JSON 形状不变。
- 后端配置「TOML seed + DB 权威」：首次启动把 TOML 里的后端写入 DB（同名已存在则保留 DB 值），
  之后 `PUT /admin/backends` 原子替换 DB 中的后端列表，避免重启时被 TOML 覆盖手动修改。
  对比 LiteLLM 的「文件声明的键归文件、未声明归 DB」双所有权模型：这里选更简单的单所有权，
  代价是 TOML 删掉后端后 DB 仍保留（需用管理 API 或 `backends set` 删除）。
- `api_keys` 不存明文，见 §4；管理面字段对齐 LiteLLM virtual key（`rpm_limit` / `daily_token_quota`），
  但不引入 `max_budget` / `budget_duration` 等额外预算维度。

## 9. 追踪：与上层同构的 Trace 事件（file JSONL / db PG 双模式）

网关的 Trace 事件直接采用父仓库 `docs/integration.md` 的统一格式，`layer="L1"`、`kind="llm"`：
`trace_id` 继承自上游请求头（缺失则生成），并下传后端与响应头，使 L2→L1→L0 的事件能按 `trace_id`
串成一棵树。`attrs` 里补网关特有信息（`backend`、`key_id`、`tenant`、`attempts`、`ttft_ms`、`stream`），
不新增顶层字段，保证 L5 评测读取 Trace 时无需按层分支解析。

- 默认 `file` 模式追加 JSONL（零依赖、L5 可直接消费）；微服务/dev-local 由 Nacos 下发 `db`，改走 `platform_bridge.trace_client` 直写 PG `traces.spans` + `traces.span_attributes`。
- Trace 写失败不能影响业务返回（与 L0 的处理一致：打 `event=degrade` 警告继续）。

## 10. 明确不做（MVP 之外）与演进方向

| 暂不做 | 原因 | 将来如何接 |
|---|---|---|
| 语义缓存 / 精确缓存 | BOUNDARY 排在后续迭代 | 在 `router` 前加 `cache` 层，键为归一化的请求体哈希 |
| OTel 全链路追踪 | 先 JSONL 满足 L5 消费 | `trace.py` 内部换 exporter，接口不变 |
| 管理后台 UI | 管理 API + CLI 已满足验收 | 任何前端都可直接对接 `/admin/*` |
| 多租户计费/支付 | 非目标 | `usage`/`costs` 聚合已按 tenant 分组 |
| 复杂路由（按难度/成本路由） | 非目标 | `Router` 的候选排序策略可替换 |
| 多实例 HA / Redis 分布式限流 | 非目标 | 见 §5，替换 `ratelimit.py` 实现 |
| 同后端重试 / 指数退避 / 加权负载均衡 / 渠道亲和 | 非目标（Portkey/LiteLLM/one-api 均支持） | 目前 `priority` 确定性排序；后续可把候选排序策略抽成可替换函数 |
| 渠道自动禁用持久化 + 定时探活 | 非目标 | 内存冷却已覆盖可用性保护；需要时在 `router.py` 加探活任务并写 `backends` 状态列 |
| 渠道自动禁用持久化 + 定时探活 | 非目标 | 内存冷却已覆盖可用性保护；需要时在 `router.py` 加探活任务并写 `backends` 状态列 |
