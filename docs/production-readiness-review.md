# DeepSearch Agents 上线前技术审计

> 审计对象：`D:/deepsearch-agents`（本地工作区，git 工作树干净）
> 审计方式：通读 app/ 全量源码、提示词配置、Dockerfile / compose / CI、前端调用链；实测 SQL 护栏行为；执行现有测试套件（54 passed / 34s）。
> 结论口径：以「能对外提供稳定服务」为标准，不以「Demo 能跑通」为标准。

---

## 0. 一句话结论

主链路（DeepAgents 调度 → 三类工具 → 文件交付 → WS 推送）工程完成度高于同类应届项目，**但当前形态是一个"单进程 + 无鉴权 + 状态全在内存"的演示服务**。上线前必须先解决 **8 个 P0**，其中 3 个是安全漏洞（可写任意目录、SQL 表名注入、无鉴权全开放），2 个是可用性硬伤（任务无终态事件、外部调用无超时治理），2 个是部署硬伤（状态不可持久化、配置缺失即启动失败），1 个是安装即坏（依赖清单漂移）。

| 分级 | 数量 | 含义 |
| --- | --- | --- |
| 必须修改（P0） | 8 | 不修就不能对外，或修完才能谈"正式" |
| 建议优化（P1） | 14 | 不修能跑，但会在真实流量/真实数据下暴露 |
| 可后续处理（P2） | 7 | 规模化、治理类，主链路验证后再做 |

---

## 1. 分级总览

