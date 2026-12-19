"""
FastAPI 接口层与项目闭环入口

负责承接前端的任务提交、任务取消、文件上传/下载、输出文件列表查询和
WebSocket 长连接。HTTP 接口只做轻量调度，真正的 DeepAgents 执行放到后台
任务中；执行进度、工具调用和最终结果由 monitor 按 thread_id 推送给前端。

安全与稳定性约束（对应上线审计 P0-1 / P0-3 / P0-6 / P0-7 / P1-10）：
- thread_id 在 /api/task、/api/upload、/ws 三处统一走正则白名单，杜绝目录穿越；
- 可选 Bearer Token 鉴权（APP_AUTH_TOKEN 助理账号 / ADMIN_TOKEN 管理员账号）
  留空仅限本机调试，
  配置后所有 /api 与 /ws 强制校验；助理账号对知识库管理端点（/api/kb/*）一律 403；
- 并发任务上限（MAX_CONCURRENT_TASKS）与 query 长度上限，防止配额被刷爆；
- 启动时集中校验配置，缺什么一次性报全；停机时取消后台任务并等待退出；
- 同一会话重复提交时先等旧任务退出，避免新旧任务并发写同一目录。
"""

import asyncio
import base64
import hashlib
import os
import re
import threading
import uuid
from contextlib import asynccontextmanager
from pathlib import Path
from typing import List, Optional

import uvicorn
from fastapi import (
    FastAPI,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    WebSocket,
    WebSocketDisconnect,
)
from fastapi.exception_handlers import request_validation_exception_handler
from fastapi.exceptions import RequestValidationError
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool

from app.agent.main_agent import run_deep_agent
from app.api import accounts, model_keys
from app.api.context import kb_allowed
from app.api.monitor import manager
from app.infra.log import logger
from app.infra.settings import (
    KB_UPLOAD_MAX_SIZE,
    KB_UPLOAD_REQUIRE_AUTH,
    validate_settings,
)
from app.knowledge import local_kb

# 单个上传文件的大小上限（50 MB）。
# 没有上限时，一个超大文件就能占满磁盘或拖垮请求处理。
MAX_UPLOAD_SIZE = 50 * 1024 * 1024

# ---- 任务接口的安全与限流参数（均可通过环境变量覆盖）----
# query 长度上限：超长输入只会撑爆上下文与费用，不带来信息量
MAX_TASK_QUERY_LENGTH = int(os.getenv("MAX_TASK_QUERY_LENGTH", "4000"))
# 全局并发任务上限：每个任务都会占用 LLM 配额与事件循环
MAX_CONCURRENT_TASKS = int(os.getenv("MAX_CONCURRENT_TASKS", "3"))
# 同一会话被重复提交时，等待旧任务退出的时间（秒）
TASK_REPLACE_WAIT_SECONDS = float(os.getenv("TASK_REPLACE_WAIT_SECONDS", "2.0"))
# 固定 Bearer Token；留空表示不启用鉴权（仅限本机调试场景）。
# 双账号角色体系：ADMIN_TOKEN 是管理员（全部权限，含知识库管理等敏感操作），
# APP_AUTH_TOKEN 是助理账号（仅基础研搜检索类任务，KB 端点全部 403）。
# 兼容旧部署：未配置 ADMIN_TOKEN 时，APP_AUTH_TOKEN 持有者即管理员。
AUTH_TOKEN = os.getenv("APP_AUTH_TOKEN", "").strip()
ADMIN_TOKEN = os.getenv("ADMIN_TOKEN", "").strip()
# 允许的前端来源，逗号分隔；生产环境必须收敛到实际域名
CORS_ALLOW_ORIGINS = [
    origin.strip()
    for origin in os.getenv(
        "CORS_ALLOW_ORIGINS", "http://localhost:5173,http://127.0.0.1:5173"
    ).split(",")
    if origin.strip()
]

# thread_id 白名单：字母数字下划线连字符，长度 1-64。
# 它会参与 output/session_{thread_id} 目录拼接、WS 路由与 checkpointer key，
# 任何路径成分（/ \ ..）都等价于目录穿越入口，必须在这层挡住。
_THREAD_ID_PATTERN = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


def _valid_thread_id(thread_id: str) -> bool:
    """thread_id 是否通过白名单校验"""
    return bool(thread_id) and bool(_THREAD_ID_PATTERN.fullmatch(thread_id))


# ---------------------------------------------------------------------------
# 双账号角色体系（RBAC 简化版）
#
# admin（ADMIN_TOKEN）：全部操作权限，含知识库上传/重建等敏感操作；
# assistant（APP_AUTH_TOKEN）：仅基础研搜检索类任务——提问、上传会话附件、
#   查看与下载自己的任务产物；知识库管理端点（/api/kb/*）一律 403。
# MySQL 会话按账号和权限域隔离，静态令牌沿用原有身份。
# ---------------------------------------------------------------------------

ROLE_ADMIN = "admin"
ROLE_ASSISTANT = "assistant"

