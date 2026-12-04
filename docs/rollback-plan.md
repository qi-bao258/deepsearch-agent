# 回滚预案

> 对应上线清单 P0-5。三条回滚路径按"先应用、后数据"排序；
> 每条路径的演练要求见文末。

## 前提：版本锚点

回滚的前提是**镜像和代码都有可回退的版本号**。每次发布前必须打 tag：

```bash
# 代码 tag（触发 CI 产出可追溯的构建）
git tag -a v1.0.0 -m "首个上线版本"
git push origin v1.0.0

# 镜像 tag（默认 compose 构建出的 latest 是覆盖式的，无法回退）
docker tag deepsearch-agent:latest deepsearch-agent:v1.0.0
docker images | grep deepsearch-agent   # 确认两个 tag 都在
```

发布流程从此固定为：`git tag vX.Y.Z && docker tag ... vX.Y.Z`，禁止只留 latest。

## 路径一：应用回滚（最常用，目标 < 5 分钟）

**适用**：后端代码/配置问题——任务卡死、接口 500、鉴权误配置、启动失败。

```bash
# 1. 确认上一个可用版本的镜像 tag 还在本地（不在则需重新 build 旧 git tag）
docker images | grep deepsearch-agent

# 2. 修改 docker/docker-compose.yaml 的 backend.image 为旧版本号
#    （或用 override 文件，避免改动主 compose）：
#    image: deepsearch-agent:v0.9.0

# 3. 只重建 backend，MySQL 不动
cd docker && docker compose up -d --no-deps --force-recreate backend

# 4. 验证
docker ps                              # deepsearch-backend 状态 healthy
curl http://localhost:8000/health/ready
```

**验证通过标准**：`/health/ready` 返回 ready，提交一次任务能收到终态事件。

## 路径二：MySQL 数据回滚（恢复时间 = 备份间隔）

**适用**：数据卷损坏、误删库、init SQL 引入坏数据。

```bash
# —— 备份（建议每次发布前 + 每周例行执行）——
docker run --rm \
  -v deepsearch-agents_deepsearch_mysql_data:/data:ro \
  -v "$(pwd)":/backup alpine \
  tar czf /backup/mysql-data-$(date +%Y%m%d).tar.gz -C /data .

# —— 恢复 ——
# 1. 停掉依赖 MySQL 的服务
cd docker && docker compose stop backend

# 2. 换空卷：先把坏卷改名保留现场，再创建同名空卷
docker volume rename deepsearch-agents_deepsearch_mysql_data \
                    deepsearch-agents_deepsearch_mysql_data_broken
docker volume create deepsearch-agents_deepsearch_mysql_data

# 3. 把备份解进新卷，再启动
docker run --rm \
  -v deepsearch-agents_deepsearch_mysql_data:/data \
  -v "$(pwd)":/backup alpine \
  sh -c "cd /data && tar xzf /backup/mysql-data-YYYYMMDD.tar.gz"
cd docker && docker compose up -d

# 4. 验证：应用账号能查业务库
docker exec deepsearch-mysql mysql -uagent_ro -pagent_ro_pwd deepsearch_db -e "SELECT 1"
```

**注意**：
- 数据丢失上界 = 最近一次备份的间隔，所以备份频率就是 RPO。发布前必备份。
- 现场保留的 `_broken` 卷排查完再删，不要当场 rm。

## 路径三：知识库索引回滚（最简单，秒级）

**适用**：索引损坏、文档误导入、embedding 模型切换后行为异常。

```bash
# 直接删除索引目录，下次任务触发自动重建（BM25 缓存随指纹自动失效）
rm -rf docs/knowledge_base/.kb_index/
# 容器内对应的是 kb_docs volume，删的是 volume 内容：
# docker exec deepsearch-backend rm -rf /app/docs/knowledge_base/.kb_index
```

**安全性**：索引是纯派生物（原文档 + embedding API 可随时重建），无状态依赖，
这是设计上唯一可以"删了就完"的回滚路径。

## 无法回滚的情形（提前知道）

1. **InMemorySaver 内存态任务**：重启即丢。发布窗口选在无任务运行时执行
   （`curl /health` 后观察 active_tasks 为零，或低峰时段）。
2. **output/ 产物文件**：会话生成的报告在 volume `app_output` 中，重建容器不丢，
   但换新 volume 会丢。升级 compose 时**不要**删除 `app_output/app_updated/app_logs` 卷。
3. **数据库 schema 变更**：当前 init SQL 无迁移机制，改表结构需手工执行，
   回滚脚本要提前写在同一变更的 PR 里。

## 演练要求

上线前完成一次**路径一演练**（发布流程本身就是演练）；路径二上线第一周内
做一次备份 + 恢复全流程（用测试数据卷，不动生产卷）；路径三随时可演练，成本为零。
