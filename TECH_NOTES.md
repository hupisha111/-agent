# TECH_NOTES — 实训项目-111 技术复盘

> 一路从"让服务启动起来"到"服务能跑"的过程中，实打实踩过/问过的技术点。
> 按从底到顶的层次组织，每一层都是项目里的真实代码位置。
> 最后更新：2026-09-01

---

## 一、底层基础：Python 与文件系统

- **路径锚定**
  - 相对路径锚在"进程启动位置"（cwd），会漂移，任何目录启动就出错
  - `Path(__file__).resolve()` 锚在"代码文件位置"，稳定
  - 锚定代码位置后，用 `.parent` 链往上走，再拼到目标（参考 `rag_simple.py` 的 `BASE_DIR`）
- **数据/代码分离**：SOP 文档是数据资源，放项目根 `data/`，不依赖任何代码位置
- **闭包/工厂模式**：`make_xxx(deps)` 把外部依赖（pool、redis）包进去，返回内部 `@tool` 函数 —— 依赖注入代替全局 import
- **依赖注入 vs import**：import 导入代码，函数参数传运行期对象；service 层永远不碰 `app.state`
- **dataclass vs Pydantic**：dataclass 只是省写 `__init__`，不校验不转换；Pydantic 加运行时校验、类型转换、JSON 序列化、嵌套模型、Field 约束

## 二、基础设施：数据库与缓存

- **Windows 服务机制**：MariaDB/Redis 注册成系统服务，跑在 Session 0（无窗口、开机自启）——"没启动"常常是错觉。`tasklist | grep -iE "mysqld|mariadb|redis"` 可查
- **惰性连接**
  - `aiomysql.create_pool()` 只建连接池对象，真连发生在 `pool.acquire()` 执行 SQL 时
  - `redis.Redis(...)` 只建客户端对象，真连发生在第一次操作（get/set/ping）时
  - 推论：Redis 挂了启动可能不报错，等业务才爆 —— "启动不报错 ≠ 依赖都健康"
- **库 vs 表层级**：`CREATE DATABASE`（建库）和 `CREATE TABLE`（建表）是两层。`init_tables(pool)` 只负责建表，建库要手动做一次
- **SQL 细节**：字段尾逗号 → 1064 语法错；`CREATE TABLE IF NOT EXISTS` 幂等，第二次启动报 `already exists` 是正常噪音
- **Redis 用途**：key-value 存会话相关状态，thread_id 是天然的 key

## 三、RAG 检索链路（`backend/tools/rag_simple.py`）

- **文本加载与切分**：`TextLoader` → `RecursiveCharacterTextSplitter`
  - `separators=["\n\n", "\n", "。"]`：优先级从高到低
  - `chunk_size` / `chunk_overlap`（500/50，待优化）
- **Embedding 封装**：`DashScopeEmbeddings` 帮你处理了鉴权、批量（BATCH_SIZE 按模型不同：v1/v2=25, v3/v4=10）、tenacity 重试、异常翻译——你只需填对模型名 + key
- **embedding vs rerank 是两种模型**：`text-embedding-v1/v2/v3/v4`（向量化）vs `gte-rerank-v2`（重排序），服务路径不同，填错就 400
- **Chroma 参数名**：`from_documents(..., embedding=...)` 是单数，不是 `embeddings`（查本地源码确认）
- **混合检索**：稠密（向量）+ 稀疏（bm25s + jieba 分词）→ 各自 min-max 归一化 → 加权求和融合
- **query 重写**：LLM 把用户问题改写成语义更清晰的表述再检索
- **冷启动缓存**：jieba 首次建词典存 `Temp\jieba.cache`，第二次启动快

## 四、LLM 与 Agent 架构（`backend/agent.py`）

- **init_chat_model**：OpenAI 兼容协议要显式传 `model_provider="openai"` + `api_key` + `base_url`，模型名不能靠推断
- **LangGraph 结构**：`llm_node` → `tools_node`（循环）→ `should_continue` 条件边 → `StateGraph.compile(checkpointer)`
- **checkpointer / thread_id**：agent 靠 `configurable.thread_id` 记住多轮上下文，同一个 thread_id 的多次调用累加历史 —— 这是"多轮对话"的命门
- **InMemorySaver**：内存版，重启丢；换 Redis 版 checkpointer 才能跨重启持久