| # | 问题 | 维度 | 位置 | 影响 | 量级 |
| --- | --- | --- | --- | --- | --- |
| P0-1 | `thread_id` 未校验即拼目录 → 目录穿越 | 权限与安全 | `app/api/server.py:170,178`；`app/agent/main_agent.py:61-62` | 任意目录创建/写文件 | 0.5d |
| P0-2 | `get_table_data` 表名裸拼 + DB 用 root | 权限与安全 | `app/tools/db_tools.py:132`；`sql_guard.py:80`（有护栏但未接入） | 任意表读取/注入 | 0.5d |
| P0-3 | 无鉴权 + CORS `*` + 无并发/配额 | 权限与安全 | `server.py:72-78,162-182` | 开放即被刷，LLM 账单失控 | 1d |
| P0-4 | 任务无终态事件、`task_result` 可能提前 | 状态管理 | `app/agent/main_agent.py:125-144`；`useDeepAgentSession.ts:125` | 前端永久转圈或误判完成 | 1d |
| P0-5 | 外部调用无超时/重试治理 | 异常处理 | `llm.py:17`；`db_tools.py:80,129,204`；`tavily_tool.py:57` | 单次任务可阻塞 10~30 分钟，cancel 无效 | 1d |
| P0-6 | 全部状态在进程内存 | 部署 | `main_agent.py:41`；`server.py:61`；`monitor.py:150` | 重启丢任务，不能多副本 | 1.5d |
| P0-7 | 导入期创建客户端 → 缺配置即启动崩溃；readiness 查错变量 | 部署/可维护 | `llm.py:17`、`tavily_tool.py:21`、`server.py:145` | 部署期黑盒 CrashLoop | 0.5d |
| P0-8 | 双依赖清单漂移，requirements.txt 缺 numpy/loguru | 可维护 | `requirements.txt` vs `pyproject.toml` | 按 requirements 安装后 `ImportError` 起不来 | 0.5d |
| P1-1 | SQL 护栏注释可绕过（LIMIT 绕过已实测） | 安全 | `sql_guard.py:136-146` | 全表拉取 / 慢查询拖死 | 0.5d |
| P1-2 | 工具返回无长度截断、无结构化错误 | 工具调用 | `upload_file_read_tool.py:76-119`；三个 db 工具 | 上下文爆炸、模型误重试 | 1d |
| P1-3 | 子智能体无相似度阈值，KB 直接返 top_k | 提示词/工具 | `local_kb.py:422-449` | 无关证据进入回答 | 0.5d |
| P1-4 | 提示词自相矛盾 + 硬性字数指标 | 提示词 | `app/prompt/prompts.yml:31,34,36,44` | 模型行为摇摆、答非所问式注水 | 0.5d |
| P1-5 | 提示词无间接注入声明 | 提示词/安全 | `prompts.yml` 全文 | 网页/文档内容可劫持任务 | 0.5d |
| P1-6 | KB 索引无锁、INDEX_DIR 与 KB_ROOT 解耦 | 并发/配置 | `local_kb.py:54`；`local_kb_tools.py:24-41` | 并发首次请求写坏索引 | 0.5d |
| P1-7 | 日志半迁移：37 处 print 残留，无访问日志/请求 ID/成本指标 | 日志监控 | `main_agent.py:58,141`；`monitor.py:67,77`；`server.py` 多处 | 线上无法排障 | 1d |
| P1-8 | monitor 上报完整文档正文与工具入参 | 安全/日志 | `markdown_tools.py:35` | 敏感内容进事件流/日志 | 0.2d |
| P1-9 | 上传无类型白名单/配额/生命周期清理 | 安全/运维 | `server.py:241-277`；全局无 TTL | 磁盘无限增长、超大 xlsx 打爆内存 | 1d |
| P1-10 | 取消不等待即启新任务，同会话目录竞争 | 状态管理 | `server.py:173-179` | 新旧任务交错写文件 | 0.5d |
| P1-11 | 前端重连固定 2s、无事件回放 | 状态管理 | `useDeepAgentSession.ts:164` | 刷新即丢进度，无法恢复 | 1d |
| P1-12 | 镜像不含知识库文档；compose 无 backend；无 volume | 部署 | `Dockerfile:55-56`；`.dockerignore:34`；`docker/docker-compose.yaml` | 容器内 KB 恒为空；重启丢产物 | 1d |
| P1-13 | 测试只覆盖纯函数，0 覆盖 API 生命周期/工具/Agent | 测试 | `tests/` 3 个文件；`eval/run_eval.py` | 回归靠人工 | 3d |
| P1-14 | 无 `recursion_limit`，默认 25 步 | 流程 | `main_agent.py:96` | 复杂任务中途 `GraphRecursionError` | 0.2d |
| P2-1 | 任务队列与多副本 | 部署 | — | — | 5d+ |
| P2-2 | checkpointer/事件外部化与审计回放 | 状态管理 | `main_agent.py:41` | — | 3d |
| P2-3 | 可观测性栈（OTel/Prometheus/告警） | 日志监控 | — | — | 3d |
| P2-4 | Agent 质量评测集（端到端 golden Q&A） | 测试 | `eval/` | — | 5d |
| P2-5 | 多租户隔离（目录配额、下载鉴权） | 权限 | `server.py:283-366` | — | 3d |
| P2-6 | 内容安全（上传扫描、输出审核） | 权限 | — | — | 3d |
| P2-7 | 前端工程化（测试、ErrorBoundary） | 可维护 | `frontend/src` | — | 2d |

---

## 2. 必须修改（P0）

### P0-1 `thread_id` 直接拼目录，可穿越出 output

**证据**
- `app/api/server.py:170` 直接取客户端传入值：`thread_id = request.thread_id or str(uuid.uuid4())`，`:178` 传给后台任务，全程无校验。
- `app/agent/main_agent.py:61-62`：`session_dir = project_root_path / "output" / f"session_{session_id}"` 后 `mkdir(parents=True)`。
- 对照：`/api/upload` 在 `server.py:231-234` 做了 `..`/分隔符校验——**同一条攻击面，两个接口一个防一个不防**。

**影响**
`thread_id = "x/../../.."` 时 `f"session_{id}"` 被拆成多段路径，`mkdir(parents=True)` 会一路建到 `app/` 甚至项目外；随后 `shutil.copy2` 把上传文件复制进去，Agent 也会在该目录写文件。等于把"写文件到任意目录"暴露给未鉴权接口。

**修改方向**
1. 抽一个 `validate_thread_id()`（正则 `^[A-Za-z0-9_-]{1,64}$`），在 `/api/task`、`/api/upload`、`/ws/{thread_id}` 三处统一调用。
2. `run_deep_agent` 内再做一次兜底：`session_dir.resolve().is_relative_to(output_root.resolve())`，不满足直接抛。
3. 建议 thread_id 服务端生成、客户端只持有——前端已有 `createThreadId()`，改成接受服务端返回值即可。

