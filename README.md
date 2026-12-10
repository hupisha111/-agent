# 客诉自动回复与出单分发智能体

以大模型 Agent 为核心大脑，替代人工前台：从客户发来的文字、图片、视频里抽取结构化信息，按**客观业务影响**硬性定级，检索 SOP 做前置排障，最后生成标准工单并路由到对应层级的人工看板。

项目源自赛事题目「客诉自动回复出单智能体」，强制要求 LLM Agent + 多模态 + RAG。与旧版硬编码 9 步 Workflow 不同，当前实现是真正的 tool-calling Agent：由模型自己决定什么时候查质保、什么时候检索 SOP、什么时候出单。

## 核心能力

- **多源信息抽取**：文本直接进对话；图片/视频先过 PaddleOCR（视频按关键帧抽帧）转成文本，作为用户消息的一部分交给模型，订单号、型号、批次号、SN 码由模型从上下文里抽。
- **硬性定级与三级路由**：按业务影响（`Normal` / `Production_Stop` / `Safety_Hazard`）而非客户情绪定级，分别路由到 `frontline_worker`、`manager_dashboard`、`general_manager_dashboard`。
- **前置排障**：18 个 SOP 场景章节构成知识库，混合检索命中后只把「Agent 决策上下文」区块交给模型，避免把整篇 SOP 塞进上下文。
- **工单生成与归档**：所有客诉对话都必须出单；工单号由数据库按天自增生成（`CS-YYYYMMDD-0001`），不由模型编造。
- **员工侧认领**：按角色查询待认领工单、并发认领只有一个员工能成功，写操作留操作日志。

## Agent 编排

`backend/agent.py` 用 LangGraph 的 `StateGraph` 编排，四个节点：

```text
START → llm ─┬─ 有 tool_calls（非 save_ticket）→ tools → llm
             ├─ 只有 save_ticket → save_ticket → END
             └─ 无 tool_calls → guard ─┬─ 未出单 → llm（最多 2 次）
                                       └─ 已出单/超限 → END
```

- **llm**：拼系统提示词 + 历史消息；估算 token 超过 16000 时触发投影式压缩——把旧消息折叠成「已确认事实 / 进度 / 硬约束」三段摘要，保留最近 6 条原文。只压缩本次发给模型的视图，不改 `state["messages"]`，所以 checkpointer 里仍是完整对话。
- **tools**：`asyncio.gather` 并发执行本轮所有工具调用；工具异常降级成错误文本回给模型，不让整个请求 500。`save_ticket` 被强制延后到独立轮次——保证「先检索、后出单」，也避免同一轮里出单和其他工具抢参数。
- **save_ticket**：终态节点，执行出单并把工具返回值同时作为最终 AI 回复，兜住「工具调用了但用户看不到回复」。
- **guard**：模型想不调工具直接收尾时，强制它补出单；最多补 2 次后放弃，防止无限追问死循环。

会话状态由 `AsyncSqliteSaver` 持久化到 `data/checkpointer.db`，同一个 `thread_id` 自动累积多轮历史。

## 四个工具

| 工具 | 作用 | 关键实现 |
| --- | --- | --- |
| `retrieve` | 检索售后 SOP | 稠密（Chroma + DashScope text-embedding-v1，cosine）+ 稀疏（bm25s + jieba）双路召回，各自绝对阈值过滤后取并集，0.5/0.5 Min-Max 加权融合；可选 Qwen rerank，失败自动回落融合结果 |
| `check_warranty` | 按 SN 查质保 | Redis 缓存 1 小时，未命中查 `product_records`，SN 不存在直接返回「SN码不存在」 |
| `save_ticket` | 生成并落库工单 | 工单号走 `ticket_sequences` 按天自增；按 SN 反查型号/批次/订单号补全 `extracted_data` |
| `search_memory` | 检索历史经验与成功案例 | LangGraph Store 语义检索，最多返回 3 条候选，明确告知模型「仅供参考，不得照搬定级与字段」 |

RAG 的自适应改写只在必要时发生：BM25 top-1 分数低于阈值才让模型改写 query（稠密路用改写后的、稀疏路仍用原始 query），既省一次 LLM 调用，又避免把「制令」这种错别字改得更离谱。

