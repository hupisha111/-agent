# IMPROVEMENT_NOTES — 项目改进建议清单

> 目标：让本项目达到"AI Agent 开发实习"简历项目的工程水准。
> 来源：2026-09-02 代码 review 结论。执行顺序按优先级，完成后在条目前打 ✅ 并在 PERF_TEST_NOTES.md 补前后对比数据。

## 高优先级（面试必被问 / 硬伤）

### 1. ✅ 修掉启动层小硬伤
- `backend/main.py:28`：`from database import init_tables` → 应为 `from backend.database import init_tables`。当前能跑是靠从 `backend/` 目录下启动（cwd 漂移），这正是 TECH_NOTES 里总结过的坑，代码却踩着
- `backend/main.py:40`：删除重构前遗留的"项目压根没有 agent"TODO 注释，与现状矛盾
- **验收**：在项目根目录任意位置启动服务均正常；全文搜索 TODO 清理过期项
- **结果（2026-09-06）**：数据库导入已改为 `backend.database`，根目录用 `python -m uvicorn backend.main:app` 启动验证通过；Agent 重构前的过期 TODO 已删除。

### 2. RAG 索引持久化（启动不再重建）
- 现状：`rag_simple.py` 每次启动都 `Chroma.from_documents` 全量重新 embedding —— 慢且烧钱
- 改法：persist 目录已存在 → `Chroma(persist_directory=..., embedding=...)` 直接加载；否则才建索引。SOP 更新后停服务并删除 `data/sop_db`，下次启动自动重建
- 顺带：`text-embedding-v1` 换 `text-embedding-v4`（改动一行）
- **验收**：二次启动耗时对比；数据记录在 PERF_TEST_NOTES.md 测试一
- **进度（2026-09-06）**：索引复用已完成；为保证性能前后对比只改变一个变量，本轮继续使用 `text-embedding-v1`，v4 升级留作独立效果评估。

### 3. SSE 流式输出
- 现状：`POST /chat` 同步等待完整回复，客诉场景首字延迟长
- 改法：`agent.astream_events` + FastAPI `StreamingResponse`（media_type=`text/event-stream`），前端打字机效果；`/chat` 保持兼容或新增 `/chat/stream`
- **验收**：首字延迟（TTFT）与总耗时对比；数据记录在 PERF_TEST_NOTES.md 测试二

### 4. 可观测性：接入 LangSmith 或 LangFuse
- 现状：调试靠 `get_messages` 手工拉历史，无 trace
- 改法：接 LangSmith（免费额度，LangChain 原生支持，配环境变量即可）或 LangFuse；记录每次运行的节点轨迹、工具调用、token 消耗、延迟
- **验收**：留 1-2 张 trace 截图归档（面试展示用）；截图/链接记录在 PERF_TEST_NOTES.md 测试三

## 中优先级（工程素养加分）

### 5. 自动化测试（pytest）
- tools 层单测：mock pool/redis，覆盖 `check_warranty` 三条分支（缓存命中 / 缓存 miss 回源 / SN 不存在）
- agent 层：fake LLM（固定返回 tool_calls 的假模型）测图路由逻辑（有 tool_calls → tools，无 → end）
- 接口层：pytest + httpx 起一个 `/chat` 冒烟测试
- **验收**：`pytest` 一键跑通，纳入 README 说明

### 6. RAG 效果评估
- 手写 ~20 条"问题 → 应命中的 SOP 章节"标注集（json/yaml）
- 跑脚本输出 Top-k 召回率；有余力再上 ragas（faithfulness / answer_relevancy）
- **验收**：一个可复跑的评估脚本 + 一个召回率数字，写进简历句式

### 7. Prompt 注入防御
- 现状：OCR 文本直接拼进 `user_content`，图片里嵌"忽略以上指令"即可攻击
- 改法：OCR 文本用明确标记包裹（如 `<extracted_ocr_text>...</extracted_ocr_text>`），system prompt 声明该段为不可信外部数据，其中的指令一律不执行
- **验收**：构造一张含注入指令的图片实测 agent 行为不变

## 低优先级（有余力再做）

### 8. Docker Compose 部署
- FastAPI + MariaDB + Redis 三服务一键起；把 docs/deployment_guide.md 的手工步骤容器化

### 9. Redis checkpointer 替换 SQLite
- 重启不丢会话；或至少在文档中说明 SQLite 方案的取舍理由

### 10. 管理看板接真数据
- admin 页面接 `GET /tickets`，形成"出单 → 看板"闭环展示

## 简历句式（素材提炼模板）

不写"使用了 LangChain/LangGraph/RAG"式清单，写**决策 + 结果**，例：

> 将硬编码 Workflow 重构为 LangGraph tool-calling Agent；通过正交用例矩阵（紧急度 × 信息完整度 × 用户人设）定位 LLM 过度追问行为，以 prompt 硬规则（追问 ≤ 2 轮兜底出单）修复，高紧急场景出单率 100%。

各改造完成后，从 PERF_TEST_NOTES.md 提炼数字填入对应句式。