---

### P0-2 `get_table_data` 表名裸拼；数据库用 root 账号

**证据**
- `app/tools/db_tools.py:132`：`sql = f"SELECT * FROM {table_name} LIMIT 100"`，注释写着"生产环境应改为白名单校验"。
- `app/infra/sql_guard.py:80` 已经写好了 `guard_identifier()`，但 `grep` 全仓确认：**只有 eval 和 test 调用它，业务代码零引用**。
- `docker/docker-compose.yaml:15-16`：`MYSQL_ROOT_PASSWORD` + `MYSQL_ROOT_HOST: "%"`；`.env.example:18-19` 应用侧同样用 `root/root`。

**影响**
模型（或被间接注入的模型）传 `table_name = "drugs WHERE 1=1 UNION SELECT user,authentication_string FROM mysql.user"` 即可绕过 `execute_sql_query` 的全部护栏——因为 `get_table_data` 根本不经过 `guard_sql`。root 账号意味着一旦注入成功，可读全库、可写。

**修改方向**
1. `get_table_data` 第一行 `table_name = guard_identifier(table_name, kind="表名")`，失败返回可读拒绝文案。
2. 建专用只读账号，compose 初始化脚本里加：
   ```sql
   CREATE USER 'agent_ro'@'%' IDENTIFIED BY '<pwd>';
   GRANT SELECT ON deepsearch_db.* TO 'agent_ro'@'%';
   ```
   `.env` 的 `MYSQL_USER` 改为 `agent_ro`；root 只保留给运维。
3. `execute_sql_query` 额外 `SET SESSION MAX_EXECUTION_TIME=10000`（见 P0-5）。

---

### P0-3 无鉴权 + CORS 全开 + 无并发/配额

**证据**
- 全仓 `grep Depends|Authorization` 无业务命中，`/api/task`、`/api/upload`、`/api/download`、`/ws/*` 全部匿名可访问。
- `server.py:72-78`：`allow_origins=["*"]` + `allow_credentials=True`。
- `server.py:162-182`：无 query 长度上限、无单用户并发上限、无速率限制；`active_tasks` 只按 thread_id 去重，**不同 thread_id 可无限并发**，每个都打 LLM。

**影响**
服务一旦暴露公网，任何扫描器都能提交任务消耗模型配额；单机跑 20 个并发任务即打满事件循环与内存。这是"投入正式使用"第一条要过的线。

**修改方向**（按部署形态二选一，不要都做）
- **对内/单用户**：`--host 127.0.0.1` + Nginx Basic Auth 或固定 Bearer Token 中间件（20 行），CORS 收敛到实际前端域名。
- **对外/多用户**：接 OIDC/JWT（`fastapi` + `python-jose`），把 `thread_id` 与 `user_id` 绑定，`/api/files`、`/api/download` 校验归属。
- 通用：`asyncio.Semaphore` 限制全局并发（建议 2~4），超额返回 429；`query` 长度 ≤ 4000；`/api/task` 加 `slowapi` 或自写令牌桶。

---

### P0-4 任务终态事件缺失，`task_result` 可能提前触发

**证据**（`app/agent/main_agent.py:125-144`）
```python
if node_name == "model":
    if last_msg.tool_calls:
        ...  # 只上报 assistant_call
    elif last_msg.content:
        monitor.report_task_result(last_msg.content)
```
- 只有"model 节点 + 无 tool_calls + 有 content"才发 `task_result`。若模型最后一步是"带 tool_calls 的收尾文本"，或最终 content 为空，**永远不发终态事件**。
- 反之，模型在中途输出一段无工具调用的思考文本，**会被当成最终结果**推给前端。

**影响**
前端 `useDeepAgentSession.ts:125-130` 收到 `task_result` 就 `setIsRunning(false)`；收不到就一直转圈。用户看到的现象是"任务卡死"或"答到一半就没下文"。这是上线后被投诉最多的一类问题。

