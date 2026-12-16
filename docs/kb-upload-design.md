# 知识库文档上传与更新方案评估

> 本文记录初始方案。当前默认拒绝同一分类下的同名文件，无论大小是否相同。操作步骤见[使用指南](guide.md)。

> 2026-12-03 · 评估「上传新文档以更新知识库」按钮的可行性，并给出实现设计。
>
> **实施状态（2026-12-03）：MVP 已完成。** 后端 `/api/kb/*` 五个端点、重建锁与状态机、
> 原子写、前端管理抽屉均已落地；pytest 19 个新用例 + 全量 136 passed；E2E 验证
> （上传校验链 → 真实重建 → 进度轮询 → 混合检索命中新文档）全部通过。
> DELETE 端点（P1.5）与增量重建（P2）尚未实现。

## 一、可行性结论

**可行，且基础设施约 90% 已就绪。** 真正要做的不是从零造上传能力，而是把已有的「隐式自动重建」升级为「显式、有反馈、可控制」的管理流程。

### 现状盘点

| 能力 | 现状 | 位置 |
|---|---|---|
| 文件上传校验 | ✅ 成熟：文件名清洗、越界二次确认、分块写入+超限中断清理 | `server.py /api/upload`（50MB 上限） |
| 重建触发 | ✅ 已有隐式机制：指纹（路径+大小+mtime）变化 → 下次检索时 `_ensure_index()` 自动全量重建 | `local_kb_tools.py:30-41` |
| 重建进度回调 | ✅ `rebuild_index(progress: callable)` 已支持进度钩子（未被消费） | `local_kb.py:713` |
| 索引指纹校验 | ✅ 文档增删改后自动识别过期 | `local_kb.py:656-691` |
| 权限 | ✅ 可复用 APP_AUTH_TOKEN（Bearer，全端点强制） | `server.py` |
| Docker 持久化 | ✅ `kb_docs:/app/docs/knowledge_base` volume 已挂载 | `docker-compose.yaml:70` |

### 现状的两个缺口（本方案要解决的核心）

1. **重建成本被转嫁给下一次查询**：上传后什么都不做，指纹过期，用户下一次提问时 `_ensure_index` 静默全量重建（当前 344 块 + 新文档块，每次 embedding 调用），该任务无解释地多等几分钟，前端只显示"知识库检索中"。
2. **无管理界面**：上传知识库文档目前只能进容器/改目录，无格式预检、无重复检测、无进度反馈、无失败重试。

## 二、推荐功能流程（状态机）

```
用户选文件 → 前端预校验（后缀/大小）→ POST /api/kb/documents
  ├─ 后端校验：后缀白名单 → 大小上限 → 文件名清洗+落盘越界确认
  │            → 解析预检（read_document 试解析，0 页/全空 → 拒绝）
  │            → 重复检测（同名同大小 → 拒绝或 overwrite 覆盖）
  ├─ 返回 {accepted[], rejected[{name, reason}], rebuild_required: true}
  └─ 前端展示成功/失败清单，提示「建议立即重建」

点击「重建索引」→ POST /api/kb/rebuild
  ├─ 状态机：idle → building → (success | failed)
  ├─ 后台线程执行 rebuild_index(progress=回调)，回调更新全局进度
  └─ 前端轮询 GET /api/kb/rebuild/status 展示进度条
       ├─ success → 列表刷新，新文档可检索
       └─ failed → 显示 last_error + 「重试」按钮（幂等，重新触发即可）

兜底：若用户跳过重建直接提问，_ensure_index 的自动重建仍在
      （但被重建锁互斥，不会与手动重建并发）——旧索引在重建完成前
      继续服务，检索不中断。
```

## 三、关键模块划分

### 后端（3 个改动点）

| 模块 | 改动 |
|---|---|
| `app/api/server.py` | 新增 `/api/kb/*` 路由组（见下节）；复用 `/api/upload` 的三段校验模式（文件名清洗 → 越界确认 → 分块写+超限清理），抽成 `_save_uploaded_file()` 共用 |
| `app/knowledge/local_kb.py` | ① `rebuild_index` 原子写（vectors/meta 先写 `.tmp` 再 `os.replace`，防止中断留半成品）；② 模块级 `threading.Lock` 重建锁 + `rebuild_status()` 查询函数（防止手动重建与 `_ensure_index` 自动重建并发双跑） |
| `app/infra/settings.py` | 新增 `KB_UPLOAD_MAX_SIZE`（默认 20MB，知识库文档从严于会话附件的 50MB）、`KB_UPLOAD_REQUIRE_AUTH`（默认 true：token 未启用时上传端点直接 503） |

### 前端（2 个新组件 + 1 入口）