## 五、OCR 与视觉处理（`backend/tools/ocr_utils.py`）

- **PaddleOCR 生态**：PP-OCRv6 的 det/rec + 方向分类 + 文档矫正模型，模型缓存到 `.paddlex`（首次下载，之后用缓存）
- **opencv 包冲突（踩过的大坑）**
  - 症状：`module 'cv2' has no attribute 'IMREAD_COLOR'`
  - 根因：opencv-python 5.0 + opencv-contrib-python 4.10 并存，`cv2/__init__.py` 丢失，cv2 变空 namespace package（`cv2.__file__` 为 None、`dir(cv2)` 为空）
  - 诊断：查 `cv2.__version__` / `cv2.__file__` / `dir(cv2)`
  - 修复：卸掉两个 opencv 包 → 清残留 `site-packages/cv2` → 重装一个 opencv-contrib-python
- **关键帧检测**：视频用 `cv2.absdiff` 像素差异提关键帧，text 去重取 max(confidence)

## 六、Web 框架：Controller 层（`backend/router/chat_router.py` 待重建）

- **HTTP 无状态**：每个请求独立，靠请求里带的标识（thread_id）人为串成"会话"
- **TCP/IP 不稳定**：IP 会变（DHCP/NAT/移动网），端口每次请求都换 —— 不能拿连接当会话标识
- **UUID 会话标识**：前端生成、存 localStorage、每次请求带在 body 里；钥匙丢了就续不上（历史还在后端，但没钥匙打不开），除非登录
- **localStorage vs cookie**：cookie 会自动发给服务器，localStorage 不自动发
- **Controller = 翻译层**：只做 HTTP 请求 ↔ service 调用的转换，不写业务逻辑
- **Pydantic 请求体**：类声明即校验，缺字段/类型错自动 422，自动生成 `/docs` 文档
- **lifespan**：启动钩子（建池/建表/初始化依赖），关闭钩子（关连接）

## 七、日志与调试方法论

- **print vs logger**：print 是给自己看的临时便签；logger 带级别/来源/时间，可分级、可关、可定向到文件
- **logger 解剖**：`getLogger(__name__)` 领记账本（自动带上模块来源）；`basicConfig(level, format)` 定阈值和格式；handler 定输出地
- **traceback 阅读法**：从底部 raise 往上，找第一个**你自己的文件**；tenacity 等重试框架是噪音
- **错误分级心态**：不是所有红字都是错 —— `already exists`、`ccache` 提示、`Could not find files` 都是无害噪音

---

## 当前进度（截至 2026-08-21）

- ✅ MariaDB / Redis 连通（Windows 服务后台运行）
- ✅ 4 个 tool 初始化完成（save_ticket / rag / ocr / warranty）
- ✅ model / memory / agent 组装完成，服务能启动（0.0.0.0:8000）
- ⬜ Controller 层（chat_router）待重建并挂载 —— 当前服务无任何路由

---

## 八、项目认知梳理（2026-08-29，面试复习用）

> 从"骨架 → 模块协作 → 数据底座 → 智能核心"四条主线，总结这个项目让我真正掌握的东西。

### 1. 架构：LangGraph 改造 + 三层架构

- 三层架构：controller / service / mapper（从 Java SpringBoot 学来）。本项目：chat_router（controller）、tools+agent（service）、database.py（mapper）
- **LangGraph 改变的是 service 层的编排方式**：硬编码 = 写死的步骤序列；Agent = 节点+边+状态的状态机，由 LLM 运行时决定"下一步调哪个工具、是否循环、何时结束"。代码只提供 tools（能干什么）和图骨架，**决策权从代码转移到 LLM**
- LangGraph 三个核心概念：**State**（节点间流动的数据）、**Node**（处理步骤）、**Edge**（连接，条件边如 should_continue 决定继续/结束）
- **checkpointer + thread_id = 记忆落点**，多轮对话续上的原因
- 分层（职责边界）与 LangGraph（service 内部实现）不冲突，可共存

