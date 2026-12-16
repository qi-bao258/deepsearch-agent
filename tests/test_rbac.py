"""
双账号角色权限（RBAC）测试

覆盖权限需求：
- admin 账号（ADMIN_TOKEN）：全部操作权限，含知识库管理等敏感操作
- assistant 账号（APP_AUTH_TOKEN）：仅基础研搜检索类任务；
  访问/读取/操作知识库（/api/kb/* 全部端点）一律 403 并返回无权限提示
- 未认证/错 token：401
- 兼容旧部署：仅配置 APP_AUTH_TOKEN 时该账号视为管理员
- 鉴权未启用（本机调试）：视为管理员，KB 写端点另有 503 红线
- WebSocket：管理员与助理 token 均可建立连接，错 token 拒绝

KB 端点行为复用 test_kb_api.py 的隔离思路：KB_ROOT/INDEX_DIR 指向临时目录。
"""

import pytest
from fastapi.testclient import TestClient

from app.api import server as server_module
from app.knowledge import local_kb

ADMIN_TOKEN = "admin-secret-token"
ASSISTANT_TOKEN = "assistant-secret-token"

KB_ENDPOINTS_GET = ["/api/kb/categories", "/api/kb/documents", "/api/kb/rebuild/status"]


@pytest.fixture
def rbac_client(tmp_path, monkeypatch):
    """双 token 鉴权启用 + 隔离知识库目录 + 关闭写端点 503 红线"""
    monkeypatch.setattr(server_module, "AUTH_TOKEN", ASSISTANT_TOKEN)
    monkeypatch.setattr(server_module, "ADMIN_TOKEN", ADMIN_TOKEN)
    monkeypatch.setattr(server_module, "VALID_TOKENS", {ADMIN_TOKEN, ASSISTANT_TOKEN})
    monkeypatch.setattr(server_module, "KB_UPLOAD_REQUIRE_AUTH", False)

    kb_root = tmp_path / "kb_root"
    kb_root.mkdir()
    monkeypatch.setattr(local_kb, "KB_ROOT", kb_root)
    monkeypatch.setattr(local_kb, "INDEX_DIR", kb_root / ".kb_index")
    return TestClient(server_module.app)


def _auth(token: str) -> dict:
    return {"Authorization": f"Bearer {token}"}


async def fake_run(query: str, session_id: str) -> None:
    """run_deep_agent 的可观测假实现，避免真实 LLM 调用"""
    fake_run.executed.append(session_id)


fake_run.executed: list[str] = []


class TestRoleResolution:
    """角色解析与 whoami"""

    def test_admin_whoami(self, rbac_client):
        resp = rbac_client.get("/api/auth/whoami", headers=_auth(ADMIN_TOKEN))
        assert resp.status_code == 200
        assert resp.json() == {"role": "admin", "auth_enabled": True}

    def test_assistant_whoami(self, rbac_client):
        resp = rbac_client.get("/api/auth/whoami", headers=_auth(ASSISTANT_TOKEN))
        assert resp.json()["role"] == "assistant"

    def test_legacy_single_token_is_admin(self, tmp_path, monkeypatch):
        """旧部署兼容：仅配置 APP_AUTH_TOKEN 未配置 ADMIN_TOKEN → 管理员"""
        monkeypatch.setattr(server_module, "AUTH_TOKEN", "legacy-token")
        monkeypatch.setattr(server_module, "ADMIN_TOKEN", "")
        monkeypatch.setattr(server_module, "VALID_TOKENS", {"legacy-token"})
        kb_root = tmp_path / "kb_root"
        kb_root.mkdir()
        monkeypatch.setattr(local_kb, "KB_ROOT", kb_root)
        monkeypatch.setattr(local_kb, "INDEX_DIR", kb_root / ".kb_index")
        client = TestClient(server_module.app)

        resp = client.get("/api/auth/whoami", headers=_auth("legacy-token"))
        assert resp.json()["role"] == "admin"
        # 旧账号可以访问 KB 端点（行为与升级前一致）
        assert (
            client.get("/api/kb/categories", headers=_auth("legacy-token")).status_code
            == 200
        )

    def test_auth_disabled_treated_as_admin(self, tmp_path, monkeypatch):
        """鉴权未启用（本机调试）：视为管理员"""
        monkeypatch.setattr(server_module, "AUTH_TOKEN", "")
        monkeypatch.setattr(server_module, "ADMIN_TOKEN", "")
        monkeypatch.setattr(server_module, "VALID_TOKENS", set())
        client = TestClient(server_module.app)
        resp = client.get("/api/auth/whoami")
        assert resp.json() == {"role": "admin", "auth_enabled": False}