# 参与鉴权校验的全部 token（去空）
VALID_TOKENS = {t for t in (AUTH_TOKEN, ADMIN_TOKEN) if t}


def _scope(token: str) -> str:
    if not (VALID_TOKENS or accounts.enabled):
        return ""
    return hashlib.sha256(token.encode()).hexdigest()[:24] + "_"


def _owns(path: Path, root: Path, request: Request) -> bool:
    if not path.is_relative_to(root):
        return False
    parts = path.relative_to(root).parts
    return not (VALID_TOKENS or accounts.enabled) or bool(
        parts and parts[0].startswith("session_" + request.state.scope)
    )


def _resolve_role(bearer_header: str) -> str:
    """
    由 Authorization 头解析账号角色

    仅在鉴权启用（VALID_TOKENS 非空）且中间件已确认 token 合法后调用。
    """
    if ADMIN_TOKEN and bearer_header == f"Bearer {ADMIN_TOKEN}":
        return ROLE_ADMIN
    if AUTH_TOKEN and bearer_header == f"Bearer {AUTH_TOKEN}":
        # 旧部署兼容：未配置 ADMIN_TOKEN 时基础账号即管理员
        return ROLE_ASSISTANT if ADMIN_TOKEN else ROLE_ADMIN
    # 理论不可达（中间件已先行校验），保守按最低权限处理
    return ROLE_ASSISTANT


def _request_role(request: Request) -> str:
    """从 request.state 取角色；中间件未覆盖的路径默认最低权限"""
    return getattr(request.state, "role", ROLE_ASSISTANT)


# 知识库分类名白名单：中英文、数字、下划线、连字符，长度 1-40。
# 分类名会拼成 KB_ROOT 下的子目录路径，"." "/" "\\" 等路径成分
# 一律不允许出现，从源头杜绝目录穿越。
_KB_CATEGORY_PATTERN = re.compile(r"^[\w\-]{1,40}$", re.UNICODE)


def _safe_upload_name(filename: Optional[str]) -> Optional[str]:
    """
    客户端提供的文件名清洗：只取最后一段，剥离全部目录成分

    file.filename 完全由客户端提供，传 "../../app/config.py" 就能覆盖源码；
    Path(...).name 是第一道防线。清洗失败返回 None。
    """
    safe_name = Path(filename or "").name
    if not safe_name or safe_name in {".", ".."}:
        return None
    return safe_name


async def _save_uploaded_file(
    file: UploadFile, target_path: Path, max_size: int
) -> int:
    """
    分块写入上传文件并返回字节数；超限立即中断并清理残片

    调用方负责先完成文件名清洗（_safe_upload_name）与落盘路径越界确认。
    """
    size = 0
    try:
        with target_path.open("wb") as buffer:
            while chunk := await file.read(1024 * 1024):
                size += len(chunk)
                if size > max_size:
                    buffer.close()
                    target_path.unlink(missing_ok=True)
                    raise UploadError(
                        f"文件 {target_path.name} 超过 {max_size // 1024 // 1024} MB",
                        code=FILE_ERROR,
                    )
                buffer.write(chunk)
    except UploadError:
        raise
    except Exception as e:
        logger.exception(f"上传文件写入失败: {target_path.name}")
        target_path.unlink(missing_ok=True)
        raise UploadError(f"文件写入失败: {e}", code=FILE_ERROR) from e
    return size


@asynccontextmanager
async def lifespan(_app: FastAPI):
    """
    服务生命周期入口。

    启动：
    1. 集中校验配置（P0-7）——缺失的必需变量一次性报全，而不是启动后逐个崩；
       可选能力组（知识库/数据库）缺失只降级并告警，不阻断启动。
    2. 绑定当前事件循环到 WebSocket 管理器，确保后台 Agent 任务可以把
       monitor 事件投递回 FastAPI 所在的 loop。

    停机（P0-6 短期）：
    取消所有仍在执行的后台任务并等待退出，避免容器停止时留下半写文件。
    """
    if accounts.enabled:
        model_keys.store.load()
    report = validate_settings()
    if accounts.enabled:
        report["required_missing"] = [
            k for k in report["required_missing"] if k not in model_keys.FIELDS.values()
        ]
    if report["required_missing"]:
        raise RuntimeError(
            f"启动失败，缺失必需环境变量：{', '.join(report['required_missing'])}。"
            "请对照 .env.example 补齐后重启。"
        )
    for group, configured in report["groups"].items():
        if not configured:
            logger.warning(
                f"可选能力组「{group}」配置不完整，对应的子智能体调用将返回"
                "可读错误提示，其余功能不受影响"
            )

    if accounts.enabled:
        await run_in_threadpool(accounts.check_ready)
    if ADMIN_TOKEN and ADMIN_TOKEN == AUTH_TOKEN:
        raise RuntimeError("两个角色必须使用不同令牌")
    if not (VALID_TOKENS or accounts.enabled):
        logger.warning(
            "APP_AUTH_TOKEN / ADMIN_TOKEN 均未配置，接口鉴权未启用——"
            "仅限本机调试使用，对外部署前必须配置（见 .env.example）"
        )
    elif AUTH_TOKEN and not ADMIN_TOKEN:
        logger.warning(
            "仅配置 APP_AUTH_TOKEN：该账号按旧部署兼容规则视为管理员；"
            "如需区分管理员/助理账号，请同时配置 ADMIN_TOKEN"
        )

    loop = asyncio.get_running_loop()
    manager.set_loop(loop)
    logger.info(f"WebSocket Manager bound to loop: {id(loop)}")
    yield

    # 优雅停机：给后台任务发取消信号，最多等待 10 秒
    pending = [task for task in active_tasks.values() if not task.done()]
    for task in pending:
        task.cancel()
    if pending:
        done, still_running = await asyncio.wait(pending, timeout=10.0)
        for task in still_running:
            logger.warning(f"停机时任务未能退出，可能留下半写文件: {task}")