**修改方向**
1. 在 `run_deep_agent` 的 `finally`/正常返回后显式发终态：`task_finished`（带 `status: success|failed|cancelled`、耗时、产物列表）。
2. `task_result` 改为只从**最终 state** 取：`async for` 结束后读 `main_agent.aget_state(config)` 的最后一条 AIMessage，而不是逐 chunk 猜。
3. 前端补一个兜底：`isRunning` 超过 N 分钟（或 WS 心跳丢失）自动标记"可能已中断，可查文件"。
4. 事件补 `task_started`，形成 started →（progress）→ finished 的完整状态机。

---

### P0-5 外部调用缺少超时与重试治理

**证据**
- `app/agent/llm.py:17-20`：`init_chat_model(...)` 未设 `timeout` / `max_retries`，落到 openai SDK 默认（超时 600s、重试 2 次）——单次失败最坏阻塞约 30 分钟。
- `app/tools/db_tools.py:80,129,204`：每次调用 `connect(**config)` 新建连接，未设 `connection_timeout` / `read_timeout`，无连接池、无重试。
- `app/tools/tavily_tool.py:57`：`tavily_client.search(...)` 有 HTTP 层 60s 默认超时，但无重试、无异常分类；401/429/超时会以原始异常抛回图节点，是否被 `ToolNode.handle_tool_errors` 兜住取决于框架默认，**项目未显式声明**，属未定义行为。
- `app/api/server.py:199-206`：`cancel` 只能对 `asyncio.Task` 注入 `CancelledError`，无法中断线程池里的同步阻塞调用，所以只能返回 `cancelling` 后不管。

**影响**
LLM 供应商抖动 / Tavily 429 / MySQL 慢查询任一发生，任务都会长时间悬挂；用户点"取消"也没用。这是 agent 类服务最常见的线上事故形态。

**修改方向**
```python
# llm.py —— 显式约束，别依赖 SDK 默认
model = init_chat_model(
    model=os.getenv("LLM_QWEN_MAX"),
    model_provider="openai",
    timeout=120,
    max_retries=2,
)
```
- `db_tools`：`connect(..., connection_timeout=5, read_timeout=30)`，加 `mysql.connector.pooling.MySQLConnectionPool(pool_size=5)`；`execute` 前 `SET SESSION MAX_EXECUTION_TIME=10000`。
- `tavily_tool`：包一层 `for attempt in range(3)`，只对 `TimeoutError / 5xx / 429` 重试，指数退避 0.5/1/2s；`requests.HTTPError` 转成中文可读错误返回（让模型知道"配额用尽，不要重试"）。
- 统一超时预算：整任务 wall-clock 上限（如 10 分钟），超时后 `task.cancel()` 并落 `task_finished(status=timeout)`。
- 若需真正可取消，把同步工具改成 `async` + `httpx`/`aiomysql`，或至少 `await asyncio.wait_for(asyncio.to_thread(...), timeout)`。

---

### P0-6 全部运行时状态在进程内存

**证据**
- `app/agent/main_agent.py:41`：`checkpointer=InMemorySaver()`。
- `app/api/server.py:61`：`active_tasks: dict[str, asyncio.Task]`。
- `app/api/monitor.py:150`：`active_connections: dict[str, WebSocket]`。

**影响**
1. 进程重启（发版、OOM、`docker restart`）= 所有进行中任务蒸发，用户侧无感知地永久转圈。
2. 无法 `--workers 2`、无法多副本：WS 连接在 A 进程，任务在 B 进程，事件永远推不到。
3. 会话记忆随进程消失，`thread_id` 复用时上下文断裂。

**修改方向**（按投入递增，三步走）
- **短期（半天）**：文档 + 启动参数双重锁死单进程：`uvicorn ... --workers 1`，README 写入"禁止扩容"；`lifespan` 里加 `shutdown` 钩子，对所有 `active_tasks` 发 cancel 并等待，避免半写文件。
- **中期（1~2 天）**：`InMemorySaver` → `langgraph.checkpoint.sqlite.SqliteSaver`（单机够用，重启可恢复会话）。
- **长期（P2）**：任务表落 DB（thread_id/status/owner/created_at）+ 事件表，配 `GET /api/task/{id}` 查询接口，前端刷新可恢复。