class TestAuthentication:
    """鉴权边界：未认证 / 错 token"""

    def test_missing_token_401(self, rbac_client):
        assert rbac_client.get("/api/auth/whoami").status_code == 401

    def test_wrong_token_401(self, rbac_client):
        resp = rbac_client.get("/api/auth/whoami", headers=_auth("evil-token"))
        assert resp.status_code == 401
        assert resp.json()["code"] == 40100

    def test_cors_preflight_not_blocked_by_auth(self, rbac_client):
        """
        CORS 预检（OPTIONS）必须放行给 CORSMiddleware 应答

        浏览器预检不携带凭据，若被 auth 中间件拦成 401，
        前端所有带 Authorization 头的请求都会被判定为跨域失败。
        """
        resp = rbac_client.options(
            "/api/auth/whoami",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "GET",
                "Access-Control-Request-Headers": "authorization",
            },
        )
        assert resp.status_code == 200
        assert resp.headers["access-control-allow-origin"] == "http://localhost:5173"


class TestAdminPermissions:
    """admin 账号：KB 全端点可用（含敏感写操作）"""

    @pytest.mark.parametrize("path", KB_ENDPOINTS_GET)
    def test_admin_kb_reads_allowed(self, rbac_client, path):
        resp = rbac_client.get(path, headers=_auth(ADMIN_TOKEN))
        assert resp.status_code == 200

    def test_admin_kb_upload_allowed(self, rbac_client):
        resp = rbac_client.post(
            "/api/kb/documents",
            headers=_auth(ADMIN_TOKEN),
            files={"files": ("doc.txt", "管理员上传的正常中文内容" * 2, "text/plain")},
            data={"category": "未分类"},
        )
        assert resp.status_code == 200
        assert resp.json()["accepted"] == ["doc.txt"]

    def test_admin_rebuild_allowed(self, rbac_client, monkeypatch):
        monkeypatch.setattr(server_module, "_run_kb_rebuild", lambda: None)
        resp = rbac_client.post("/api/kb/rebuild", headers=_auth(ADMIN_TOKEN))
        assert resp.status_code == 200
        assert resp.json() == {"status": "building"}

    def test_admin_basic_task_allowed(self, rbac_client, monkeypatch):
        """基础研搜任务对管理员同样可用"""
        fake_run.executed.clear()
        monkeypatch.setattr(server_module, "run_deep_agent", fake_run)
        resp = rbac_client.post(
            "/api/task", headers=_auth(ADMIN_TOKEN), json={"query": "研究一下"}
        )
        assert resp.status_code == 200
        assert fake_run.executed  # 后台任务已启动


class TestAssistantRestrictions:
    """assistant 账号：基础任务可用，KB 全端点 403"""

    def test_assistant_basic_task_allowed(self, rbac_client, monkeypatch):
        """助理账号可以执行基础研搜任务"""
        monkeypatch.setattr(server_module, "run_deep_agent", fake_run)
        resp = rbac_client.post(
            "/api/task", headers=_auth(ASSISTANT_TOKEN), json={"query": "检索行业新闻"}
        )
        assert resp.status_code == 200
        assert resp.json()["status"] == "started"

    def test_assistant_upload_attachments_allowed(
        self, rbac_client, monkeypatch, tmp_path
    ):
        """上传会话附件属于基础研搜能力，对助理账号开放"""
        monkeypatch.setattr(server_module, "updated_dir", tmp_path / "updated")
        resp = rbac_client.post(
            "/api/upload",
            headers=_auth(ASSISTANT_TOKEN),
            files={"files": ("report.txt", "附件内容" * 10, "text/plain")},
            data={"thread_id": "abc123"},
        )
        assert resp.status_code == 200
        assert resp.json()["files"] == ["report.txt"]

    @pytest.mark.parametrize("path", KB_ENDPOINTS_GET)
    def test_assistant_kb_reads_forbidden(self, rbac_client, path):
        """助理账号连 KB 的读取类端点都禁止（设计要求禁止访问与读取）"""
        resp = rbac_client.get(path, headers=_auth(ASSISTANT_TOKEN))
        assert resp.status_code == 403
        assert "无权限" in resp.json()["detail"]

    def test_assistant_kb_upload_forbidden(self, rbac_client):
        resp = rbac_client.post(
            "/api/kb/documents",
            headers=_auth(ASSISTANT_TOKEN),
            files={"files": ("doc.txt", "内容", "text/plain")},
            data={"category": "未分类"},
        )
        assert resp.status_code == 403
        assert "无权限" in resp.json()["detail"]

    def test_assistant_rebuild_forbidden(self, rbac_client):
        resp = rbac_client.post("/api/kb/rebuild", headers=_auth(ASSISTANT_TOKEN))
        assert resp.status_code == 403
        assert "无权限" in resp.json()["detail"]