| 模块 | 改动 |
|---|---|
| `components/KnowledgeManager.tsx` | 管理抽屉：分类选择下拉（`GET /api/kb/categories`）→ 拖拽/点选上传 → 结果清单（绿=入库/红=拒绝+原因）→ 重建进度条（轮询）→ 失败重试按钮 → 已入库文档列表 |
| `lib/api.ts` | 新增 5 个接口封装（带 API_TOKEN） |
| `App.tsx` 侧栏 | 「知识库」入口按钮（管理动作低频，放侧栏「历史会话」下方；不复用会话附件上传——语义不同：会话附件写 `updated/`，KB 文档写 `knowledge_base/` 并参与索引） |

## 四、接口设计

```
GET  /api/kb/categories                  # 分类列表 + 各分类文档数
     → [{name: "金融行业", docs: 3}, ...]

GET  /api/kb/documents                   # 已入库文档清单
     → [{name, category, size, mtime, indexed: true}]

POST /api/kb/documents                   # 上传（multipart）
     form: files[] + category + overwrite=false
     校验链：category ∈ {list_categories()}（防穿越）→ 逐文件：
       后缀 ∈ SUPPORTED_SUFFIXES → ≤ KB_UPLOAD_MAX_SIZE
       → 解析预检（0 页/全空文本拒绝）→ 同名同大小拒绝（overwrite=true 时覆盖）
     → 200 {accepted: [...], rejected: [{name, reason}], rebuild_required: true}

POST /api/kb/rebuild                     # 触发后台重建
     → 200 {status: "building"}  |  409 {status: "building"} 若已在建

GET  /api/kb/rebuild/status              # 轮询（前端 building 期间每 2s）
     → {status: "idle|building|success|failed",
        progress: 0-100, stage: "parsing|embedding|saving",
        docs: 5, chunks: 344, last_error: ""}

DELETE /api/kb/documents                 # P1.5 可选：按 name+category 删除
```

进度方案取舍：**轮询而非 WS**——现有 WS 是 per-thread 的（`/ws/{thread_id}`），重建无 thread 归属；为一次性管理动作新开全局 WS 通道成本大于收益，2s 轮询足够（重建全程 30s-3min）。

## 五、边界情况与风险

| # | 风险 | 处理 |
|---|---|---|
| 1 | **并发双重建**（手动 + `_ensure_index` 自动） | `threading.Lock` 全局互斥；`/api/kb/rebuild` 在 building 时返回 409；这是最需要小心的点 |
| 2 | **重建中断留半成品索引** | vectors/meta 原子写（tmp + os.replace）；中断后指纹仍匹配旧文档？——不会，指纹已变，`_ensure_index` 会再触发，自愈 |
| 3 | **上传后不重建就提问** | 旧索引继续服务（检索不中断），自动重建兜底但受锁保护；前端上传成功后明确提示建议重建 |
| 4 | **重复文档** | 默认拒绝同名同大小；覆盖模式靠指纹天然感知变更；同 content 不同名不拦（成本高于收益，MVP 放过） |
| 5 | **解析预检失败**（扫描件 PDF、空文档） | read_document 试解析，0 页或全文 <10 字拒绝，拒绝原因直接返回给用户（"PDF 无可提取文本，可能是扫描件"） |
| 6 | **权限** | 上传/删除是写操作：`KB_UPLOAD_REQUIRE_AUTH=true` 时 APP_AUTH_TOKEN 未配置直接 503 拒绝服务，杜绝"无鉴权的公开写接口"；多用户角色控制属 P2（当前单用户部署） |
| 7 | **容器内写权限** | named volume 首挂复制镜像层内容并保留 appuser 属主，理论可写；**上线验证清单需加一条**：容器内实际写一个测试文件确认 |
| 8 | **重建期间 embedding API 故障** | 状态机 failed + last_error 透传（限流/超时文案）；「重试」幂等 |
| 9 | **全量重建成本随库增长** | 当前 344 块可接受；库 >2000 块时做增量重建（按文档指纹保存向量分段，只嵌入变更文档），列 P2 |
| 10 | **恶意大文件/深目录** | 大小上限 + 分块写超限即断（复用现有模式）+ category 白名单；文件名清洗复用 `Path(...).name` |

## 六、分期实施建议

| 阶段 | 内容 | 工作量 |
|---|---|---|
| **MVP** | POST /api/kb/documents（校验+预检+重复检测）+ POST /api/kb/rebuild + GET status + 前端管理抽屉 + 重建锁 + 原子写 | 1.5-2d |
| **P1.5** | DELETE 端点 + 文档列表展示索引状态 + 上传多文件批量结果优化 | 0.5d |
| **P2** | 增量重建（按文档指纹分段嵌入）+ 多用户角色控制 + 全局 WS 进度通道 | 1-2d |

MVP 验收标准：上传一个新 PDF → 看到进度条走完 → 立即提问能检索到新文档内容且 golden QA 基线不回退；上传同名文档被拒；上传扫描件 PDF 得到明确拒绝原因；重建中途杀进程 → 重启后 `_ensure_index` 自愈。
