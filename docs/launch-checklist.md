# 上线待办清单（2026-12-03 基线评估）

> 前置状态：安全止血、任务状态机、超时预算、鉴权限流、优雅停机、RAG 混合检索均已在代码层完成，
> pytest 102 passed、离线评测 100%。本清单评估的是**从"代码完成"到"正式可用"还缺什么**。

## 阻断项（P0，不解决不能对外提供）

### 1. 提交当前改动，建立版本基线

```bash
# 1.1 .gitignore 已补 .workbuddy/（会话数据不进库），确认后暂存全部改动
git status --porcelain                 # 31 项：22 改 + 3 新增 + 1 删除 requirements.txt
git add -A && git status               # 确认没有 .workbuddy/ 混入

# 1.2 建议拆 3 个 commit（也可单个提交，重点是可追溯）：
git commit -m "feat(security): 配置集中校验、SQL 表名护栏、鉴权限流与任务状态机"   # app/ tests/
git commit -m "feat(rag): 知识库混合检索（BM25+向量 RRF 融合）与部署产物"          # app/knowledge/ pyproject uv.lock Dockerfile docker/ .env.example
git commit -m "docs: 上线审计报告、待办清单与回滚预案"                             # docs/ README.md .gitignore

# 1.3 push 并盯 CI 四道门禁（lint / format / pytest / eval）
git push
gh run watch --exit-status             # 无 gh 则到 GitHub Actions 页面看
```

**通过标准**：`git status --porcelain` 为空，CI 全绿。失败时先本地复现：
`uv run ruff check . && uv run pytest -q && uv run python -m eval.run_eval`

### 2. 真实链路端到端验证（脚本：`scripts/e2e_check.py`）

```bash
# 2.1 启动后端（另开终端）
uv run uvicorn app.api.server:app --host 0.0.0.0 --port 8000

# 2.2 确认配置齐备（缺项会显示 required_missing）
curl http://localhost:8000/health/ready

# 2.3 三条子链路各跑一次，全部收到 task_finished 才算过：
uv run python scripts/e2e_check.py --query "结合本地知识库，总结2026年全球投资展望对资产配置的核心建议"   # 知识库链路
uv run python scripts/e2e_check.py --query "搜索2026年AI Agent领域的最新进展并给出要点"               # 网络搜索链路
uv run python scripts/e2e_check.py --query "知识库里有哪些金融行业文档，查一下数据库有哪些表"          # 数据库+列表链路

# 2.4 把三次总耗时记到本清单底部（性能与成本基线）
```

**通过标准**：3 次运行退出码全为 0（脚本在收到 `task_finished` 时打印 PASS）；
事件流顺序完整（session_created → tool_start… → task_finished），无 error 事件。
**风险**：若卡在无终态事件超时，优先查 main_agent 状态机的最后一步 tool_calls 分支。

### 3. 容器构建与启动验证

```bash
# 3.1 首次启动（在 docker/ 目录执行；.env 会被 env_file 读入）
cd docker && docker compose up -d --build
docker compose ps                      # 两个服务均 healthy/running

# 3.2 验证 agent_ro 只读账号（init SQL 自动创建；旧数据卷不重跑 init，见 3.4）
docker exec deepsearch-mysql mysql -uagent_ro -pagent_ro_pwd deepsearch_db -e "SELECT 1"

# 3.3 验证知识库文档进了镜像/卷
docker exec deepsearch-backend ls /app/docs/knowledge_base   # 应看到 电商行业 金融行业

# 3.4 旧数据卷时手工补 agent_ro：
# docker exec -i deepsearch-mysql mysql -uroot -p<root密码> deepsearch_db \
#   < <(sed -n '/只读应用账号/,$p' docker/mysql/mysql.sql)

# 3.5 容器内再跑一次端到端（脚本 2.3 换 --base http://localhost:8000 即可，compose 已映射端口）
```

**通过标准**：3.2 查询成功；后端容器 healthcheck 转 healthy；
3.5 至少知识库链路 PASS。
**风险**：HEALTHCHECK 打 /health/ready，.env 缺项会让容器反复重启——先跑 2.2 再启动容器。

### 4. 鉴权开启与权限验证

```bash
# 4.1 .env 追加（当前 APP_AUTH_TOKEN 为空，必须设置后才算完成）
#   APP_AUTH_TOKEN=<生成一个强随机串，如 openssl rand -hex 24>
#   CORS_ALLOW_ORIGINS=http://localhost:5173        # 收敛到实际前端地址

# 4.2 重启后端，验证三个鉴权行为：
curl -o /dev/null -w "%{http_code}\n" http://localhost:8000/api/task -X POST \
     -H "Content-Type: application/json" -d '{"query":"hi"}'          # 期望 401
curl -o /dev/null -w "%{http_code}\n" http://localhost:8000/api/task -X POST \
     -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
     -d '{"query":"hi"}'                                              # 期望 200
uv run python scripts/e2e_check.py --token <token> --query "数据库有哪些表"   # WS 也带 token

# 4.3 数据库权限收敛验证（agent_ro 必须写不进）：
docker exec deepsearch-mysql mysql -uagent_ro -pagent_ro_pwd deepsearch_db \
  -e "INSERT INTO 任意表名 VALUES (1)"          # 期望报错 1142 INSERT command denied

# 4.4 前端配置：frontend/.env.local 设 VITE_API_TOKEN=<同值>
```