### 2. 模块协作：依赖注入 / 路径锚定

- **路径必须锚定，不能写"相对位置"**：相对路径基于 cwd（进程启动位置）会漂移；`Path(__file__).resolve().parent.parent` 锚在代码文件位置才稳定
- **闭包工厂 = 依赖注入（DI）的一种实现**：对象在 lifespan 统一初始化，`make_xxx(pool)` 把实例闭包传进去
- **import vs 依赖注入**：import = 编译期导入代码；DI = 运行期传对象实例（可换 mock、模块解耦）。这就是 IoC/DI，面试必问
- 为什么 service 层不碰 `app.state`：全局单例 = 耦合；只认注入进来的对象 = 解耦

### 3. 数据库与 Redis

- **三层连接**：pool（连接池，复用连接）→ conn（一条连接 = 一个会话/事务）→ cursor（执行 SQL、拿结果）
- **建库 vs 建表是两层**：
  - 建库（CREATE DATABASE）= 盖楼，必须手动前置一次（连接串要连上库才能执行 SQL）
  - 建表（CREATE TABLE IF NOT EXISTS）= 摆货架，幂等，lifespan 里每次启动跑不报错
  - 表结构变更（ALTER TABLE）不自动，永远是手工迁移
- **并发安全出单**：ticket_sequences 计数表 + `INSERT ... ON DUPLICATE KEY UPDATE seq = seq + 1` 原子递增 → 工单号服务端权威生成、并发唯一（不靠 LLM 编造）
- **SQL 态度**：不背语法 ≠ 不理解语义；语法交 AI，设计（建什么表/主键/并发）自己想清楚
- Redis = 缓存（内存快、有 TTL），warranty 走 Redis→DB 两层；数据库 = 持久化。踩过 protocol=2 兼容坑（老 Redis 不认 RESP3）

### 4. RAG 混合检索

- 离线准备：加载 → 切分 → 向量化（建稠密库）+ jieba 分词建倒排索引（稀疏）
- **chunk_size 怎么定**：太小语义被切散，太大噪声稀释向量。经验中文 300~500 字 + 10~20% 重叠（本项目 500/50）；重叠防止句子在块边界被切断。结构化文档（SOP 条目式）按语义块/标题切更优
- **倒排索引（Inverted Index）**：词 → 文档列表，从词直接定位文档，不用遍历全部（正排是文档→词）
- **稠密 vs 稀疏互补**：稠密（向量）懂语义（"不制冷"≈"制冷失效"）；稀疏（BM25）精确命中术语（"冒烟"出现即命中）
- **为什么先归一化再融合**：稠密得分 0~1、BM25 得分无上限，量纲不同不能直接加权 → 各自 min-max 到 0~1 再 0.5/0.5 加权合并取 top3
- **query 重写**：LLM 把口语/短 query 改写为规范表达，且 prompt 约束"不得添加原问题没有的意思"（防脑补）

### 5. Web 应用启动：router / CORS / uvicorn

- **include_router**：把按功能拆分的 `APIRouter` 子路由表粘到 `app` 主路由表（模块化，main 只拼装）
- **add_middleware(CORS)**：浏览器同源策略默认拦跨域请求，CORS 响应头 = 服务器开的"通行证"
- **uvicorn.run(app)**：FastAPI 是"应用"不是服务器；uvicorn 才是 ASGI 服务器（收 HTTP 请求 → 交 app 处理 → 返回响应）

### 6. FastAPI vs Spring Boot：两种组装哲学