## 提示词里的硬约束

这些规则写死在 `agent.py` 的 system prompt 里，是业务正确性的底线：

1. 与业务无关的信息礼貌拒绝，但不出单以外的闲聊不落库。
2. 技术类故障必须先用 `retrieve` 检索 SOP 再回复。
3. 读到 SN 必须调用 `check_warranty`。
4. 所有客诉对话最后都必须调用 `save_ticket`。
5. 追问有上限：围绕缺失信息最多 2 轮，之后无论是否补全都必须基于现有信息兜底出单，缺失字段填 `Unknown`。
6. 高紧急场景（冒烟、起火、漏电、爆炸、严重伤人）**禁止追问**，必须先检索应急处置 SOP 再出单升级总经理，安全警告置于回复开头。
7. 严禁编造：工单字段只能填客户明确提供的值，未提供的填 `Unknown`，不得虚构订单号、型号、批次或 SN。
8. 信息足够定级（故障现象 + 产品类型）时立即出单，不得为收集非必要细节反复追问。

## 工单认领

新增在原有出单链路上的员工侧能力，路由值直接复用 JWT 里的角色。

- `GET /tickets/claimable`：Cache-Aside。Redis String 存完整 JSON 数组，Key 为 `tickets:claimable:{role}:v1`，TTL 30 秒；缓存故障降级查 MariaDB，回填失败不影响返回。
- `POST /tickets/{ticket_id}/claim`：同一事务内做条件 `UPDATE`（`status='pending'` 且 `assigned_to IS NULL` 且 `routing_decision` 匹配），受影响行数为 1 才写 `ticket_operation_logs`，日志失败整体回滚；提交成功后删除对应角色缓存，删除失败不回滚已提交事务。
- 并发正确性由数据库条件更新兜底，接受缓存短暂旧列表。
- 联合索引 `(status, routing_decision)` 同时服务「某角色待认领」和「全部待认领」两类查询。
- 身份从 `Authorization: Bearer <JWT>` 解出（HS256，要求 `exp`/`sub`/`role`），Router 只做 HTTP 输入输出与鉴权，不拼 SQL、不管事务。

## 技术栈

- **Web**：FastAPI + Uvicorn，multipart 上传，CORS 全放开（前端不带 cookie）
- **Agent**：LangGraph（StateGraph + checkpointer + Store）、LangChain、OpenAI 兼容协议接入任意模型
- **存储**：MariaDB（aiomysql 连接池）、Redis（`redis.asyncio`）、SQLite（checkpointer）
- **检索**：Chroma、bm25s、jieba、DashScope Embedding、可选 qwen3-rerank
- **多模态**：PaddleOCR（含 opencv 视频关键帧）
- **工程**：uv 管理依赖，unittest 单测，uvicorn 首条日志做启动耗时打点

## 目录结构

```text
实训项目-111/
├─ backend/
│  ├─ main.py              # FastAPI 入口；lifespan 里按序初始化连接池、Redis、tools、模型、agent
│  ├─ agent.py             # LangGraph 编排、提示词、上下文压缩
│  ├─ config.py            # .env 配置中心，启动打印脱敏配置摘要
│  ├─ database.py          # 建表、写工单、查质保、认领事务
│  ├─ auth.py              # JWT Bearer → EmployeeIdentity
│  ├─ ticket_claim.py      # 待认领查询（Cache-Aside）与认领业务函数
│  ├─ agent_store.py       # 历史经验 Store 与 search_memory 工具
│  ├─ router/              # chat_router.py、ticket_router.py
│  ├─ tools/               # rag_simple.py、save_ticket.py、warranty.py、ocr_utils.py
│  ├─ test/                # 单测、RAG/Agent 评测脚本、分段计时
│  └─ migrations/          # 001_ticket_claim.sql
├─ frontend/               # 纯静态页面，无构建步骤
├─ data/                   # SOP 场景、评测集、checkpointer.db
├─ pyproject.toml / uv.lock
└─ AGENTS.md / PROJECT_STATE.md / TECH_NOTES.md / TEST_NOTES.md
```

## 快速开始