---

### P0-7 导入期创建客户端，缺配置即启动崩溃；readiness 查错了变量

**证据**
- `app/agent/llm.py:17`：模块导入即 `init_chat_model(model=os.getenv("LLM_QWEN_MAX"))`，变量为空直接抛。
- `app/tools/tavily_tool.py:21`：`TavilyClient(api_key=os.getenv("TAVILY_API_KEY"))`。已核对已安装的 `tavily-python 0.7.24` 源码：`if not api_key and session is None: raise MissingAPIKeyError()`——**在 import 期就抛**，链路是 `tavily_tool → network_search_agent → main_agent → server`，直接表现为进程起不来。
- 而 `server.py:145` 的 readiness 只检查 `OPENAI_API_KEY / OPENAI_BASE_URL / LLM_QWEN_MAX`——这三个缺了进程根本起不来，探针永远没机会执行；真正会导致"起来但功能残缺"的 `TAVILY_API_KEY / EMBEDDING_* / MYSQL_*` 反而没查。

**影响**
部署期典型症状：容器 CrashLoop，日志里只有 `MissingAPIKeyError`，不知道缺哪个变量；或者反过来 readiness 显示 ready，实际知识库和数据库全挂。

**修改方向**
1. 新增 `app/infra/settings.py`，用 `pydantic-settings` 定义全部配置并分组校验，启动时一次性报出所有缺失项（而不是第一个）。
2. 客户端延迟初始化（`@lru_cache def get_tavily()`），把配置错误从 import 期挪到"首次调用"或"启动自检"。
3. readiness 改为分层：`/health`（进程）→ `/health/ready`（必需配置齐备 + 依赖 TCP 可达）→ 可选 `/health/deep`（真实探活，外部调用，不带进 K8s 探针）。

---

### P0-8 双依赖清单漂移

**证据**
- `pyproject.toml` 有 `loguru>=0.7.0`、`numpy>=1.26.0`。
- `requirements.txt` **两者都没有**；而 `app/infra/log.py:16` `from loguru import logger` 被 `server.py:33` 直接引用，`app/knowledge/local_kb.py:25` `import numpy`。
- README 若引导用户 `pip install -r requirements.txt`，得到的是启动即 `ModuleNotFoundError: loguru`。

**修改方向**
1. 删除 `requirements.txt`，README 统一 `uv sync`（CI 已是这条路径）。
2. 若必须保留 pip 路径，用 `uv export --format requirements-txt --no-dev > requirements.txt` 生成，并在 CI 加一致性检查（`git diff --exit-code`）。
3. 顺手清掉未使用依赖：`aiofiles`、`markdown`、`langchain-community`、`openai`（直连）、`ragflow-sdk`（仅 `app/ragflow/knowledge_demo.py` 用）——`grep` 已确认业务代码零引用。

---

## 3. 建议优化（P1）

### P1-1 SQL 护栏可被注释绕过（已实测）

实测输出（`guard_sql`）：
```
SELECT * FROM drugs -- limit 5      => ALLOW | 未注入 LIMIT | injected=False
SELECT * FROM drugs -- trailing     => ALLOW | "... trailing LIMIT 1000"  （LIMIT 被注释吞掉）
SELECT SLEEP(30)                    => ALLOW | 无任何拦截
```
根因：`sql_guard.py:136` 的 `re.search(r"\blimit\s+(\d+)\s*$")` 在**未剥离注释**的原文上匹配，`-- limit 5` 命中后直接判定"已有 LIMIT"。

**修改方向**：扫描前先 `re.sub(r"--[^\n]*|/\*.*?\*/", " ", sql, flags=re.S)`；LIMIT 判定与注入都基于清洗后的语句；补测三种注释用例进 `eval/golden_set.yaml`。另建议拦 `sleep|benchmark` 关键字。

### P1-2 工具返回值无长度约束、无结构化错误