- **Spring**：注解声明式。`@SpringBootApplication` = @Configuration + @EnableAutoConfiguration + @ComponentScan 合并；容器自动扫描注册 `@Service`/`@Controller` 等；`@Autowired` 自动注入
- **FastAPI**：命令式手动组装。lifespan 建池 → make_tools → make_agent → 登记进 `app.state`；controller 层从 `request.app.state` 取，service 层（tools）用闭包 `make_xxx(pool)` 注入
- **对应关系**：`app.state` ≈ Spring 的 IoC 容器（对象注册表）；闭包传参 ≈ `@Autowired`（注入动作）
- FastAPI 没有容器，所以"自动装配"是手动写的积木——但这反而让人更清楚依赖从哪来到哪去

---

## 九、思路与决策记录（协作过程复盘，2026-08-30 建立）

> 与前面的"技术复盘"（结果/知识点）互补：本部分记录**为什么这么做**——双方思路、分歧、修正、验证。
> 价值：vibe coding 时代代码生成廉价，真正稀缺的是思路与推理链；面试复盘能讲出"为什么这么设计"。
> 格式：每个决策点 = 场景 → 双方思路 → 分歧/讨论 → 结论+理由 → 验证结果。
> 待办：随项目推进持续追加；历史决策点据对话回忆补记，如有出入请校正。

### 决策点 9.1 Checkpointer 持久化改造（InMemorySaver → AsyncSqliteSaver）

- **场景**：服务重启后多轮对话记忆丢失，需要持久化 checkpointer。
- **用户思路**：先厘清 InMemorySaver 和 SqliteSaver"就差在存不存硬盘"；核心推理是 `with/async with` = "借了必还"，agent 只要运行就要连 db，所以 `with` 应包住 `yield`——yield 是 lifespan 里服务生命周期终点，不是进程关闭点。
- **我（AI）的思路/踩坑**：我教的 `sqlite:///` 前缀写法是**错的**——`from_conn_string` 原样把整串传给 `aiosqlite.connect`，带前缀就打不开文件（这个坑是我引入的）；`Path.as_posix()` 反斜杠→正斜杠避转义坑；BASE_DIR 层级 main.py 只需 `.parent.parent`，照抄 rag_simple 的 `.parent.parent.parent` 会多一层指到项目外。
- **结论**：`AsyncSqliteSaver.from_conn_string(DB_PATH.as_posix())`，`async with` 包住 make_agent 与 yield。
- **验证**：服务启动成功，同一 thread_id 跨轮记忆累积正常。
- **沉淀**：路径/前缀这类"环境耦合"问题，猜不如看源码；AI 给的写法也可能错，必须实测。

### 决策点 9.2 测试方法论与用例设计（TEST_NOTES v2）

- **场景**：跑完 t03 变体后，用户问"光做出能跑通的项目 demo 没有区分度，测试/归因对面试找实习有什么用"。
- **用户思路**：测试的价值 = 发现 agent 行为习惯 + 归因（模型行为 vs 系统问题），这是面试区分度所在；测试要多场景 + 相似用例（不能测一次就信）+ 人设。
- **分歧**：我提过"每个场景配一个人设默认表"的偷懒方案，用户反驳——**施压（C）和迷糊（B）测的是两个不同问题**（外在压力 vs 内在倾向），不能合并忽略。
- **修正**：正交维度（紧急度×信息完整度）× 人设（A配合/B迷糊/C施压/D乱入）× 有意义的子集组合，避免 6×3×4=72 全组合爆炸；高风险区倾斜（A4/A7 专验本次修复）；**≥3 次证据规则**（同一行为出现 3 次才判"习惯"）。
- **结论**：A组7（定级与兜底）+ B组3（多模态）+ C组3（可选）。
- **验证**：A4 命中 2.2.4 + 追问1轮兜底（修复生效）；A7 高紧急直接出单（修复生效）；A2 暴露低紧急无限追问（**新漏洞，未覆盖**）。

### 决策点 9.3 prompt 硬规则 + SOP 灵活细则分层

