<div align='center'>
  <h1 style="margin-top: 15px;">「深度研搜」对话式多智能体研究系统</h1>
  <h4><b>deepsearch-agent</b></h4>
  <p><em>基于 DeepAgents 构建的企业级多智能体深度研究平台：主智能体统一调度，专家助手分工检索，多源证据汇总，成果直接落盘交付</em></p>
</div>

<div align='center'>

![AI](https://img.shields.io/badge/AI-Agent-00c853?style=flat)
![DeepAgents](https://img.shields.io/badge/DeepAgents-0.5.7-1C3C3C.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-WebSocket-009688.svg?logo=fastapi&logoColor=white)
![License](https://img.shields.io/badge/license-MIT-blue.svg)

[快速开始](#quick-start) • [核心能力](#features) • [功能截图](#screenshots) • [系统架构](#architecture) • [技术实现](#implementation) • [接口契约](#api)

</div>

![深度研搜工作台、推荐问题与会话侧栏](docs/screenshots/home.png)

## 从研究问题到可核对的报告

面向金融、电商研究和业务分析。你可以从一份政策 PDF 开始，追问某一页的依据，也可以只查销售表、比较公开资料，最后导出答复或请求生成报告。每个问题按需选择数据源。

[使用指南与 FAQ](docs/guide.md) · [评测方法与结果](docs/evaluation.md) · [审查及升级说明](docs/audit.md) · [界面图集](docs/screenshots/README.md)

![深度研搜工作台](docs/screenshots/home.png)

<a id="features"></a>

## ✨ 核心能力

- **一主三从的多智能体编排**
  - 主智能体负责任务拆解、专家调度与结果汇总；三个专家助手各自负责一类信息源，上下文彼此隔离。
- **多来源检索而非模型裸答**
  - `Tavily` 负责公开网络资料，`MySQL` 负责结构化业务数据，本地向量知识库负责私有文档，上传附件由主智能体直接读取。
- **可核对的知识库混合检索**
  - 向量 + BM25 关键词融合（`KB_HYBRID=1` 默认开启），专名、型号、数字类查询命中率更高；返回带分类、文件名、页码与相关度分数的原文片段，提示词层强制约束引用口径。
- **会话记忆与权限**
  - 在同一进程内继续追问。按账号隔离任务、事件、文件、历史与收藏。共享规则可通过 `AGENT_SHARED_POLICY` 只读注入。
- **轻量任务分级**
  - 可选 `LLM_FAST` 处理限定的短文本改写，默认复用主模型。知识库检索时如向量请求失败，混合模式可降级为关键词检索。
- **从检索到交付的完整闭环**
  - 真实调用工具、读取数据、生成 Markdown，并按需转换为 PDF 落盘，前端直接提供产物下载。
- **长任务执行过程全程可观察**
  - 任务启动、工具调用、助手调度、任务结果、取消与异常均通过 `monitor` 推送到前端，形成可回放的事件流。
- **用户与知识库管理**
  - MySQL 账号密码登录，管理员可开通与停用账号、调整角色、重置密码、上传知识库文档及重建索引。支持旧版静态令牌。
- **清晰的工程分层**
  - `DeepAgents + FastAPI + WebSocket + React` 四层解耦，智能体层、工具层、服务层、文件层职责分明。

<a id="screenshots"></a>

## 🖼️ 功能截图

![订单环比简报，真实模型调用](docs/screenshots/answer.png)

| 账号登录 | 成员与权限管理 |
| --- | --- |
| [![登录](docs/screenshots/login.png)](docs/screenshots/login.png) | [![用户管理](docs/screenshots/accounts.png)](docs/screenshots/accounts.png) |

![知识库文档、分类与索引管理](docs/screenshots/knowledge-admin.png)

以上截图取自本地 Chrome，答复来自真实模型。[查看全部 12 张截图，包括多文件上传、使用说明与移动端](docs/screenshots/README.md)

<a id="architecture"></a>

## 🏗️ 系统架构

```mermaid
flowchart LR
  API --> AuthDB[(MySQL 账号、会话与历史)]
  UI[React 19 + Ant Design] <-->|HTTP / WebSocket| API[FastAPI 鉴权与任务管理]
  API --> A[DeepAgents 主智能体]
  A <--> M[LangGraph 会话检查点]
  A --> W[Tavily 公开搜索]
  A --> D[SQL 校验与 MySQL 只读查询]
  A --> K[管理员知识库检索]
  K --> R[向量与 BM25 融合]
  A --> F[会话附件与 Markdown / PDF]
  A --> E[Monitor 执行事件]
  E --> API
```

### Agent 工作流程

```mermaid
flowchart TD
  Q[连接事件流并提交任务] --> G{身份与请求有效}
  G -->|否| X[返回错误]
  G -->|是| T[恢复会话并选择模型]
  T --> P{需要额外证据}
  P -->|是| S[按权限和问题选择工具]
  S --> C{证据够用}
  C -->|否| B[改写检索一次或说明缺口]
  C -->|是| A[汇总并按需生成文件]
  B --> A
  P -->|否| A
  A --> V{最后一条是有效 AI 文本}
  V -->|是| O[返回答复与成功终态]
  V -->|否| Z[失败终态]
  S -->|超时或取消| Y[通知客户端并释放任务]
```

工具选择、澄清与改写由提示词引导。身份、可用助手、超时和最终消息类型由代码检查。

采用 DeepAgents 典型的 **Orchestrator-Workers** 模式：主智能体是调度中心，三个专家助手负责信息获取，文件工具由主智能体直接掌握。

项目围绕两条主线展开：

| 主线 | 做什么 | 涉及模块 |
| --- | --- | --- |
| 多智能体深度研搜 | 规划、分派、检索、读取附件、汇总与生成交付物 | `DeepAgents` / `LangGraph` / `LangChain` / `Tavily` / `MySQL` / 本地向量库 |
| 前后端实时闭环 | 启动任务、上传文件、推送过程、展示结果与下载产物 | `FastAPI` / `WebSocket` / `React` / `Vite` |

### 智能体与工具

| 归属 | 能力 | 工具 |
| --- | --- | --- |
| 主智能体 | 任务规划、助手调度、结果汇总、附件读取、文件交付 | `read_file_content`、`generate_markdown`、`convert_md_to_pdf`（另有 DeepAgents 内置文件系统工具） |
| 网络搜索助手 | 查询互联网公开信息、新闻、政策与网页资料 | `internet_search` |
| 数据库查询助手 | 发现表名、预览表结构与样例数据、执行 SQL | `list_sql_tables`、`get_table_data`、`execute_sql_query` |
| 知识库助手 | 发现可用分类、检索私有文档原文片段 | `list_knowledge_bases`、`ask_knowledge_base` |

<a id="implementation"></a>

## 🛠️ 技术实现

| 模块 | 技术 | 作用 |
| --- | --- | --- |
| 智能体框架 | `DeepAgents 0.5.7` | 创建主智能体与子智能体，承接长任务、多工具、多助手调度 |
| 图与检查点 | `LangGraph 1.1.10` | 提供底层运行时与 `InMemorySaver` 会话检查点 |
| 模型与工具抽象 | `LangChain 1.2.17` / `langchain-openai 1.2.1` | 封装 OpenAI 兼容模型、工具声明与 Agent 调用结构 |
| 大模型接入 | OpenAI 兼容接口 | 默认接入阿里云百炼（`qwen-max`），地址、模型、超时（120s）与重试（2 次）均可在 `.env` 调整 |
| 网络搜索 | `Tavily` | 为网络搜索助手提供公开资料检索，瞬时失败自动重试（默认 3 次） |
| 结构化数据 | `MySQL 8.4` / `mysql-connector-python` | 为数据库助手提供药品、库存、销售业务数据（只读账号 `agent_ro`） |
| 私有知识库 | 本地轻量 RAG（`numpy` 向量 + `rank-bm25`/`jieba` 关键词混合） | 为知识库助手提供内部文档检索，索引随文档指纹自动重建 |
| 文件处理 | `pypdf` / `python-docx` / `openpyxl` / `pandas` / `ReportLab` | 读取上传附件、生成 Markdown、转换 PDF |
| 后端接口 | `FastAPI` / `Uvicorn` | 任务、取消、上传、下载、知识库管理、健康检查与 WebSocket 接口 |
| 实时通信 | `WebSocket` | 按会话推送任务、助手、工具、结果与异常事件 |
| 前端 | `React 19` / `Vite 7` / `Ant Design 5` / `Tailwind CSS 4` | 对话式研搜界面、登录门控、事件流、知识库管理与文件下载 |
| 依赖管理 | `uv` / `pnpm` | 管理 Python 后端与前端依赖 |
| 工程质量 | `pytest` / `ruff` / GitHub Actions | 单测、静态检查、安全评测门禁与镜像构建 |
| 可观测性 | `loguru` | 结构化日志，自动注入 session / thread 上下文 |
| 容器化 | Docker 多阶段构建 | 非 root 运行、双探针健康检查 |

### 知识库检索方案

项目实现了两套可切换的知识库接入：默认的**本地轻量 RAG** 与可选的 **RAGFlow**（当前停用，切换方式见下文）。

本地轻量 RAG 的设计要点：

- **文档解析**：`pypdf` / `python-docx` / `openpyxl`，支持 PDF、Word、Excel、Markdown、TXT
- **分型切块**：研报类段落长，`.pdf` / `.docx` / `.xlsx` 用 600 字/块；结构化文本 `.md` / `.txt` / `.csv` 用 500 字/块；递归分隔符从段落级逐层降级，碎块（< 50 字）合并或丢弃
- **句级重叠**：相邻块重复前块尾部完整句（预算 120 字符），替代固定字符硬重叠
- **混合检索**：`KB_HYBRID=1`（默认）时向量余弦 + BM25 关键词融合，BM25 按有序片段内容在进程内缓存一份，文档变更自动重建；置 `0` 退回纯向量
- **向量化**：OpenAI 兼容 Embedding 接口，默认 `BAAI/bge-m3`（1024 维），批量大小 16

RAGFlow 版本的工具实现以注释形式完整保留在 `app/tools/ragflow_tools.py`、`app/agent/subagents/knowledge_base_agent.py`、`app/prompt/prompts.yml` 中，部署 RAGFlow 后恢复对应注释即可切回（`.env` 中 RAGFlow 配置项已预留）。

## 📁 项目结构

```text
deepsearch-agent/
├── app/
│   ├── agent/
│   │   ├── subagents/              # 网络搜索、数据库查询、知识库三个子智能体
│   │   ├── llm.py                  # OpenAI 兼容模型初始化（超时/重试可配）
│   │   ├── main_agent.py           # 主智能体组装与 run_deep_agent 执行入口
│   │   └── prompts.py              # 读取 app/prompt/prompts.yml
│   ├── api/
│   │   ├── context.py              # ContextVar 保存 thread_id 与 session_dir
│   │   ├── monitor.py              # 任务/助手/工具/结果/取消/异常事件推送
│   │   └── server.py               # FastAPI 全部 REST 接口与 WebSocket 入口
│   ├── infra/
│   │   ├── settings.py             # 启动时集中校验关键配置（fail fast）
│   │   ├── sql_guard.py            # SQL 安全护栏
│   │   └── log.py                  # loguru 结构化日志（注入 session/thread）
│   ├── knowledge/local_kb.py       # 本地轻量 RAG（解析、分型切块、混合检索）
│   ├── memories/AGENTS.md          # 旧版共享记忆文件，保留但不自动加载
│   ├── prompt/prompts.yml          # 主智能体与子智能体提示词配置
│   ├── ragflow/                    # RAGFlow 配置加载（可选方案，当前停用）
│   ├── tools/                      # Tavily、MySQL、知识库、附件读取、Markdown、PDF 工具
│   ├── utils/path_utils.py         # 路径解析与会话目录越界拦截
│   ├── output/                     # 运行时生成：每个会话的 Markdown、PDF 产物
│   └── updated/                    # 运行时生成：用户上传文件的会话暂存目录
├── docker/
│   ├── docker-compose.yaml         # MySQL 8.4 + 后端镜像一键编排（五卷持久化）
│   └── mysql/mysql.sql             # drugs / inventory / sales_records 业务数据与只读账号
├── docs/
│   ├── images/                     # 架构图与界面截图
│   ├── knowledge_base/             # 知识库示例资料（金融行业、电商行业两类）
│   └── *.md                        # 知识库上传、上线清单、生产就绪评审等设计文档
├── eval/
│   ├── golden_set.yaml             # 安全护栏回归评测集（40 条）
│   ├── golden_qa.yaml              # 知识库检索命中率评测集（20 题）
│   ├── run_eval.py                 # 护栏离线评测执行入口（CI 门禁）
│   └── run_qa_eval.py              # 检索质量评测入口（需 Embedding API）
├── frontend/                       # React 19 + Vite + Ant Design 前端项目
├── scripts/
│   └── e2e_check.py                # 端到端链路验证（REST + WebSocket 闭环）
├── tests/                          # pytest 单测
├── .github/workflows/ci.yaml       # CI：Lint & Test / Eval Gate / Docker Build
├── start-all.bat                   # Windows 一键启动（MySQL + 后端 + 前端）
├── start-backend.bat               # Windows 后端启动（127.0.0.1:8000 --reload）
├── start-frontend.bat              # Windows 前端启动（corepack pnpm，5173）
├── Dockerfile                      # 后端两阶段构建镜像
├── pyproject.toml                  # Python 依赖与 ruff / pytest 配置
├── uv.lock                         # uv 锁定文件（唯一依赖来源，安装统一走 uv sync）
└── .env.example                    # 环境变量示例（含全部默认值与注释）
```

<a id="quick-start"></a>

## 🚀 快速开始

### 1. 准备环境

- Python `3.12`（pyproject 锁定 `>=3.12,<3.13`）与 `uv`
- Docker 与 Docker Compose
- Node.js 20+（启用 corepack）与 `pnpm`
- 可用的大模型 API Key（OpenAI 兼容，默认阿里云百炼）
- Tavily API Key（[app.tavily.com](https://app.tavily.com/) 注册获取）
- Embedding API Key（默认硅基流动，`BAAI/bge-m3`）

### 2. 安装依赖

```bash
git clone https://github.com/qi-bao258/deepsearch-agent.git
cd deepsearch-agent
uv sync
```

### 3. 配置环境变量

方案 A 使用 [DeepSeek 官方密钥](https://platform.deepseek.com/api_keys) 设置 OPENAI_API_KEY，使用[硅基流动密钥](https://cloud.siliconflow.cn/account/ak) 设置 EMBEDDING_API_KEY。不要混用。LLM_MODEL 优先于旧变量 LLM_QWEN_MAX。DeepSeek 官方接口默认关闭思考模式，避免多轮工具调用丢失供应商专用字段。


```bash
cp .env.example .env
```

#### 在工作台填写 API Key

启用 [MySQL 账号登录](docs/guide.md#accounts) 后，用管理员账号打开侧栏的 **模型配置**。核对服务域名，在对应输入框粘贴密钥并点击该行的 **保存**。新任务会立即使用新配置，所有用户共享。保存只检查格式，不会发起计费请求。

<img src="docs/screenshots/model-keys.png" alt="模型配置面板，展示主模型、快速模型、向量模型、联网搜索和备用知识库的独立输入框" width="390">

- 快速模型默认沿用主模型密钥，也可单独设置。向量模型和 Tavily 使用各自服务商的密钥。
- 点击 **恢复默认配置** 可移除该项的网页设置，重新使用后端启动时的环境配置。模型名称和服务地址仍在后端设置。
- 页面不会回显已保存的密钥。后端以明文保存到私有目录，请限制访问权限，远程访问使用 HTTPS。[查看存储位置和 Docker 配置](docs/guide.md#model-keys)

#### 通过环境变量配置

按实际服务修改 `.env`。下方密钥均为占位符，完整清单见 `.env.example`。

```bash
# LLM 配置（OpenAI 兼容接口）
OPENAI_BASE_URL=https://api.deepseek.com
OPENAI_API_KEY=你的DeepSeek_API_KEY
LLM_MODEL=deepseek-v4-pro
LLM_FAST=deepseek-flash
LLM_TIMEOUT=120
LLM_MAX_RETRIES=2

# Tavily 配置
TAVILY_API_KEY=你的_TAVILY_API_KEY
TAVILY_MAX_ATTEMPTS=3

# Embedding 配置（本地知识库使用）
EMBEDDING_BASE_URL=https://api.siliconflow.cn/v1
EMBEDDING_API_KEY=你的_EMBEDDING_API_KEY
EMBEDDING_MODEL=BAAI/bge-m3
EMBEDDING_BATCH_SIZE=16
KB_TOP_K=5
KB_HYBRID=1

# MySQL 配置（agent_ro 由初始化 SQL 自动创建，仅 SELECT 权限）
MYSQL_USER=agent_ro
MYSQL_PASSWORD=agent_ro_pwd
MYSQL_DATABASE=deepsearch_db
MYSQL_HOST=localhost
MYSQL_PORT=3307

# 服务安全（对外部署前必配，详见下文「安全边界」）
ADMIN_TOKEN=
APP_AUTH_TOKEN=
CORS_ALLOW_ORIGINS=http://localhost:5173,http://127.0.0.1:5173
```

### 4. 启动 MySQL 业务库

`docker/mysql/mysql.sql` 会在 MySQL 容器首次创建数据目录时自动导入 `drugs` / `inventory` / `sales_records` 三张业务表，并创建只读账号 `agent_ro`。

仅启动业务库（后端在宿主机裸跑的场景）：

```bash
docker compose --env-file .env -f docker/docker-compose.yaml up -d mysql
```

或整套编排（MySQL + 后端镜像一起启动，后端读仓库根目录 `.env`）：

```bash
docker compose --env-file .env -f docker/docker-compose.yaml up -d --build
```

> 注意：数据卷已存在时 MySQL 不会重复执行初始化脚本，需要重建 volume 才会重新导入。

### 5. 准备知识库

把资料放入 `docs/knowledge_base/<分类名>/` 即可，仓库已自带金融行业、电商行业两类示例资料。索引在首次任务触发时自动构建。

手动构建与检索自测：

```bash
uv run python -m app.tools.local_kb_tools
```

### 6. 启动后端

```bash
uv run uvicorn app.api.server:app --host 127.0.0.1 --port 8000 --reload
```

Windows 下也可双击 `start-backend.bat`（监听 `127.0.0.1:8000`），或用 `start-all.bat` 一键拉起 MySQL、后端与前端。

> **单进程约束**：`InMemorySaver`、`active_tasks` 与 WebSocket 连接表都存活在进程内存中，
> 启动参数必须保持 `--workers 1`（默认值），**禁止扩容多 worker 或多副本**——
> 否则 WS 连接与后台任务会落在不同进程，事件永远推不到前端。横向扩容前需要先
> 外部化 checkpointer 与任务状态（见 `docs/production-readiness-review.md` P2-2）。

### 7. 启动前端

```bash
cd frontend
corepack pnpm install
corepack pnpm dev
```

访问 `http://localhost:5173`。默认连接 `http://localhost:8000` 与 `ws://localhost:8000`，可在 `frontend/.env.local` 中通过 `VITE_API_BASE_URL`、`VITE_WS_BASE_URL` 覆盖。

### 8. 登录与角色

启用 MySQL 登录请参阅[账号初始化和权限管理](docs/guide.md#accounts)。使用独立账号库，普通用户不能访问知识库或管理成员。管理员可在侧栏的[模型配置](docs/screenshots/model-keys.png)中填写各服务的 API Key。仅管理员开通账号。

- **关闭账号登录且未配置任何 token**（默认）：本机调试直接使用；知识库写端点（上传/重建）默认拒绝服务（`KB_UPLOAD_REQUIRE_AUTH=1`），如需本机免 token 调试请显式置 `0`
- **配置了 `ADMIN_TOKEN` / `APP_AUTH_TOKEN`**：前端弹出登录门控，输入对应 token 进入
  - 管理员（`ADMIN_TOKEN`）：旧接口管理权限（成员管理须使用账号密码），前端可见知识库管理入口（上传文档、重建索引）
  - 助理（`APP_AUTH_TOKEN`）：仅基础研搜任务（提问、附件、产物下载），知识库端点一律 403
  - 兼容旧部署：只配置 `APP_AUTH_TOKEN` 时该账号视为管理员
- WebSocket 同样要求鉴权：`/ws/{thread_id}` 使用 WebSocket 子协议传递凭据，远端必须使用 WSS

## 🛡️ 安全边界

模型生成的 SQL、文件路径和上传文件名都不可信——提示词注入可以让它返回 `DROP TABLE`、`../../.env` 或 `../../app/config.py`。本项目没有把这些风险交给提示词，而是在工具层做了程序化拦截：

| 风险面 | 拦截位置 | 机制 |
| --- | --- | --- |
| SQL 写操作与注入 | `app/infra/sql_guard.py` | 语句白名单（仅 `SELECT` / `WITH`）、禁止关键字词边界扫描（含 `SLEEP`/`BENCHMARK`）、多语句拦截、强制 `LIMIT` |
| 注释绕过 LIMIT | `app/infra/sql_guard.py` | 校验与执行前剥离 `--` 与 `/* */` 注释 |
| 表名 / 字段名注入 | `app/infra/sql_guard.py` + `app/tools/db_tools.py` | 标识符仅允许 `[A-Za-z_][A-Za-z0-9_]{0,63}`，拼接前强制校验；应用侧使用只读账号 `agent_ro` |
| 文件路径越界 | `app/utils/path_utils.py` | `resolve()` 后校验，仅放行会话目录与 `updated/`，其余抛 `PathSecurityError` |
| 上传文件名穿越 | `app/api/server.py` | 剥离目录成分、落盘路径二次确认、50 MB 单文件上限 |
| 会话目录穿越 | `app/api/server.py` + `app/agent/main_agent.py` | `thread_id` 在 `/api/task`、`/api/upload`、`/ws` 三处统一白名单 `^[A-Za-z0-9_-]{1,64}$`；`run_deep_agent` 创建目录前二次确认落在 output 根内 |
| 接口未授权访问 | `app/api/server.py` | MySQL 会话或静态令牌 RBAC（`ADMIN_TOKEN` / `APP_AUTH_TOKEN`）+ 知识库写端点权限红线（未启用鉴权时 503）+ `/health` 探针豁免 |
| 资源滥用 | `app/api/server.py` | 并发任务上限（默认 3）、query 长度上限（默认 4000 字）、任务超时（默认 600s）、LangGraph 步数上限（默认 60） |

设计上有两个细节值得说明：

- **词边界匹配**：`update_time` 不会被误判为 `update` 关键字；`WHERE name = 'delete'` 里的字面量也不会触发拦截。
- **LIMIT 强制补齐**：无 `LIMIT` 时自动补、超界时自动收紧，避免一次查询把整张表拉回模型上下文。

## ✅ 测试与评测

[查看本机实测、模拟边界和复验说明](docs/evaluation.md)。

```bash
uv run pytest -q                     # SQL 护栏、RBAC、知识库 API、切块、路径解析、上传安全
uv run ruff check .                  # 静态检查
uv run ruff format --check .         # 格式检查
uv run python -m eval.run_eval       # 安全护栏回归评测（阈值 100%）
uv run python -m eval.offline_qa      # 本地文档 + 模拟向量超时
uv run python eval/run_qa_eval.py    # 知识库检索命中率评测（需 Embedding API）
uv run python scripts/e2e_check.py   # 端到端链路验证（需后端运行中）
```

- `eval/golden_set.yaml` 收录 **40 条**护栏用例，覆盖三类边界：语句类型与时序（s 系列 22 条）、标识符长度与字符集（i 系列 10 条）、路径放行与越界（p 系列 8 条）。评测门槛设为 **100%**：护栏是确定性规则，任何一条既有判定被改变都属于回归，因此适合作为 CI 门禁——CI 中评测与单测是两个独立 job，单测失败说明代码坏了，评测失败说明安全判定被改了。
- `eval/golden_qa.yaml` 收录 **20 题**知识库检索评测，可用 `--top-k` 调整检索深度，产出 `eval/qa_report.json`（逐题名次与耗时）。
- `scripts/e2e_check.py` 先连接事件流再提交任务。只有 `task_finished` 状态为 `success` 且有答复才通过。通过进程环境变量 `APP_AUTH_TOKEN` 传入凭据，避免写入命令历史。真实请求可能收费。

单测全部基于 TestClient 与纯函数，不依赖 MySQL、LLM、Tavily 等外部服务，CI 无需注入任何密钥即可完整跑通。

### 实际服务检查

`uv run python -m eval.live_services` 会实际调用 MySQL、Tavily、Embedding 和聊天模型，可能产生费用。探针返回 200 不能证明外部凭据有效。[结果与失败排查](docs/evaluation.md)

## 🐳 容器化

如果本机无法在 Docker 中下载依赖，可参考[离线构建与启动](docs/guide.md#offline-build)。该方法需要已有匹配的可信 Linux 镜像。

后端镜像（两阶段构建：`builder` 装依赖 → `runtime` 只拷虚拟环境）：

```bash
docker build -t deepsearch-agent .
docker run --rm -p 127.0.0.1:8000:8000 --env-file .env deepsearch-agent
```

国内网络下 PyPI 直连可能极慢，可指定镜像源：

```bash
docker build --build-arg UV_INDEX_URL=https://mirrors.aliyun.com/pypi/simple/ -t deepsearch-agent .
```

镜像特性：

- 运行阶段不含包管理器，以非 root 用户 `appuser` 运行
- `HEALTHCHECK` 打 `/health/ready`，配置漏填时被标记为不健康，而非等用户请求失败才发现
- 两个探针职责分开：`/health` 只判进程存活，`/health/ready` 校验关键环境变量是否齐备

整套本地编排（MySQL + 后端，含持久化卷）：

```bash
docker compose --env-file .env -f docker/docker-compose.yaml up -d --build
```

| 卷 | 持久化内容 |
| --- | --- |
| `deepsearch_mysql_data` | MySQL 数据目录 |
| `app_output` | 会话产物（Markdown / PDF） |
| `app_updated` | 用户上传附件 |
| `app_logs` | loguru 运行日志 |
| `kb_docs` | 知识库文档（默认复用镜像内置示例，可改绑定挂载热更新） |

<a id="api"></a>

## 🔌 接口契约

| 接口 | 说明 |
| --- | --- |
| `GET /health` | 存活探针 |
| `GET /health/ready` | 就绪探针，校验关键环境变量 |
| `GET /api/auth/whoami` | 当前账号角色查询（`role` + `auth_enabled`，前端据此显隐管理入口） |
| `GET /api/model-keys` | 仅账号管理员可查看模型、服务域名及配置来源，不返回密钥 |
| `PUT /api/model-keys/{service}` | 更新指定服务的密钥，支持 `chat`、`fast`、`embedding`、`search`、`ragflow` |
| `DELETE /api/model-keys/{service}` | 清除指定服务的网页设置，恢复默认配置 |
| `POST /api/task` | 启动一次 DeepAgents 后台任务 |
| `POST /api/task/{thread_id}/cancel` | 取消指定会话任务 |
| `POST /api/upload` | 上传一个或多个文件到当前会话（单文件 50 MB 上限） |
| `GET /api/files` | 列出当前会话输出目录中的生成文件 |
| `GET /api/download` | 下载输出目录中的文件 |
| `GET /api/kb/categories` | 列出知识库分类（管理员） |
| `GET /api/kb/documents` | 列出分类下文档（管理员） |
| `POST /api/kb/documents` | 上传文档到知识库（管理员，单文件默认 20 MB 上限） |
| `POST /api/kb/rebuild` | 触发知识库索引重建（管理员） |
| `GET /api/kb/rebuild/status` | 查询重建进度（管理员） |
| `WebSocket /ws/{thread_id}` | 推送执行事件；鉴权采用子协议，兼容旧查询参数 |

事件类型：`session_created`、`task_started`、`assistant_call`、`tool_start`、`task_result`、`task_finished`、`task_cancelled`、`error`。

## 🚧 能力边界

「深度研搜」聚焦多智能体工程主链路，覆盖 DeepAgents 调度、真实工具接入、文件交付、FastAPI 接口、WebSocket 实时推送、RBAC 鉴权、安全护栏、单元测试与容器化。以下生产治理能力未刻意展开：

- 公开自助注册、单点登录和多因素认证
- 文件上传的病毒扫描与内容审核
- 任务队列、分布式执行与大规模并发治理
- 全量事件持久化、完整模型上下文恢复与审计追踪
- 生产监控、告警、链路追踪与灰度发布
- 复杂报告编辑、协同工作流与权限化文件管理

这些能力适合在主链路跑通之后继续扩展。当前版本的目标是把多智能体研究系统最关键的工程骨架做扎实、跑稳定。

## 来源与授权

原作者齐宝 · [原始项目](https://github.com/qi-bao258/deepsearch-agent) · [MIT License](LICENSE)