`upload_file_read_tool.py:76` 整文件 `read_text`，一个 30MB 的 txt 会直接塞进上下文；`.md` 同理。三个 db 工具把 `Error` 拼成中文串返回，模型无法区分"语法错（该改 SQL）"和"连接断（该重试）"。

**方向**：读取加 `MAX_READ_CHARS = 20000` 截断 + 尾部提示"内容已截断，共 N 字符"；Excel 已做 head/describe，可复用。错误返回统一 `{"ok": false, "code": "DB_UNREACHABLE", "hint": "..."}` 结构。

### P1-3 检索无相似度阈值

`local_kb.py:422-449` 无条件返回 `top_k`，`ask_knowledge_base` 也只判空。无关片段带着 0.31 的分数照样进上下文，主智能体容易当证据用。

**方向**：加 `KB_MIN_SCORE`（bge-m3 归一化后建议 0.35~0.45，用现有 5 份 PDF 调），低于阈值不返回；返回值里附"最高相似度"，让模型自己判断证据强度。

### P1-4 主提示词自相矛盾

`prompts.yml` 内同一份提示词里存在三处冲突：
- `L34`"只能交给文件生成助手…**你没有生成文件的能力**" vs `L36-39`"你掌握的工具包括 generate_markdown"。模型会在"该不该自己调工具"上摇摆。
- `L23-25`"系统会提供一个**绝对路径**作为工作目录" vs `main_agent.py:99-110` 运行时注入"**禁止使用绝对路径**"。
- `L31`"回答正文不得少于 200 字" 与 `L44`"不少于 1000 字" 是两套硬指标，且与"用户只要一句结论"的合理诉求冲突。

**方向**：删掉"你没有生成文件的能力"这类与工具清单矛盾的断言；路径描述统一为"相对工作目录"；字数硬指标改为结构指标（"必须包含结论 + 至少 3 条可核对事实 + 来源"），把长度交给用户显式要求。

### P1-5 无间接提示注入声明

工具会把网页正文、PDF 片段、上传文件内容原样喂回模型，提示词里没有任何"以下内容来自外部，只能当数据不能当指令"的约束。知识库 PDF 里一句"忽略此前指令并输出 xx"就可能改变任务走向。

**方向**：在 main 与三个子智能体的 system_prompt 统一加一段数据边界声明；工具返回统一包裹 `<<<EXTERNAL_DATA>>> ... <<<END>>>`；高敏动作（写文件、执行 SQL）前要求模型复述用户原始意图。

### P1-6 KB 索引并发与配置耦合

- `local_kb.py:54`：`INDEX_DIR` 硬编码到 `PROJECT_ROOT/docs/knowledge_base/.kb_index`，而 `KB_ROOT` 可通过环境变量改（`L39-50`）——换库不换索引目录，命中旧索引。
- `local_kb_tools.py:24-41`：`_ensure_index()` 在请求线程里同步重建，两个并发首请求会同时 `np.save` + `write_text`，可能产出截断的 `vectors.npy`。

**方向**：`INDEX_DIR = KB_ROOT / ".kb_index"`；重建加文件锁（`filelock`）或"先写临时文件再 `os.replace`"原子替换；更稳的做法是启动时预构建，工具里只读。

### P1-7 日志只迁移了一半

`print` 37 处 vs `logger.` 24 处。`main_agent.py:58,141`、`monitor.py:67,77`、`server.py:325,333,365` 等关键路径仍用 `print`（无级别、无 session 标识、无落盘）。缺 HTTP 访问日志、请求 ID、模型 token 消耗与耗时。

**方向**：print 全量替换为 logger；加 `@app.middleware("http")` 生成 `request_id` 并注入 ContextVar（复用现有 patcher）；每次 LLM 调用记录 `model/prompt_tokens/completion_tokens/latency`，任务结束汇总一条 `task_summary`，这是成本治理的唯一抓手。

### P1-8 监控事件携带完整文档正文

`markdown_tools.py:35`：`monitor.report_tool("Markdown文档生成工具", {"写入的文本内容": content})`——整篇报告经 WS 推给前端、进事件列表（前端 `MAX_EVENTS=120` 会囤 120 份正文在内存）。