- **场景**：用户问"llm 是否追问这一点，到底放 prompt 还是 RAG"。
- **用户思路**：有些规则是底线不能违反，有些是业务细则可扩展，应分层。
- **我（AI）的思路**：底线（兜底出单、追问上限2轮、高紧急禁止追问、严禁编造）→ prompt 硬编码，模型不能违背；业务细则（每故障场景收集哪些字段、话术）→ 放 SOP 知识库，随业务扩展、RAG 检索注入。
- **结论**：prompt 扩到 7 条（含规则5/6/7）；SOP 补 2.2.4 制冷条目 + 关键词映射表。
- **验证**：A4/A7 通过；但 **A2 显示规则5在低紧急场景没守住**——分层方向正确，prompt 表述需覆盖所有紧急度。

### 决策点 9.5 测试复盘四问题 + prompt 补丁方法论的自我审视（2026-08-31）

- **场景**：A/B/C 组全部跑完后复盘，用户对四个遗留问题提出疑问：①Unknown vs None 的数据来源 ②A2 低紧急无限追问 ③A5 检索首条主题错配 ④A7 高紧急跳过检索。并抛出一个方法论问题："我们一直在给 prompt 打补丁，效果真的会越来越好吗，还是存在 prompt 太繁琐导致效果不佳的可能？"
- **用户思路/关键洞察**：
  - **SN 是天然唯一键（类似主键）**：既然工单里提取到 SN，就该能反查 order/model/batch/expire_date 四字段。当前 warranty_records 只有 (sn, expire_date)，缺另外三个 → 建**商品档案表** (sn PK, model, batch, order, expire) 支撑"知道 SN 就知道其他三个"。**关键前提：档案数据来源**（MES 种子数据 or 历史工单回填，需用户拍板）。
  - A2/A7/C2 → 补 prompt；A5 → 根因在 SOP 知识库（缺洗衣机类词），改知识库不改 prompt。
- **我（AI）的补充**：prompt 补丁真正的风险不是"繁琐/注意力稀释"，而是**规则冲突**（本轮已暴露两处：规则2检索 vs 规则6立即出单 → A7 跳过检索；规则4全出单 vs 规则5可追问 → A2 低紧急不兜底）。防膨胀机制 = **分层**（决策/底线进 prompt，业务知识进 SOP，判断标尺"违背是否出大事"）+ **测试驱动验证**（每补丁配验证用例，验证过才保留，稳定后可简化拆出）。
- **结论**：A2=规则5补"兜底适用所有紧急度"；A7=规则6改"高紧急禁止追问但仍需 retrieve 应急处置"；C2=query 重写 prompt 加"错别字疑似时保留原文不臆断改写"；A5=补 SOP 关键词映射表；SN 档案表待定（数据来源待选）。
- **验证**：待补丁 + 知识库改动后重测 A2/A7/C2/A5。
- **沉淀**：给 prompt 打补丁前先问两个问题——这条是决策还是知识？和已有规则冲突吗？分层能压住"越打越烂"。

### 决策点 9.4 OCR 失效根因定位（PaddlePaddle 3.3 oneDNN PIR bug）

- **场景**：B 组多模态测试全失败，图片/视频的 OCR 文本没进对话。
- **归因过程（"往下钻"的范例）**：
  - 表面归因（**错误**）：测试图太假 / controller 拼接问题
  - 深入：Read 图片 Unsupported Image → 用 Python cv2 + PaddleOCR 独立跑诊断 → 抓到真实异常 `NotImplementedError: ConvertPirAttribute2RuntimeAttribute`
  - 根因：PaddlePaddle 3.3.x 的 PIR 指令转换 + oneDNN 加速不兼容（Paddle#77340），CPU 推理必崩；PaddleOCR 的 `except` 兜底返回空文本，导致"看起来只是读不到字"而掩盖真异常
  - 环境变量 `FLAGS_use_mkldnn=0` **无效**（PaddleX 用内部 run_mode 控制），官方解法 `PaddleOCR(enable_mkldnn=False)`
- **结论**：ocr_utils.py 加 `enable_mkldnn=False`；另发现 PaddleOCR3.7 返回格式从 `[[bbox,(text,conf)]]` 变为 dict(OCRResult)，`_ocr_image/_ocr_video` 解析同步改为读 `rec_texts/rec_scores`。
- **验证**：B1/B3 通过——电源适配器铭牌文字成功提取进对话，agent 能识别并利用图片内容、识别模态不匹配。
- **沉淀**：测试失败要追到最底层异常，别停在现象层归因；库的兜底逻辑（except 返回空）会吞掉真异常，诊断时要绕过它。

