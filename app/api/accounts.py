"""MySQL accounts. Only opaque session digests and salted password hashes persist."""

import hashlib
import hmac
import os
import re
import secrets
import threading
from contextlib import contextmanager
from typing import Literal

import mysql.connector as mysql
from dotenv import load_dotenv
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field

load_dotenv()
router = APIRouter(prefix="/api")
mode = os.getenv("ACCOUNT_AUTH", "0").strip()
if mode not in {"0", "1"}:
    raise RuntimeError("ACCOUNT_AUTH 仅支持 0 或 1")
enabled = mode == "1"
hash_slots = threading.BoundedSemaphore(3)
Role = Literal["admin", "assistant"]


@contextmanager
def db():
    with mysql.connect(
        host=os.getenv("AUTH_DB_HOST", os.getenv("MYSQL_HOST", "localhost")),
        port=int(os.getenv("AUTH_DB_PORT", os.getenv("MYSQL_PORT", "3306"))),
        database=os.getenv("AUTH_DB_NAME", "deepsearch_accounts"),
        user=os.environ["AUTH_DB_USER"],
        password=os.environ["AUTH_DB_PASSWORD"],
        connection_timeout=4,
        read_timeout=10,
        charset="utf8mb4",
    ) as conn:
        with conn.cursor(dictionary=True, buffered=True) as cur:
            yield cur
            conn.commit()


def digest(token):
    return hashlib.sha256(token.encode()).hexdigest()


def encode(password, salt=None):
    salt = salt or secrets.token_hex(16)
    with hash_slots:
        key = hashlib.scrypt(
            password.encode(),
            salt=bytes.fromhex(salt),
            n=32768,
            r=8,
            p=3,
            maxmem=67108864,
        )
    return salt + "$" + key.hex()


def matches(password, stored):
    return hmac.compare_digest(encode(password, stored.split("$")[0]), stored)


def identity(token):
    if not token.startswith("ds_") or len(token) != 46:
        return None
    with db() as c:
        c.execute(
            """SELECT u.id,u.username,u.role,u.scope FROM sessions s
        JOIN users u ON u.id=s.user_id
        WHERE s.digest=%s AND s.expires>UTC_TIMESTAMP() AND u.active=1""",
            (digest(token),),
        )
        return c.fetchone()


def account(request, admin=False):
    user = getattr(request.state, "user", None)
    if not user or (admin and user["role"] != "admin"):
        raise HTTPException(403, "请使用管理员账号登录" if admin else "需要用户名登录")
    return user["id"]


class Credentials(BaseModel):
    username: str = Field(max_length=40)
    password: str = Field(max_length=128)


class NewUser(Credentials):
    role: Role = "assistant"


class Change(BaseModel):
    password: str = Field(max_length=128)
    new_password: str = Field(max_length=128)


class Update(BaseModel):
    role: Role | None = None
    active: bool | None = None
    password: str | None = Field(None, max_length=128)


def checked(password):
    if len(password.strip()) < 12:
        raise HTTPException(400, "密码至少需要 12 个字符")
    return encode(password)


def create_user(c, data):
    name = data.username.strip().lower()
    if not re.fullmatch(r"[a-z0-9][a-z0-9._-]{2,31}", name):
        raise HTTPException(
            400, "用户名需为 3–32 位字母、数字、点、下划线或短横线，首位为字母或数字"
        )
    try:
        c.execute(
            "INSERT INTO users(username,password_hash,role,scope) VALUES(%s,%s,%s,%s)",
            (name, checked(data.password), data.role, secrets.token_hex(12)),
        )
    except mysql.IntegrityError:
        raise HTTPException(409, "用户名已存在") from None
    return {"id": c.lastrowid}


@router.post("/auth/login")
def login(data: Credentials):
    name = data.username.strip().lower()
    with db() as c:
        c.execute("SELECT * FROM users WHERE username=%s FOR UPDATE", (name,))
        user = c.fetchone()
        if user and user["locked"]:
            c.execute(
                "SELECT locked>UTC_TIMESTAMP() AS waiting FROM users WHERE id=%s",
                (user["id"],),
            )
            if c.fetchone()["waiting"]:
                raise HTTPException(429, "尝试次数过多，请稍后再试")
        valid = matches(
            data.password, user["password_hash"] if user else "0" * 32 + "$" + "0" * 128
        )
        if not user or not valid or not user["active"]:
            if user:
                c.execute(
                    """UPDATE users SET locked=
                IF(failures>=4,UTC_TIMESTAMP()+INTERVAL 5 MINUTE,NULL),
                failures=MOD(failures+1,5) WHERE id=%s""",
                    (user["id"],),
                )
            return JSONResponse({"detail": "用户名或密码错误，或账号已停用"}, 401)
        token = "ds_" + secrets.token_urlsafe(32)
        c.execute("UPDATE users SET failures=0,locked=NULL WHERE id=%s", (user["id"],))
        c.execute("DELETE FROM sessions WHERE expires<=UTC_TIMESTAMP()")
        c.execute(
            "INSERT INTO sessions VALUES(%s,%s,UTC_TIMESTAMP()+INTERVAL 12 HOUR)",
            (digest(token), user["id"]),
        )
        return JSONResponse({"token": token}, headers={"Cache-Control": "no-store"})