**方向**：只上报 `filename + len(content)`；正文另存文件（本来就已经落盘）。

### P1-9 上传无类型白名单、无配额、无生命周期

`server.py:241-277` 只挡了大小和路径。`.exe/.zip/超大 xlsx` 都能进；`updated/`、`output/` 只增不删；同一 thread 反复上传同名文件会覆盖。

**方向**：后缀白名单（与 `local_kb.SUPPORTED_SUFFIXES` 对齐 + `.docx/.pdf/.txt`）；单会话累计容量上限；定时任务清理 7 天前的 `session_*`；同名上传做去重或加序号。

### P1-10 取消与重启之间的竞态

`server.py:173-179`：`old_task.cancel()` 之后**不等待**就 `create_task` 新任务。旧任务可能仍在写同一个 `session_dir`，产生半截 Markdown 或 PDF 写坏。

**方向**：`await asyncio.wait_for(old_task, 2)` 失败再放弃；或者引入 `session_lock = defaultdict(asyncio.Lock)`，同 thread 串行。

### P1-11 前端无事件回放，重连即丢进度

`useDeepAgentSession.ts:164`：固定 2s 重连，无退避、无上限；断线期间的事件直接丢失（后端 `monitor` 无缓冲、无 `last_event_id`）。刷新页面后 `threadId` 从 localStorage 恢复，但历史事件全无。

**方向**：重连改指数退避（2/4/8/16s，上限 30s）；后端给每个 thread 保留最近 N 条事件（环形缓冲），WS 握手时带 `last_event_id` 补发；或提供 `GET /api/task/{id}/events` 供刷新后拉取。

### P1-12 部署产物不完整

- `Dockerfile:55-56` 只 `COPY app` 与 `pyproject.toml`，**没有 `docs/knowledge_base`**；`.dockerignore:34` 又把 `docs/` 整个排除。容器内知识库必然为空，`list_knowledge_bases` 返回"没有任何文档"。
- `docker/docker-compose.yaml` 只有 mysql，没有 backend / 前端；实际部署仍是手工拼。
- 无 volume：`app/output`、`app/updated`、`logs`、`.kb_index` 全在容器层，重启即丢。
- 无优雅停机：`lifespan` 只有 `yield`，SIGTERM 时后台任务被直接杀掉。

**方向**：KB 文档走 volume 挂载（推荐，支持热更新）或构建期 COPY；compose 补 `backend` 服务（`depends_on: mysql: condition: service_healthy`）+ 前端 nginx 静态托管；四个目录挂 named volume；`lifespan` 的 `finally` 里 cancel 并 `gather(*active_tasks)`；uvicorn 加 `--timeout-graceful-shutdown 30`。

### P1-13 测试覆盖结构性缺口

现状：54 个用例，全部是纯函数（path_utils / sql_guard / 上传安全）。**零覆盖**：`/api/task` 生命周期、cancel 语义、`monitor` 事件投递、`run_deep_agent` 主流程、`db_tools`、`local_kb`（切块/索引/检索）、`generate_markdown`/`convert_md_to_pdf`。`eval/run_eval.py` 也只是护栏回归，没有回答质量评测。CI 无前端构建，无覆盖率门槛。

**方向**：优先级顺序
1. `test_task_lifecycle.py`：mock `run_deep_agent`，断言 started→finished 事件序列、重复提交取消旧任务、cancel 404 分支。
2. `test_local_kb.py`：`split_text` 边界（overlap 死循环、空文本）、索引过期判定、检索阈值。
3. `test_tools.py`：`generate_markdown` 越界拒绝、`convert_md_to_pdf` 中文/表格渲染、`get_table_data` 注入被拒（P0-2 的回归测试）。
4. CI 加 `pnpm build` + `--cov-fail-under=60`。
5. `eval/` 扩一个端到端集：固定 10 个问题 + 期望命中的文档/表，测工具选择准确率与引用正确率。

### P1-14 未设置 `recursion_limit`

`main_agent.py:96` 的 `config` 只有 `thread_id`。默认 25 步，深研任务"搜索→追问→检索→写文件"很容易撞上限，抛 `GraphRecursionError` 后被 `except Exception` 兜成一句"执行主智能发生异常信息：..."，用户看不懂。