### 决策点 9.6 数据库改造：商品档案表 + save_ticket 反查补全（2026-09-01）

- **场景**：9.5 定了"SN 档案表"方向，本次从底层往上落地：warranty_records → product_records 商品档案表，支撑"知道 SN 反查 model/batch/order/expire"。
- **用户思路**：
  - 改造顺序从底层往上：先改表 → 再改查询函数 → 再改 tool，不依赖上层的不先动
  - warranty_records 直接改造为 product_records（sn_code 主键 + expire_date/model_number/batch_code/order_id）
  - save_ticket 签名大幅简化：删掉 order_id/model_number/batch_code 参数，只收 sn_code，由 generate_extracted_data 从档案表反查补全 extracted_data
  - 决策：SN 查不到 = 有误，直接丢弃（sn_code 字段置 None，不保留客户提供的值）
- **我（AI）的补充**：
  - 边界 bug：generate_extracted_data 查不到时 row 为 None，`row[0]` 会崩 → 必须兜底
  - "返回 None vs 返回全 None dict"：extracted_data 是 insert_ticket 的契约（要调 `.get()`），必须永远是 dict，字段值允许 None；且 `dict.get(key, default)` 的默认值只在 key 不存在时生效，key 存在值为 None 时返回 None——所以整个 extracted_data 不能是 None，否则 insert_ticket 崩
  - 兜底只放 generate_extracted_data 一处，save_ticket / insert_ticket 零改动
  - 测试方法：临时脚本直接调函数（不启动服务），自己 `aiomysql.create_pool` 建池（lifespan 耦合太多不能直接调）、`asyncio.run` + async 主函数、用完 `pool.close()` + `wait_closed()`
- **结论**：generate_extracted_data 查不到 → 返回四字段全 None dict；select_warranty 保持只返回 expire_date（专供 check_warranty 判断质保）
- **验证**：三个 case 测试通过——存在的 SN→真实值（MW-2020/202011-B/ORD20201002）、不存在的 SN→全 None、None→全 None。`generate_extracted_data` 崩点消除。
- **沉淀**：
  - **接口契约**：返回类型稳定（永远是 dict），缺失用字段值 None 表达，比"有时 dict 有时 None"让调用方零判断
  - **dict.get(key, default) 陷阱**：default 只在 key 不存在时生效，值为 None 时不生效
  - **closed 是属性（bool）、close 才是方法**：`pool.closed()` → `'bool' object is not callable`
  - **测试小功能** = 直接调函数列"输入→期望输出"表，不启动服务；await 只能在 async 函数里；连接池要手动 close（否则事件循环关闭后 GC 清理报 RuntimeError）

### 决策点 9.7 prompt/SOP 补丁落地（A2/A7/C2/A5，2026-09-01）

- **场景**：9.5 定案的四个补丁正式实施。
- **改动明细**：
  - **A2**（agent.py 规则5）：补"兜底规则适用于所有紧急度——低紧急度（缺件、咨询、操作疑问）同样不许无限追问或拒绝出单"
  - **A7**（agent.py 规则6）：补"禁止追问，但必须先调用 RAG 检索应急处置 SOP，再生成高紧急工单并升级至总经理路由，不得跳过检索直接出单"——解决规则2（技术问题必须检索）与规则6（高紧急立即出单）的冲突
  - **C2**（rag_simple.py query 重写 prompt）：加"疑似错别字或同音字（如'制令'疑似'制冷'）时保留原文，不臆测改写，交由检索环节处理"
  - **A5**（sop_document.txt）：新增 2.2.5 洗衣机脱水/甩干异常、异响场景（关键词/话术/前置排障/路由），关键词映射表补一行
- **结论**：改完必须重建 RAG 索引（删 `data/sop_db/` 后重启）。原因：`Chroma.from_documents` 对已存在 collection 是**追加**而非重建，不删会残留旧 chunk 并重复入库。
- **验证**：待重测 A2/A7/C2/A5。