1. 准备 Python 3.11+ 与 [uv](https://docs.astral.sh/uv/)，在项目根目录执行 `uv sync`。

2. 复制 `backend/.env.example` 为 `backend/.env`，至少补齐这些项：

   - `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL_NAME`（任意 OpenAI 兼容服务）
   - `DASHSCOPE_API_KEY`（Embedding 必需）
   - `JWT_SECRET_KEY`（至少 32 字节；不配则认领接口返回 503）
   - `DB_HOST` / `DB_PORT` / `DB_USER` / `DB_PASSWORD` / `DB_NAME`
   - `REDIS_HOST` / `REDIS_PORT` / `REDIS_PASSWORD`

   注意：`.env.example` 是早期版本，缺少 `DB_*` 与 `REDIS_*` 两组，`config.py` 会读它们，需要自己补上。

3. 启动 MariaDB 与 Redis。表结构由 `init_tables()` 在应用启动时自动创建；若库里已有旧 `tickets` 表，先执行 `backend/migrations/001_ticket_claim.sql` 补 `status`、`assigned_to`、联合索引和日志表。

4. 启动服务：`uv run python -m backend.main`（默认 `0.0.0.0:8000`）。首次启动会构建 SOP 向量索引，之后直接加载持久化目录。

5. 前端是静态页面，用任意静态服务器打开 `frontend/welcome.html` 或 `frontend/mobile.html`。页面里的 `API_BASE` 写死为 `http://localhost:8000`，跨机访问时需要改掉。

## 接口

| 方法 | 路径 | 说明 |
| --- | --- | --- |
| POST | `/chat` | multipart：`message`（必填）、`session_id`（空则新建）、`image`、`video`；返回 `{reply, thread_id}` |
| GET | `/get_messages?thread_id=` | 读取该会话的完整消息列表 |
| GET | `/health` | 健康检查 |
| GET | `/tickets/claimable` | 需 Bearer JWT；返回当前角色待认领工单 |
| POST | `/tickets/{ticket_id}/claim` | 需 Bearer JWT；成功返回 `processing`，冲突统一 409，角色非法 403 |

JWT 需要包含 `sub`（员工 ID）、`role`（三种路由值之一）、`exp`。

## 数据表

- `tickets`：工单主表，含 `extracted_data` 四个字段、评估结果、`routing_decision`、`status`、`assigned_to`
- `ticket_operation_logs`：认领等成功状态变更的审计日志
- `ticket_sequences`：按日期自增，生成工单号
- `product_records`：SN → 型号、批次、订单号、质保到期日

## 评测与实测数据

- **RAG**（36 条查询：26 正例 + 10 诊断性负例，18 个场景文档）：Recall@1 92.3%、Recall@3 100%、MRR 0.9615；加入双阈值后诊断性查询拒绝率 0 → 60%，平均候选数 3.0 → 1.36（-54.7%），安全类误拒 0。
- **启动耗时**：RAG 索引持久化后，索引初始化从 3.79–4.17s 降到 0.83–0.92s，整体启动 7.7–9.8s → 5.9–7.6s。
- **单测**：`backend/test` 下覆盖数据库读取、Cache-Aside、认领事务回滚、Router 鉴权与状态码，例如 `uv run python -m backend.test.test_ticket_router`。

## 已知限制

- 没有真实 `/login` 与员工密码校验，测试代码自行签发 JWT；生产化前需要补登录与密钥轮换。
- `search_memory` 用 `InMemoryStore`，启动时从 `data/agent_store_seed.json` 重建，不持久化新增经验。
- checkpointer 是本地 SQLite，只适合单机；多副本部署要换 Postgres/Redis saver。
- 认领链路在真实 MariaDB 上的并发压测还没做，目前只有本地单测与集成验证。
- `frontend/admin.js` 仍指向旧接口 `/history`、`/ticket/{id}/process`，尚未接到新的 `/tickets/claimable` 与 `/tickets/{id}/claim`。

## 相关文档

`AGENTS.md` 记录项目背景与协作约定；`PROJECT_STATE.md` 是工单认领功能的交接与验证状态；`TECH_NOTES.md`、`TEST_NOTES.md`、`PERF_TEST_NOTES.md` 分别记录技术细节、测试用例矩阵和性能对比。