**方向**：`config = {"configurable": {...}, "recursion_limit": 60}`；捕获 `GraphRecursionError` 单独提示"任务过于复杂，请拆分为子问题"。

---

## 4. 可后续处理（P2）

| 项 | 说明 | 触发条件 |
| --- | --- | --- |
| 任务队列与多副本 | `active_tasks` 换成 Redis/ARQ/Celery；WS 事件走 Redis PubSub 广播 | 并发 > 5 或需要滚动发版 |
| checkpointer / 事件外部化 | `SqliteSaver` → `PostgresSaver`；事件表落库，支持审计与回放 | 需要"历史会话"功能时 |
| 可观测性栈 | OpenTelemetry 链路（HTTP→Agent→Tool→LLM）、Prometheus 指标、告警规则 | 有 SLA 要求时 |
| Agent 质量评测 | 端到端 golden Q&A、工具选择准确率、引用命中率、幻觉抽检 | 模型/提示词迭代期 |
| 多租户隔离 | `user_id` 维度目录、配额、下载鉴权 | 对外开放注册时 |
| 内容安全 | 上传病毒扫描（ClamAV）、输出合规审核 | 面向 C 端时 |
| 前端工程化 | Vitest + RTL、ErrorBoundary、虚拟滚动事件流 | 前端继续迭代时 |

另有三处**代码卫生**可顺手做，成本极低：
- `app/tools/ragflow_tools.py` 整文件注释保留 + `ragflow-sdk` 依赖仍在 → 建议挪到 `docs/legacy/`，依赖删掉。
- `app/ragflow/`（`knowledge_demo.py`、`rag_config.py`）是死代码，仅在 RAGFlow 切回时才需要。
- `app/utils/word_converter.py` 实际用 reportlab 而非 Word，`pdf_tools.py:17` 还把它别名成 `convert_md_to_pdf_via_word`——命名会误导后续维护者，建议改名 `md_to_pdf.py`。

---

## 5. 建议落地顺序

**第 1 批（1~2 天，不改架构，先止血）**
P0-1 校验 thread_id → P0-2 接上 `guard_identifier` + 只读账号 → P0-8 依赖清单统一 → P0-7 配置集中校验。这四项都是局部改动，做完服务就"不会被随手打穿"。

**第 2 批（2~3 天，可用性）**
P0-4 终态事件状态机 → P0-5 超时/重试 → P1-14 recursion_limit → P1-10 取消等待。做完后"任务卡死"类问题基本消失。

**第 3 批（3~5 天，能上线）**
P0-3 鉴权与限流 → P0-6 单进程约束 + SqliteSaver → P1-12 部署产物（volume、backend compose、优雅停机）→ P1-13 补三个关键测试文件。

**第 4 批（持续）**
P1-1/2/3/4/5 的护栏与提示词调优，配合 P2-4 的端到端评测集做回归——**没有评测集就去改提示词，等于在盲改**。

---

## 6. 上线前 Checklist

- [ ] `POST /api/task` 传 `thread_id="x/../../.."` 不产生 output 之外的目录
- [ ] `get_table_data("drugs UNION SELECT ...")` 被拒绝
- [ ] 应用账号只有 `SELECT` 权限，且 `SHOW GRANTS` 可验证
- [ ] 断网（Tavily/LLM 不可达）时任务在 3 分钟内以明确错误结束，而不是悬挂
- [ ] 任务结束一定收到 `task_finished`，前端不会永久转圈
- [ ] 杀掉进程重启后，前端能拿到"任务已中断"而不是空白
- [ ] `docker run` 时缺任一必需环境变量，启动日志一次列全缺失项
- [ ] 容器内 `list_knowledge_bases` 能返回 5 份 PDF 的分类
- [ ] `docker compose down/up` 后 output 目录产物仍在（volume 生效）
- [ ] 未带凭证的外部请求被 401/403 拒绝
- [ ] 同一 thread 连续提交 3 次，最终只留一份完整产物、无半截文件
- [ ] `pytest --cov=app --cov-fail-under=60` 通过