---

## 当前进度与下一步（截至 2026-09-01）

- ✅ 数据库改造完成：product_records 表 + save_ticket 反查补全 + generate_extracted_data 兜底 + 三 case 验证通过
- ✅ prompt 补丁（A2/A7/C2）+ SOP 补洗衣机关键词（A5）已落地，重测待进行

### 决策点 9.8 运行速度分段测量与优化（2026-09-06）

- **场景**：RAG 第一阶段完成后，需要定位服务启动和完整出单链路的真实耗时，并形成可复跑、可写入简历的量化结果。
- **用户思路**：性能优化是在功能不退化的前提下减少不必要的时间与 API 成本；query 重写是项目亮点，不能因为现有测试 query 较清晰就直接删除；OCR 内部不继续深挖，并应在服务启动时预热，避免把初始化延迟转移给第一个图片用户。
- **测量结果**：数据库出单仅约 3ms，并非瓶颈；启动主要耗在重复向量化和 OCR 初始化；完整请求主要耗在远程 LLM，原链路每次包含 Agent LLM×3 和 query 重写×1。
- **结论**：Chroma 改为首次构建、后续加载；OCR 保持启动预热并复用实例；互不依赖的普通工具同批并发；`save_ticket` 作为独立终止节点，成功后本地补最终 `AIMessage` 并进入 END，省去一次重复 LLM；query 重写升级为 BM25 置信度门控的自适应策略，明确 query 走快速路径，低置信 query 才调用 LLM。
- **验证**：保留 OCR 预热后，服务启动两次样本中位数 8.78s→6.78s（-22.7%）；完整出单链路中位数 8.58s→4.35s（-49.3%）；总 token 中位数 7316→4140（-43.4%）；RAG Recall@1=92.31%、Recall@3=100%、MRR=96.15%。
- **沉淀**：先按阶段计时再优化，避免把网络波动或数据库误判为瓶颈；技术亮点不等于每次请求都无条件执行，基于置信度的路由更能体现成本、效果和延迟之间的工程权衡。

### 决策点 9.9 无线连接 SOP 内容充实示范（2026-09-11）