# 当前文件位于 app/api/server.py，运行时目录统一收敛到 app 目录
current_dir = Path(__file__).resolve().parent
project_root = current_dir.parent

app = FastAPI(title="DeepAgents API", lifespan=lifespan)

# 保存 thread_id -> 后台 Agent 任务，用于同一会话任务替换和主动取消
active_tasks: dict[str, asyncio.Task] = {}

# output 保存每个会话最终工作区，前端只允许从这里浏览和下载生成文件
output_dir = project_root / "output"
output_dir.mkdir(exist_ok=True)

# updated 暂存用户上传文件，run_deep_agent 启动时会复制到对应 output/session_xxx
updated_dir = project_root / "updated"
updated_dir.mkdir(exist_ok=True)

if accounts.enabled:
    app.include_router(accounts.router)


@app.get("/api/auth/methods")
def methods():
    return {"password": accounts.enabled, "token": bool(VALID_TOKENS)}


async def principal(token):
    if token in VALID_TOKENS:
        return _resolve_role("Bearer " + token), _scope(token), None
    if accounts.enabled:
        user = await run_in_threadpool(accounts.identity, token)
        if user:
            return user["role"], user["scope"] + "_", user
    return None


@app.exception_handler(RequestValidationError)
async def validation_error(request, exc):
    if request.url.path.startswith(("/api/auth/", "/api/users", "/api/model-keys")):
        return JSONResponse({"detail": "请检查账号、密码长度与角色格式"}, 422)
    return await request_validation_exception_handler(request, exc)


@app.exception_handler(accounts.mysql.Error)
async def database_error(request, exc):
    logger.error("账号数据库不可用 errno=%s", exc.errno)
    return JSONResponse({"detail": "账号服务暂不可用，请稍后重试"}, 503)


@app.middleware("http")
async def auth_middleware(request: Request, call_next):
    request.state.scope = ""
    request.state.role = ROLE_ADMIN
    path = request.url.path
    if (
        request.method != "OPTIONS"
        and path.startswith("/api")
        and path not in {"/api/auth/login", "/api/auth/methods"}
        and (accounts.enabled or VALID_TOKENS)
    ):
        header = request.headers.get("authorization", "")
        try:
            resolved = await principal(
                header[7:] if header.startswith("Bearer ") else ""
            )
        except accounts.mysql.Error as exc:
            return await database_error(request, exc)
        if not resolved:
            return JSONResponse({"code": 40100, "message": "请重新登录"}, 401)
        request.state.role, request.state.scope, request.state.user = resolved
    return await call_next(request)