class TestWebSocketTokens:
    """WS 事件流：双账号均可连接（助理收任务事件必需），错 token 拒绝"""

    def test_admin_ws_connects(self, rbac_client):
        with rbac_client.websocket_connect("/ws/abc123?token=" + ADMIN_TOKEN) as ws:
            ws.send_text("ping")
            assert ws.receive_json()["type"] == "pong"

    def test_assistant_ws_connects(self, rbac_client):
        with rbac_client.websocket_connect("/ws/abc123?token=" + ASSISTANT_TOKEN) as ws:
            ws.send_text("ping")
            assert ws.receive_json()["type"] == "pong"

    def test_wrong_token_ws_rejected(self, rbac_client):
        from starlette.websockets import WebSocketDisconnect

        with pytest.raises(WebSocketDisconnect):
            with rbac_client.websocket_connect("/ws/abc123?token=wrong"):
                pass


def test_scoped_files(rbac_client, tmp_path, monkeypatch):
    from app.api import server

    monkeypatch.setattr(server, "output_dir", tmp_path)
    folder = tmp_path / ("session_" + server._scope(ADMIN_TOKEN) + "same")
    folder.mkdir()
    report = folder / "demo.md"
    report.write_text("demo")
    for endpoint, path in [("files", folder), ("download", report)]:
        url = "/api/" + endpoint
        params = {"path": str(path)}
        assert (
            rbac_client.get(url, params=params, headers=_auth(ADMIN_TOKEN)).status_code
            == 200
        )
        assert (
            rbac_client.get(
                url, params=params, headers=_auth(ASSISTANT_TOKEN)
            ).status_code
            == 403
        )


def test_subprotocol_scope(rbac_client):
    import base64

    from app.api import server

    protocol = "auth." + base64.urlsafe_b64encode(
        ASSISTANT_TOKEN.encode()
    ).decode().rstrip("=")
    with rbac_client.websocket_connect(
        "/ws/same", subprotocols=[protocol, "deepsearch"]
    ) as ws:
        assert ws.accepted_subprotocol == "deepsearch"
        assert (
            server._scope(ASSISTANT_TOKEN) + "same" in server.manager.active_connections
        )
        assert (
            server._scope(ADMIN_TOKEN) + "same" not in server.manager.active_connections
        )


def test_ws_origin(rbac_client):
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect):
        with rbac_client.websocket_connect(
            "/ws/x?token=" + ADMIN_TOKEN, headers={"origin": "https://invalid.example"}
        ):
            pass


def test_attachment_scope(rbac_client, tmp_path, monkeypatch):
    from app.api import server

    monkeypatch.setattr(server, "updated_dir", tmp_path)
    for token, content in [(ADMIN_TOKEN, b"report"), (ASSISTANT_TOKEN, b"summary")]:
        response = rbac_client.post(
            "/api/upload",
            headers=_auth(token),
            data={"thread_id": "shared"},
            files={"files": ("a.txt", content, "text/plain")},
        )
        assert response.status_code == 200
    assert {p.read_bytes() for p in tmp_path.rglob("a.txt")} == {b"report", b"summary"}