- **范围**：用户授权先以 `data/sop/scenarios/2.4.2_无线连接失败.md` 做单篇示范。保留原有元数据，补充 WiFi / 蓝牙分支、影响范围、已尝试操作、结果确认、停止条件和交接摘要。
- **素材来源**：[LogiFlow 故障排查](https://github.com/NifraWahaj/logiflow-support-agent/blob/main/backend/knowledge_base/troubleshooting.md)及[库存同步说明](https://github.com/NifraWahaj/logiflow-support-agent/blob/main/backend/knowledge_base/inventory_sync.md)。本次仅借鉴“按现象分支、逐步排除、明确升级条件和交接信息”的组织方式；无线场景内容为本项目改编，不是厂商认证维修指引，未搬用该软件的业务阈值或规则。
- **边界**：不再泛化要求所有设备使用 2.4GHz；频段、按键、配对方式依型号说明确认。安全 SOP 与全局追问 / 归档 / 定级规则优先；不重复用户已经失败的操作。
- **验证状态**：本次仅修改文档并检查差异格式，未重建持久化 Chroma，未运行在线 Agent 或 RAG 效果评测，不宣称效果提升。SOP 源文件变更不会自动更新已有向量库，正式测试前需在停止服务后重建索引再启动。单文档整块检索下篇幅增加也可能影响排序与上下文开销，需后续实测。
- **后续人工验收输入**：蓝牙搜不到（不应建议 WiFi 频段）；仅本设备 WiFi 失败且重启无效（不应重复重启）；同一网络其他设备也失败（不直接断言设备硬件损坏）；缺型号（不编造按键 / 频段）；联网失败同时冒烟（切换安全 SOP，不继续配网）。以上为待测检查点，非通过结果。

### 决策点 9.10 SOP 优化目标以赛事要求为准（2026-09-11）

- 用户明确指定根目录《赛事要求.docx》为项目需求依据，要求牢记 SOP 的两个目标：帮助 LLM 给用户实质性的初步处置；帮助 LLM 依据客诉事实评估问题类别、业务影响、紧急度并支持工单生成。
- 本次已读取赛事文档正文。赛事明确要求按客观事实而非情绪定级：常规缺件/操作失误→低/一线；核心部件损坏/疑似批次缺陷→中/经理；人身财产安全/群体性风险→高/总经理看板。经过提取和初判的客诉统一出单归档，不能把自服务解决理解成免建单。
- SOP 内容优化围绕“适用与排除条件、初步处置及禁忌、业务评估的事实依据、工单所需信息”展开；检索命中不是事实确认，不照抄默认标签。具体字段枚举与运行代码核对后再修改。
- 赛事 JSON 为示例，不能据此无条件采用具体型号、工单号、30 分钟回访承诺；质保结论须来自核验。现有无线示范只补强了处置，业务评估依据尚待按上述目标完善。本次只记录方向，不扩写其他 SOP。

### 决策点 9.11 全量 SOP 内容重构（2026-09-11）

- **目标**：依据《赛事要求.docx》重构 `data/sop/scenarios` 的 18 个场景。每篇同时支持两项核心任务：给客户安全、可执行的初步处置；给 Agent 基于客观事实的 `issue_category / business_impact / urgency_level / routing_decision` 判断依据。
- **业务边界**：普通个人设备无法使用不等于 `Production_Stop`；保修状态不决定严重度；单人情绪或曝光意向不自动高紧急；确认群体事件可以高紧急，但只有安全事实才能填写 `Safety_Hazard`。检索命中只是候选知识，不能把元数据默认值直接当成已确认事实。排障恢复也必须统一出单归档。
- **内容变化**：18 篇均新增“业务评估与工单”，并修正过度确定的维修结论、重复试机、无型号依据的固定操作和未经核实的服务承诺。漏电场景默认分类由不相符的 `Hardware_Thermal_Runaway` 调整为当前枚举中更接近的 `Damaged_Part`；保修咨询和单人曝光的默认路由改为低紧急一线处理，底层故障仍可按事实升级。
- **事实来源与适用边界**：电器火灾处置参考[国家消防救援局科普](https://www.119.gov.cn/site1/kp/zjts/hz/2022/1064.shtml)；洗衣机不平衡处理参考[LG 中国 UE 指南](https://www.lg.com/cn/support/product-help/CT20108042-20154453958118)；蓝牙排查参考[Apple 中国支持](https://support.apple.com/zh-cn/111804)。这些资料只支撑对应的通用安全或排查原则，项目 SOP 未声称覆盖所有厂商型号；型号特定按键、频段和维修结论仍须查对应说明书。
- **验收材料**：新增 `data/sop/sop_business_eval_cases.json`，以 12 个对照案例固定处置要求和工单字段；`status=spec_only` 表示现有脚本尚未自动执行这些生成结果断言。原检索集的来源路径已改为实际使用的 `data/sop/scenarios/*.md`。
- **验证结果**：当前解析器成功加载 18 篇，`section_id` 18 个且唯一，18 篇均含业务评估章节。纯本地 BM25 对原 26 条召回集得到 Recall@1=96.15%、Recall@3=100%；该结果只证明本地稀疏召回，不代表混合检索或 Agent 端到端效果。外部 Embedding/LLM 评测因未获数据外发批准而未运行。
- **独立发现**：现有 `backend.test.test_rag_ranking` 4 项中 3 项通过；“重排响应为 JSON 数组时应回退”用例触发 `AttributeError: 'list' object has no attribute 'get'`。这是既有 RAG 防御性解析问题，与本轮 SOP 文档修改无关，本轮未越界修改代码。
- **索引状态**：未删除或重建 `data/sop_db`。运行服务仍可能使用旧 Chroma 内容而 BM25 读取新文档；正式端到端复测前必须停服务并重建持久化索引，旧的 Dense/BM25 阈值也需要重新观察后再决定是否保留。
