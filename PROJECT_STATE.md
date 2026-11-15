# Project State — 工单认领功能开发交接

## 交接登记

- 交接编号：`HO-20260922-TICKET-CLAIM-01`
- 源任务编号：`01a0b855-d9b2-7f51-b19f-35cec13903be`
- 接手任务编号：`01a0c7e7-ee7c-7603-abee-8545d1fdd031`
- 工作目录：`E:\Desktop\study\实训项目-111`
- Git 分支：`clean`
- 当前提交：`07fad81ee237cbf41ea7783628008638159af753`
- 更新时间：`2026-09-22 Asia/Hong_Kong`
- 用户已确认范围：保存交接材料，在同一项目原目录新建并打开任务，核对后继续开发
- 交接状态：已接手

## 目标与范围

为现有客诉工单增加两个后端能力，并通过逐项实现学习数据库、事务、锁、联合索引和 Redis Cache-Aside：

1. 员工只查询与自身角色对应的待认领工单。
2. 员工认领同等级工单；并发认领时只能一人成功。

暂不实现前端、完成工单、释放、转派和完整员工登录系统。Router 通过已验证 JWT 获得 `employee_id` 与 `role`；当前测试负责签发 token，真实登录签发流程仍后置。

## 用户已确认的设计

### 权限与状态

- 一线、经理、总经理只能看到并认领与自己等级对应的工单。
- 路由值沿用：`frontline_worker`、`manager_dashboard`、`general_manager_dashboard`。
- 当前 JWT 角色值与工单路由值相同；Router 使用 `ALLOWED_ROLES` 集合校验后直接令 `routing_decision = employee.role`，不保留同名到同名的映射字典。
- 新工单：`status='pending'`、`assigned_to=NULL`。
- 认领成功：`status='processing'`、`assigned_to=当前员工ID`。

### 数据库结构

`tickets` 增加：

- `status VARCHAR(20) NOT NULL DEFAULT 'pending'`
- `assigned_to VARCHAR(50) NULL`
- 联合索引顺序确定为 `(status, routing_decision)`，理由是还需要支持查询所有待认领工单；后续用 `EXPLAIN` 验证实际执行计划。

新增 `ticket_operation_logs`，最小字段：

- `id`：自增主键
- `ticket_id`
- `operator_id`
- `operator_role`
- `action`
- `old_status`
- `new_status`
- `created_at`

业务日志只记录成功的状态变化，不保存原始 SQL；失败请求进入普通应用日志。

### 认领事务

同一数据库连接、同一事务中：

1. 条件 `UPDATE tickets`：要求工单为 `pending`、`assigned_to IS NULL`、路由匹配；同时写入 `processing` 和员工ID。
2. 受影响行数为 1 才插入 `ticket_operation_logs`。
3. 日志插入失败则回滚工单更新；两者都成功才 `commit`。
4. `commit` 后删除对应角色的 Redis 待认领缓存；Redis 删除失败不回滚已提交数据库事务。

### Redis

- 使用 Redis String 保存完整 JSON 数组，不使用 Redis List。
- 每个路由一个 Key：
  - `tickets:claimable:frontline_worker:v1`
  - `tickets:claimable:manager_dashboard:v1`
  - `tickets:claimable:general_manager_dashboard:v1`
- Value 中每项暂存 `ticket_id` 与 `issue_category`；`status` 已确认删除，路由由 Key 表达。
- TTL 暂定 30 秒。
- 查询采用 Cache-Aside：命中返回；未命中查 MariaDB 后 `SETEX`。
- Redis 查询失败时降级查数据库。
- 接受短暂旧列表；数据库条件更新负责阻止重复认领。
- 已否决单独的缓存 Key 拼接函数：一行字符串拼接直接放在业务函数中，避免过度封装。

## 已确定的函数清单

数据库访问：

- `select_claimable_tickets(pool, routing_decision) -> list[dict]`
- `claim_ticket_in_database(pool, ticket_id, routing_decision, operator_id, operator_role) -> bool`：同一事务内完成条件更新与成功日志；冲突返回 `False`，异常回滚。

业务函数：

- `get_claimable_tickets(pool, redis_client, routing_decision) -> list[dict]`
- `claim_ticket(pool, redis_client, ticket_id, operator_id, operator_role, routing_decision) -> 业务结果`

Router：

- `GET /tickets/claimable`
- `POST /tickets/{ticket_id}/claim`

Router 类似 Java Controller，只处理 HTTP 输入输出和调用业务函数；不直接拼 SQL 或组织事务。

## 当前进展与验证状态

- 需求、数据流、数据结构、事务边界、缓存策略和函数清单：已由用户确认。
- 已完成：查询待认领工单与员工认领工单两条后端代码链，包括数据库、Cache-Aside、JWT 身份验证和对应 GET/POST Router。
- 已验证：数据库读取 4 项、Cache-Aside 查询 4 项、认领事务 3 项、认领业务层 3 项、JWT Router 8 项本地测试通过。
- 认领写路径已完成数据库事务单元 `claim_ticket_in_database()`，其成功提交、认领冲突、日志失败回滚共 3 项本地测试通过；尚未连接真实 MariaDB 做并发验证。
- 认领业务函数 `claim_ticket()` 已完成：数据库拒绝时返回 `False` 且不删缓存；数据库成功后删除对应路由缓存；Redis 删除失败仍返回 `True`。3 项本地测试通过。
- `POST /tickets/{ticket_id}/claim` 已完成：JWT 身份传入业务层，成功返回 `processing`，认领失败统一返回 409，未知角色返回 403。3 项新增 Router 测试通过。
- 真实集成验证：MariaDB 三种路由分别返回 2、26、8 条，与数据库统计一致；Redis 回填三个 Key、TTL=30，断开数据库依赖后缓存命中仍返回一致结果；无效 JWT 返回 401。
- 曾新增纯函数 `make_claimable_tickets_cache_key()`，用户认为没有必要；文件已删除，无遗留实现。
- 现有 MariaDB 已执行 `backend/migrations/001_ticket_claim.sql`：`status` 已调整为 `VARCHAR(20)`，新增 `assigned_to`、联合索引和 `ticket_operation_logs`；原有 36 行数据全部保留。
- 当前工作区原本就有多项与本功能无关的已修改、已暂存删除和未跟踪文件；必须保留，禁止清理、重置或混入本功能改动。接手时先运行 `git status --short` 核对。
- `TECH_NOTES.md` 当前已有其他未提交修改，因此本次交接不写入它。

## 接续方式与下一步

用户要求：由 Agent 按依赖顺序一次实现一个函数或一个最小基础单元，完成最小验证后讲解，停下来等待用户检阅；不要一次生成整套代码。

接手任务先只读核对本文件、`AGENTS.md`、`backend/database.py`、`backend/main.py` 和 `git status --short`，不得在核验轮修改业务文件。

查询与认领代码链均已完成本地测试。下一步在用户 Review 后，使用专门测试工单进行真实 MariaDB 并发认领、日志原子性和 Redis 缓存失效验证；不得直接拿现有业务工单做破坏性测试。

## 未决项

- JWT 验证已接入 Router，测试代码负责签发预生成测试 token；真实 `/login` 和员工账号密码验证仍未实现，实际运行前需在本机 `.env` 配置至少 32 字节的 `JWT_SECRET_KEY`。
- `claim_ticket()` 已采用最小 `bool` 结果：不存在、无权和已认领统一为 `False`；若要在 HTTP 层精细区分，后续需要额外查询。