@router.post("/auth/logout")
def logout(request: Request):
    account(request)
    with db() as c:
        c.execute(
            "DELETE FROM sessions WHERE digest=%s",
            (digest(request.headers["authorization"][7:]),),
        )
    return {"ok": True}


@router.post("/auth/password")
def change_password(request: Request, data: Change):
    uid = account(request)
    with db() as c:
        c.execute("SELECT password_hash FROM users WHERE id=%s FOR UPDATE", (uid,))
        if not matches(data.password, c.fetchone()["password_hash"]):
            raise HTTPException(400, "当前密码不正确")
        if data.password == data.new_password:
            raise HTTPException(400, "新密码须与当前密码不同")
        c.execute(
            "UPDATE users SET password_hash=%s WHERE id=%s",
            (checked(data.new_password), uid),
        )
        c.execute("DELETE FROM sessions WHERE user_id=%s", (uid,))
    return {"ok": True}


@router.get("/users")
def users(request: Request):
    account(request, True)
    with db() as c:
        c.execute("SELECT id,username,role,active FROM users ORDER BY id")
        return c.fetchall()


@router.post("/users")
def add(request: Request, data: NewUser):
    account(request, True)
    with db() as c:
        return create_user(c, data)


@router.patch("/users/{uid}")
def edit(request: Request, uid: int, data: Update):
    actor = account(request, True)
    if actor == uid:
        raise HTTPException(400, "不能在管理列表中修改自己的账号")
    password = checked(data.password) if data.password is not None else None
    with db() as c:
        c.execute("SELECT id FROM users WHERE role='admin' AND active=1 FOR UPDATE")
        if actor not in {r["id"] for r in c.fetchall()}:
            raise HTTPException(403, "管理员权限已变更")
        c.execute("SELECT role,scope FROM users WHERE id=%s FOR UPDATE", (uid,))
        row = c.fetchone()
        if not row:
            raise HTTPException(404, "账号不存在")
        # Never resume a privileged agent thread after a role change.
        scope = (
            secrets.token_hex(12)
            if data.role and data.role != row["role"]
            else row["scope"]
        )
        c.execute(
            """UPDATE users SET role=COALESCE(%s,role),active=COALESCE(%s,active),
        password_hash=COALESCE(%s,password_hash),scope=%s,failures=0,locked=NULL
        WHERE id=%s""",
            (data.role, data.active, password, scope, uid),
        )
        c.execute("DELETE FROM sessions WHERE user_id=%s", (uid,))
    return {"ok": True}


class Entry(BaseModel):
    threadId: str = Field(pattern=r"^[a-zA-Z0-9_-]{1,64}$")
    query: str = Field(max_length=10000)
    resultPreview: str = Field(max_length=8100)
    sessionPath: str = Field(max_length=2048)
    status: Literal["running", "success", "failed", "cancelled", "interrupted"]
    updatedAt: str = Field(max_length=40)
    favorite: bool = False


@router.get("/history")
def history(request: Request):
    account(request)
    with db() as c:
        c.execute(
            "SELECT entry FROM history WHERE scope=%s ORDER BY modified DESC LIMIT 50",
            (request.state.user["scope"],),
        )
        return [Entry.model_validate_json(r["entry"]) for r in c.fetchall()]


@router.put("/history")
def save(request: Request, data: Entry):
    account(request)
    scope = request.state.user["scope"]
    payload = data.model_dump_json()
    with db() as c:
        c.execute(
            """INSERT INTO history(scope,thread,entry) VALUES(%s,%s,%s)
        ON DUPLICATE KEY UPDATE entry=%s,modified=UTC_TIMESTAMP(6)""",
            (scope, data.threadId, payload, payload),
        )
        c.execute(
            """DELETE FROM history WHERE scope=%s AND thread NOT IN
        (SELECT thread FROM (SELECT thread FROM history WHERE scope=%s
        ORDER BY modified DESC LIMIT 50) recent)""",
            (scope, scope),
        )
    return {"ok": True}


@router.delete("/history/{thread}")
def remove(request: Request, thread: str):
    account(request)
    with db() as c:
        c.execute(
            "DELETE FROM history WHERE scope=%s AND thread=%s",
            (request.state.user["scope"], thread),
        )
    return {"ok": True}


def check_ready():
    with db() as c:
        c.execute("SELECT id FROM users WHERE active=1 AND role='admin' LIMIT 1")
        if not c.fetchone():
            raise RuntimeError("账号库缺少可用管理员")