**通过标准**：4.2 三项全部符合预期；4.3 数据库拒绝写入。
**风险**：token 会打进前端静态文件，只当访问门槛不当机密；对外部署必须走 HTTPS。

### 5. 回滚预案（文档已就绪：`docs/rollback-plan.md`）

```bash
# 5.1 版本锚点（回滚的前提，当前 latest 覆盖式 tag 无法回退）：
git tag -a v1.0.0 -m "首个上线版本" && git push origin v1.0.0
docker tag deepsearch-agent:latest deepsearch-agent:v1.0.0

# 5.2 发布前数据卷备份（RPO 取决于备份频率，先做第一次）：
docker run --rm -v deepsearch-agents_deepsearch_mysql_data:/data:ro \
  -v "$(pwd)":/backup alpine tar czf /backup/mysql-data-$(date +%Y%m%d).tar.gz -C /data .

# 5.3 按文档演练路径一（应用回滚）：改 compose 的 image 为旧 tag ->
#     docker compose up -d --no-deps --force-recreate backend -> /health/ready 验证
```

**通过标准**：tag 与备份产物存在；路径一演练走通且恢复时间 < 5 分钟。
**风险**：InMemorySaver 内存态任务重启即丢——发布窗口选无任务运行的时段。

## 高优项（P1，上线两周内补齐）

### 6. 回答质量评测（当前 eval 只测护栏）
- **完成标准**：golden_set 增加 10-20 条调研类问题，用 LLM-judge 或人工评分建立基线
- **风险**：现在调 prompts.yml（包括清理已知自相矛盾项）是盲改，可能改坏不改好
- **工作量**：0.5-1d

### 7. 监控指标与告警（当前为零）
- **现状**：仅进程内 WS 事件流 + loguru 文件日志，无 /metrics、无任务成功率/耗时/token 计数、无告警
- **完成标准**（最小可行，不必上 Prometheus）：
  - server 内存计数：任务总数/失败数/超时数/并发峰值，暴露到 `/health` 扩展字段
  - loguru 按天轮转 + 关键错误关键字（如 `task_finished status=failed`）接一个最简告警
    （企业微信/邮件 webhook，失败率 >20% 触发）
- **风险**：无指标 = 用户先于你发现服务挂了；LLM 供应商配额耗尽这种慢性故障完全不可见
- **工作量**：0.5d

### 8. 性能压测一次
- **完成标准**：并发 3 个真实任务同时跑（当前 MAX_CONCURRENT_TASKS=3），观察内存、任务排队、
  WS 推送是否串扰；记录 MySQL 连接峰值（当前每次查询新建连接，无池化，必要时引 pooling）
- **风险**：并发上限是拍脑袋值，真实 LLM 吞吐下可能 600s 预算普遍不够；无池化在高频查询下连接抖动
- **工作量**：0.5d

### 9. 缺陷处理补漏
- **完成标准**：三条边界路径有明确用户可见行为：
  - LLM 返回空内容/格式异常 → task_finished(failed) 带原因，前端可显示
  - Embedding 服务 5xx → 知识库工具返回降级提示而非整任务失败
  - 任务超时（600s）→ 已有 wall-clock 预算，验证前端收到明确的超时终态而非永久转圈
- **风险**：缺陷处理缺失时用户看到的是"没反应"，客服成本不可控
- **工作量**：0.5d

### 10. 文档说明更新
- **完成标准**：README 反映三块变化：鉴权与前端 token 配置、RAG 混合检索（KB_HYBRID 开关、
  相关度分数量级变化）、部署步骤（compose 两服务 + agent_ro 注意事项）
- **风险**：文档与代码漂移已是本项目的历史短板（用户画像中明确项）
- **工作量**：0.5h

## 可延后项（P2，上线后迭代）

| # | 事项 | 完成标准 | 风险 |
|---|---|---|---|
| 11 | prompts.yml 自相矛盾清理（"无文件生成能力" vs generate_markdown；200字 vs 1000字） | 抵触条目归零，配质量评测验证 | 模型行为摇摆的根因，但盲改有回归风险，依赖 #6 |
| 12 | 未使用依赖清理（aiofiles/markdown/langchain-community/ragflow-sdk） | uv sync 后全量引用检查通过 | 极低；只是镜像体积与供应链面 |
| 13 | SqliteSaver 替换 InMemorySaver（P0-6 长期方案） | 重启后任务状态可恢复；当前单 worker 语义不变 | 中；checkpointer 序列化需验证 deepagents 状态可 pickle |
| 14 | 前端取消/超时/错误提示完善 | 每种终态有对应 UI 反馈 | 低 |
| 15 | MySQL 连接池化 | `mysql.connector.pooling` 接入，压测验证 | 低 |

## 建议执行顺序

```
第 1 天：#1 提交（命令见各步骤） → #2 端到端（scripts/e2e_check.py） → #4 鉴权
第 2 天：#3 容器验证 → #5 回滚预案（docs/rollback-plan.md）→ 对外发布
上线第一周：#7 监控 → #8 压测 → #9 缺陷补漏 → #10 文档
上线第二周起：#6 质量评测 → #11 提示词清理 → P2 逐项
```

## 一句话结论

代码层的上线门槛（安全、状态机、超时、部署产物）已经跨过，**当前真正的缺口是"验证"而非"实现"**：
31 项改动未提交、真实模型链路未跑通、容器未构建、鉴权未开启、零监控、零回滚。
按上面顺序做完 P0 五项即可对外；P1 决定的是"上线后过得好不好"。