# 跨域来源收敛到实际前端地址（P0-3）：通配符 + credentials 的组合
# 会被浏览器拒绝，也等于把接口暴露给任意来源的页面
app.add_middleware(
    CORSMiddleware,
    allow_origins=CORS_ALLOW_ORIGINS,
    expose_headers=["Content-Disposition"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


class TaskRequest(BaseModel):
    """前端启动任务时提交的请求体。"""

    query: str
    thread_id: Optional[str] = None


# 业务错误码：前端按 code 做分支，message 只用于展示。
# 统一异常出口把这些异常收敛成 JSON，避免默认的 500 页面把堆栈带回客户端。
INVALID_PARAM = 10001
FILE_ERROR = 50001


class UploadError(Exception):
    """上传接口的可预期失败，带业务码"""

    def __init__(self, message: str, code: int) -> None:
        super().__init__(message)
        self.message = message
        self.code = code


@app.exception_handler(UploadError)
async def handle_upload_error(_request: Request, exc: UploadError) -> JSONResponse:
    """上传失败统一返回 {code, message}，参数类错误按 400，落盘类错误按 500"""
    status_code = 400 if exc.code == INVALID_PARAM else 500
    logger.warning(f"上传失败 code={exc.code} message={exc.message}")
    return JSONResponse(
        status_code=status_code,
        content={"code": exc.code, "message": exc.message},
    )


def _forget_task(thread_id: str, task: asyncio.Task) -> None:
    """
    清理已结束任务的登记关系。

    done_callback 触发时，active_tasks 中可能已经被新任务替换；只有仍是同一个
    task 时才删除，避免误清理同 thread_id 下刚启动的新任务。
    """
    if active_tasks.get(thread_id) is task:
        active_tasks.pop(thread_id, None)


async def _retire_old_task(thread_id: str) -> None:
    """
    取消同 thread_id 的旧任务并短暂等待其退出（P1-10）。

    只发 cancel 不等待的话，旧任务可能仍在写同一个 session 目录，
    与新任务交错产生半写文件。等不到就记录告警后放行——
    目录本身按会话隔离，最坏情况是产物被覆盖，不再是数据竞争。
    """
    old_task = active_tasks.get(thread_id)
    if not old_task or old_task.done():
        if old_task:
            _forget_task(thread_id, old_task)
        return

    old_task.cancel()
    done, still_running = await asyncio.wait(
        {old_task}, timeout=TASK_REPLACE_WAIT_SECONDS
    )
    for task in done:
        # 取出已结束任务的异常，避免 asyncio 的"异常未被读取"告警
        if not task.cancelled() and task.exception():
            logger.debug(f"被替换的旧任务异常退出: {task.exception()}")
    if still_running:
        logger.warning(
            f"thread_id={thread_id} 旧任务 {TASK_REPLACE_WAIT_SECONDS}s 内未退出，"
            "可能与新任务并发写同一会话目录"
        )


@app.get("/health", tags=["ops"])
async def health():
    """
    存活探针。

    只反映进程是否存活，不探测下游依赖——依赖探活交给 /health/ready。
    两者分开是为了避免外部服务抖动被误判成本服务不可用而触发反复重启。
    """
    return {"status": "ok"}


@app.get("/health/ready", tags=["ops"])
async def readiness():
    """
    就绪探针。

    基于 app/infra/settings.py 的集中配置清单：必需变量（LLM、Tavily）齐全才
    判 ready；可选能力组（知识库、MySQL）单独上报状态，让"功能降级"可见。
    只校验配置是否齐备，不发真实请求：既能拦住「漏填配置导致必然失败」这类
    最常见的部署问题，又不会让探针本身变成外部服务的压力来源。
    """
    report = validate_settings()
    ready = not report["required_missing"]

    if not ready:
        logger.warning(f"就绪检查未通过，缺失配置: {report['required_missing']}")

    return JSONResponse(
        status_code=200 if ready else 503,
        content={
            "status": "ready" if ready else "not_ready",
            "required_missing": report["required_missing"],
            "optional_groups": report["groups"],
        },
    )


@app.get("/api/auth/whoami", tags=["ops"])
async def whoami(request: Request):
    """
    当前账号角色查询（前端据此显隐知识库管理等管理员入口）

    :return: {"role": "admin" | "assistant", "auth_enabled": bool}
    """
    user = getattr(request.state, "user", None)
    return {
        **({"username": user["username"], "id": user["id"]} if user else {}),
        "role": _request_role(request),
        "auth_enabled": bool(VALID_TOKENS or accounts.enabled),
    }


@app.get("/api/model-keys")
async def key_status(request: Request):
    accounts.account(request, True)
    return JSONResponse(
        model_keys.store.status(), headers={"Cache-Control": "no-store"}
    )


def update_key(request, service, change):
    accounts.account(request, True)
    if (
        any(not task.done() for task in active_tasks.values())
        or local_kb.rebuild_running()
    ):
        raise HTTPException(409, "正在执行任务或重建索引，请结束后再保存")
    return model_keys.store.update(service, change)


@app.put("/api/model-keys/{service}")
async def save_key(request: Request, service: str, change: model_keys.KeyChange):
    return update_key(request, service, change)


@app.delete("/api/model-keys/{service}")
async def restore_key(request: Request, service: str):
    return update_key(request, service, None)


@app.post("/api/task")
async def run_task(request: TaskRequest, http: Request):
    """
    启动一次 DeepAgents 后台任务。

    HTTP 请求只负责创建后台协程并立即返回，后续执行轨迹、子智能体调用和最终
    答案都会由 monitor 通过 `/ws/{thread_id}` 推送给同一会话的前端。
    """
    if accounts.enabled and not os.getenv("OPENAI_API_KEY"):
        raise HTTPException(503, "主模型缺少 API Key，请联系管理员在「模型配置」中填写")
    query = (request.query or "").strip()
    if not query:
        raise HTTPException(status_code=400, detail="query 不能为空")
    if len(query) > MAX_TASK_QUERY_LENGTH:
        raise HTTPException(
            status_code=400,
            detail=f"query 超过 {MAX_TASK_QUERY_LENGTH} 字符上限，请精简任务描述",
        )

    thread_id = request.thread_id or str(uuid.uuid4())
    # thread_id 会拼进 session 目录路径，白名单校验是第一道防线（P0-1）
    if not _valid_thread_id(thread_id):
        raise HTTPException(
            status_code=400,
            detail="thread_id 非法：仅允许字母、数字、下划线、连字符，长度 1-64",
        )

    # 全局并发上限（P0-3）：每个任务都消耗 LLM 配额与执行资源
    running_count = sum(1 for task in active_tasks.values() if not task.done())
    if running_count >= MAX_CONCURRENT_TASKS:
        raise HTTPException(
            status_code=429,
            detail=f"当前并发任务已达上限（{MAX_CONCURRENT_TASKS}），请稍后重试或取消已有任务",
        )

    # 同一会话重复提交：先取消并等待旧任务退出，再启动新任务（P1-10）
    public_id = thread_id
    thread_id = http.state.scope + thread_id
    await _retire_old_task(thread_id)
    if thread_id in active_tasks:
        raise HTTPException(409, "上一任务尚未退出，请稍后重试")
    if sum(not t.done() for t in active_tasks.values()) >= MAX_CONCURRENT_TASKS:
        raise HTTPException(429, "并发已满")

    # create_task 把长耗时 Agent 执行交给事件循环，接口本身不用等待最终结果
    permission = kb_allowed.set(_request_role(http) == ROLE_ADMIN)
    try:
        task = asyncio.create_task(run_deep_agent(query, thread_id))
    finally:
        kb_allowed.reset(permission)
    active_tasks[thread_id] = task
    task.add_done_callback(lambda finished_task: _forget_task(thread_id, finished_task))

    return {"status": "started", "thread_id": public_id}


@app.post("/api/task/{thread_id}/cancel")
async def cancel_task(thread_id: str, request: Request):
    """
    取消指定 thread_id 对应的后台 Agent 任务。

    注意：取消会向 asyncio.Task 注入 CancelledError。若底层第三方工具正在执行不可中断
    的同步阻塞调用，任务可能需要等该调用返回后才会真正结束。
    """
    public_id = thread_id
    thread_id = request.state.scope + thread_id
    task = active_tasks.get(thread_id)
    if not task or task.done():
        active_tasks.pop(thread_id, None)
        raise HTTPException(status_code=404, detail="任务不存在或已结束")

    # 先发取消信号，再短暂等待协程响应；底层阻塞时返回 cancelling 让前端继续展示
    task.cancel()
    try:
        await asyncio.wait_for(asyncio.shield(task), timeout=1.0)
    except asyncio.CancelledError:
        _forget_task(thread_id, task)
        return {"status": "cancelled", "thread_id": public_id}
    except asyncio.TimeoutError:
        return {"status": "cancelling", "thread_id": public_id}
    except Exception:
        _forget_task(thread_id, task)
        return {"status": "cancelled", "thread_id": public_id}

    _forget_task(thread_id, task)
    return {"status": "cancelled", "thread_id": public_id}


@app.post("/api/upload")
async def upload_files(
    request: Request, files: List[UploadFile] = File(...), thread_id: str = Form(...)
):
    """
    文件上传接口 (File Upload)。

    目标：
    1. 接收用户上传的一个或多个文件。
    2. 保存到 `updated/session_{thread_id}` 目录。
    3. 供 Agent 在后续任务中读取和分析。

    Args:
        files (List[UploadFile]): 文件对象列表。
        thread_id (str): 关联的任务会话 ID。
    """
    # thread_id 直接参与目录拼接，白名单校验是第一道防线（P0-1）：
    # `..` 会让 updated/session_../escape 落到 updated 之外。
    if not _valid_thread_id(thread_id):
        raise UploadError(
            "thread_id 为空或含非法字符（仅允许字母、数字、下划线、连字符，长度 1-64）",
            code=INVALID_PARAM,
        )

    # 上传文件先按会话隔离保存，避免不同任务读取到彼此的附件
    thread_id = request.state.scope + thread_id
    target_dir = updated_dir / f"session_{thread_id}"
    target_dir.mkdir(parents=True, exist_ok=True)

    saved_files = []
    for file in files:
        # file.filename 完全由客户端提供：清洗与越界确认缺一不可（P0-1）
        safe_name = _safe_upload_name(file.filename)
        if not safe_name:
            logger.warning(f"跳过非法文件名: {file.filename!r}")
            continue

        file_path = target_dir / safe_name

        # 二次确认落盘路径仍在会话目录内
        if not file_path.resolve().is_relative_to(target_dir.resolve()):
            logger.warning(f"拒绝越界的上传路径: {file_path}")
            continue

        size = await _save_uploaded_file(file, file_path, MAX_UPLOAD_SIZE)
        saved_files.append(safe_name)
        logger.info(f"上传完成 name={safe_name} size={size}")

    return {"status": "uploaded", "files": saved_files}


@app.get("/api/download")
async def download_file(path: str, request: Request):
    """
    文件下载接口 (File Download)。

    目标：
    1. 根据绝对路径下载文件。
    2. 严格的安全检查，防止越权访问。

    Args:
        path (str): 文件的绝对路径 (通常从 list_files 接口获取)。
    """
    try:
        # resolve 后再做 is_relative_to，防止 `../` 之类的路径穿越到 output 之外
        abs_path = Path(path).resolve()
        output_abs = output_dir.resolve()

        if not _owns(abs_path, output_abs, request):
            if VALID_TOKENS or accounts.enabled:
                return JSONResponse({"error": "禁止访问"}, status_code=403)
            return {"error": "拒绝访问: 只能下载输出目录下的文件"}
    except Exception:
        return {"error": "无效的路径参数"}

    if not abs_path.is_file():
        return {"error": "文件不存在"}

    # FileResponse 会以流式响应返回文件内容，并让浏览器使用原文件名下载
    return FileResponse(abs_path, filename=abs_path.name)


@app.get("/api/files")
async def list_files(path: str, request: Request):
    """
    文件列表查询接口 (File Explorer)。

    目标：
    1. 列出指定目录下的所有生成文件。
    2. 提供文件元数据（大小、修改时间、下载所需路径）。
    3. 严格的安全检查，防止路径遍历攻击。

    Args:
        path (str): 目标目录的绝对路径 (必须在 output 目录下)。
    """

    try:
        # 和下载接口保持同一条安全边界：前端只能查看 output 目录内部内容
        abs_path = Path(path).resolve()
        output_abs = output_dir.resolve()

        if not _owns(abs_path, output_abs, request):
            if VALID_TOKENS or accounts.enabled:
                return JSONResponse({"error": "禁止访问"}, status_code=403)
            print(f"[ERROR] 拒绝访问: {abs_path} 不在 {output_abs} 目录下")
            return {"error": "拒绝访问: 只能访问输出目录下的文件"}

    except Exception as e:
        print(f"[ERROR] 路径解析失败: {e}")
        return {"error": f"路径无效: {e}"}

    if not abs_path.exists():
        return {"error": "目录不存在"}

    files = []
    try:
        # 递归返回文件元数据，前端据此渲染文件列表并发起下载请求
        for file_path in abs_path.rglob("*"):
            if file_path.is_file() and _owns(file_path.resolve(), output_abs, request):
                stat = file_path.stat()
                files.append(
                    {
                        "name": file_path.name,
                        "type": "file",
                        "path": str(file_path),
                        "size": stat.st_size,
                        "mtime": stat.st_mtime,
                    }
                )

    except Exception as e:
        print(f"[ERROR] 遍历文件失败: {e}")
        return {"error": str(e)}

    # 最新生成的文件排在前面，方便用户优先看到本次任务产物
    files.sort(key=lambda x: x.get("mtime", 0), reverse=True)
    print(f"[DEBUG] 找到 {len(files)} 个文件")
    return {"files": files}


# ---------------------------------------------------------------------------
# 知识库管理端点（/api/kb/*）：文档上传、重建触发与进度查询
#
# 设计要点（对应 docs/kb-upload-design.md）：
# - 上传只落盘 + 预检，不触发重建：把重建成本从"下一次倒霉的查询"收回到
#   显式的管理动作，旧索引在重建完成前继续服务，检索不中断；
# - 重建跑在后台线程，进度通过 GET /api/kb/rebuild/status 轮询（2s 间隔）；
# - 写端点的权限红线：KB_UPLOAD_REQUIRE_AUTH=true 且 APP_AUTH_TOKEN 未配置
#   时直接 503，杜绝无鉴权的公开写接口。
# ---------------------------------------------------------------------------


def _kb_access_guard(request: Request) -> None:
    """
    KB 全端点管理员专属（RBAC）：助理账号访问/读取/操作知识库一律 403

    设计要求"助理账号禁止访问、读取、编辑、删除或以其他方式处理知识库"，
    因此不只写端点受限，GET 类端点同样拦截。
    """
    if _request_role(request) != ROLE_ADMIN:
        raise HTTPException(
            status_code=403,
            detail="无权限：知识库管理仅限管理员账号（admin）使用，如需操作请联系管理员",
        )


def _kb_write_guard() -> None:
    """KB 写端点权限红线：要求接口鉴权已启用，否则拒绝服务"""
    if KB_UPLOAD_REQUIRE_AUTH and not (VALID_TOKENS or accounts.enabled):
        raise HTTPException(
            status_code=503,
            detail=(
                "知识库写操作已禁用：请先配置管理员令牌启用接口鉴权"
                "（如确需本机免 token 调试，可设 KB_UPLOAD_REQUIRE_AUTH=0）"
            ),
        )


def _kb_iter_documents() -> List[Path]:
    """遍历知识库目录中的可索引文档（与 build_chunks/_fingerprint 同一过滤规则）"""
    root = local_kb.KB_ROOT
    if not root.exists():
        return []
    result: List[Path] = []
    for path in sorted(root.rglob("*")):
        if not path.is_file() or path.suffix.lower() not in local_kb.SUPPORTED_SUFFIXES:
            continue
        if local_kb.INDEX_DIR in path.parents or path.name.startswith("."):
            continue
        result.append(path)
    return result


def _kb_category_of(path: Path) -> str:
    """文档所属分类：一级子目录名；直接放在 KB_ROOT 下记为「未分类」"""
    root = local_kb.KB_ROOT
    if path.parent == root:
        return "未分类"
    return path.relative_to(root).parts[0]


def _kb_parse_precheck(path: Path, suffix: str) -> str:
    """
    解析预检：试解析上传文档，失败或全文少于 10 字时返回拒绝原因

    扫描件 PDF、空文档在这里被拦下，避免入库后既占指纹又检索不到内容。
    """
    try:
        pages = local_kb.read_document(path)
    except Exception as exc:
        return f"解析失败：{exc}"
    total_chars = sum(len(text.strip()) for _, text in pages)
    if total_chars < 10:
        if suffix == ".pdf":
            return "PDF 无可提取文本，可能是扫描件，无法参与知识库检索"
        return "文档内容为空或过少（少于 10 字）"
    return ""


@app.get("/api/kb/categories")
async def kb_categories(request: Request):
    """分类列表 + 各分类文档数（直接扫描目录，不依赖索引是否新鲜）"""
    _kb_access_guard(request)
    counter: dict[str, int] = {}
    for path in _kb_iter_documents():
        category = _kb_category_of(path)
        counter[category] = counter.get(category, 0) + 1
    return {
        "categories": [
            {"name": name, "docs": count} for name, count in sorted(counter.items())
        ]
    }


@app.get("/api/kb/documents")
async def kb_documents(request: Request):
    """已入库文档清单；indexed 标记该文档是否包含在最近一次索引中"""
    _kb_access_guard(request)
    indexed_sources: set[tuple[str, str]] = set()
    try:
        vectors, chunks = local_kb.load_index()
        if vectors is not None:
            indexed_sources = {(c.category, c.source) for c in chunks}
    except Exception:
        pass  # 索引缺失/过期时全部标记为未索引，不影响清单展示

    docs = []
    for path in _kb_iter_documents():
        stat = path.stat()
        docs.append(
            {
                "name": path.name,
                "category": _kb_category_of(path),
                "size": stat.st_size,
                "mtime": stat.st_mtime,
                "indexed": (_kb_category_of(path), path.name) in indexed_sources,
            }
        )
    return {
        "documents": docs,
        "write_enabled": bool(VALID_TOKENS or accounts.enabled)
        or not KB_UPLOAD_REQUIRE_AUTH,
        "max_file_bytes": KB_UPLOAD_MAX_SIZE,
    }


@app.post("/api/kb/documents")
async def kb_upload_documents(
    request: Request,
    files: List[UploadFile] = File(...),
    category: str = Form("未分类"),
    overwrite: bool = Form(False),
):
    """
    上传文档到知识库（multipart）

    全过校验才 os.replace 成正式文件，拒绝的文件不参与索引。
    """
    _kb_access_guard(request)
    _kb_write_guard()

    category = (category or "").strip()
    if not _KB_CATEGORY_PATTERN.match(category):
        raise UploadError(
            "分类名非法：仅允许中英文、数字、下划线、连字符，长度 1-40",
            code=INVALID_PARAM,
        )
    target_dir = local_kb.KB_ROOT / category
    target_dir.mkdir(parents=True, exist_ok=True)
    if not target_dir.resolve().is_relative_to(local_kb.KB_ROOT.resolve()):
        raise UploadError("分类目录越界", code=INVALID_PARAM)

    accepted: List[str] = []
    rejected: List[dict] = []
    for file in files:
        safe_name = _safe_upload_name(file.filename)
        if not safe_name:
            rejected.append({"name": file.filename or "", "reason": "非法文件名"})
            continue

        suffix = Path(safe_name).suffix.lower()
        if suffix not in local_kb.SUPPORTED_SUFFIXES:
            rejected.append(
                {
                    "name": safe_name,
                    "reason": (
                        f"不支持的格式 {suffix or '（无后缀）'}，仅支持 "
                        + "、".join(sorted(local_kb.SUPPORTED_SUFFIXES))
                    ),
                }
            )
            continue

        final_path = target_dir / safe_name
        if not final_path.resolve().is_relative_to(target_dir.resolve()):
            rejected.append({"name": safe_name, "reason": "落盘路径越界"})
            continue

        # 先写临时文件（"." 开头，不参与指纹与索引），校验全过再转正
        tmp_path = target_dir / f".tmp_{uuid.uuid4().hex}{suffix}"
        try:
            size = await _save_uploaded_file(file, tmp_path, KB_UPLOAD_MAX_SIZE)
        except UploadError as exc:
            rejected.append({"name": safe_name, "reason": exc.message})
            continue

        if final_path.exists() and not overwrite:
            tmp_path.unlink(missing_ok=True)
            same_size = final_path.stat().st_size == size
            label = "同名同大小" if same_size else "同名"
            rejected.append(
                {
                    "name": safe_name,
                    "reason": f"{label}的文档已存在，如需替换请勾选覆盖。",
                }
            )
            continue

        reason = _kb_parse_precheck(tmp_path, suffix)
        if reason:
            tmp_path.unlink(missing_ok=True)
            rejected.append({"name": safe_name, "reason": reason})
            continue

        os.replace(tmp_path, final_path)
        accepted.append(safe_name)
        logger.info(f"知识库文档入库 category={category} name={safe_name} size={size}")

    return {
        "accepted": accepted,
        "rejected": rejected,
        "rebuild_required": bool(accepted),
    }


def _run_kb_rebuild() -> None:
    """后台线程体：执行重建并记录日志；状态与错误已写入状态机"""
    try:
        stats = local_kb.rebuild_index(nonblocking=True)
        logger.info(f"知识库索引重建完成: {stats}")
    except local_kb.RebuildInProgressError as exc:
        logger.warning(f"知识库重建跳过（已有重建在执行）：{exc}")
    except Exception as exc:
        # 状态机已在 rebuild_index 内部置为 failed + last_error，这里只记日志
        logger.exception(f"知识库索引重建失败: {exc}")


@app.post("/api/kb/rebuild")
async def kb_rebuild(request: Request):
    """
    触发后台重建索引

    已有重建在执行时返回 409（幂等：失败后重新触发即可重试）。
    重建与 _ensure_index 的自动重建共用 local_kb 的全局互斥锁，不会双跑。
    """
    _kb_access_guard(request)
    _kb_write_guard()
    if local_kb.rebuild_running():
        raise HTTPException(status_code=409, detail="知识库索引正在重建中，请稍后再试")

    thread = threading.Thread(target=_run_kb_rebuild, daemon=True, name="kb-rebuild")
    thread.start()
    return {"status": "building"}


@app.get("/api/kb/rebuild/status")
async def kb_rebuild_status(request: Request):
    """
    重建进度查询（前端 building 期间每 2s 轮询）

    返回状态机快照：status/progress/stage/docs/chunks/last_error。
    """
    _kb_access_guard(request)
    return local_kb.rebuild_status()


@app.websocket("/ws/{thread_id}")
async def websocket_endpoint(websocket: WebSocket, thread_id: str):
    """
    WebSocket 实时通讯核心接口 (Real-time Communication)。

    连接建立后，ConnectionManager 会用 thread_id 保存 WebSocket。monitor 后续
    发送事件时只需要按 thread_id 查找连接，就能把进度推给对应页面。循环中的
    receive_text 用于接收前端心跳，避免连接空闲断开。

    鉴权（P0-3 / RBAC）：鉴权启用后，前端需在连接 URL 上携带 ?token=<token>，
    管理员与助理账号的 token 均可建立连接（任务事件流对两类账号都必需）。
    """
    origin = websocket.headers.get("origin")
    if origin and origin not in CORS_ALLOW_ORIGINS and "*" not in CORS_ALLOW_ORIGINS:
        await websocket.close(code=1008, reason="来源未获授权")
        return
    # 鉴权失败在握手阶段即拒绝，不进入事件循环
    token = websocket.query_params.get("token", "")
    if token not in VALID_TOKENS:
        token = ""
    protocols = websocket.scope.get("subprotocols", [])
    if protocols and protocols[0].startswith("auth."):
        try:
            token = base64.urlsafe_b64decode(protocols[0][5:] + "===").decode()
        except ValueError:
            token = ""
    resolved = await principal(token) if accounts.enabled or VALID_TOKENS else None
    if (accounts.enabled or VALID_TOKENS) and not resolved:
        await websocket.close(code=1008, reason="未授权：token 缺失或错误")
        return

    # thread_id 与 /api/task 保持同一条白名单（P0-1）
    if not _valid_thread_id(thread_id):
        await websocket.close(code=1008, reason="thread_id 非法")
        return

    # 连接建立后立即按 thread_id 注册，monitor 后续才能把事件定向推给当前页面
    thread_id = (resolved[1] if resolved else "") + thread_id
    await manager.connect(websocket, thread_id)

    try:
        while True:
            # 前端通常发送 ping 心跳；服务端回复 pong，顺便维持连接活跃
            if resolved and resolved[2]:
                try:
                    data = await asyncio.wait_for(websocket.receive_text(), timeout=15)
                except asyncio.TimeoutError:
                    data = None
                if await principal(token) != resolved:
                    manager.disconnect(websocket, thread_id)
                    await websocket.close(code=1008)
                    return
                if data is None:
                    continue
            else:
                data = await websocket.receive_text()
            await websocket.send_json(
                {"type": "pong", "message": f"服务端已收到: {data}"}
            )

    except WebSocketDisconnect:
        # 只移除当前 WebSocket 实例，避免旧连接断开时误删同 thread_id 的新连接
        manager.disconnect(websocket, thread_id)
        print(f"[WebSocket] 客户端已断开: {thread_id}")

    except Exception as e:
        print(f"[WebSocket] 连接异常: {e}")
        manager.disconnect(websocket, thread_id)


if __name__ == "__main__":
    uvicorn.run("api.server:app", host="0.0.0.0", port=8000, reload=True)
