"""
任务接口生命周期与安全校验测试

覆盖上线审计 P0-1 / P0-3 / P1-10 对应的接口行为：
- thread_id 白名单校验（/api/task 与 /api/upload 同一条规则）
- query 长度上限与并发任务上限
- 可选 Bearer Token 鉴权（启用后未带/错带 token 均拒绝）
- 同一会话重复提交时，旧任务先取消再被新任务替换

所有用例 mock 掉 run_deep_agent，不依赖 LLM / Tavily / MySQL。
"""

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.api import server as server_module


@pytest.fixture
def client(tmp_path, monkeypatch):
    """
    构造隔离的 TestClient：

    - updated_dir 指向临时目录，避免污染真实 updated/；
    - 关闭鉴权（AUTH_TOKEN 置空），鉴权行为由专项用例单独开启；
    - run_deep_agent 替换为可观测的假实现，避免真实 LLM 调用。
    """
    fake_updated = tmp_path / "updated"
    fake_updated.mkdir()
    monkeypatch.setattr(server_module, "updated_dir", fake_updated)
    monkeypatch.setattr(server_module, "AUTH_TOKEN", "")

    executed: list[tuple[str, str]] = []

    async def fake_run(query: str, session_id: str) -> None:
        executed.append((query, session_id))
        await asyncio.sleep(0)

    monkeypatch.setattr(server_module, "run_deep_agent", fake_run)
    return TestClient(server_module.app), executed


class TestThreadIdValidation:
    """thread_id 白名单（目录穿越防线）"""

    @pytest.mark.parametrize(
        "evil_thread",
        [
            "../escape",
            "a/../../b",
            "..\\win",
            "x/../y",
            "..",
            "a b",  # 空格
            "a" * 65,  # 超长
            "会话一",  # 非 ASCII
        ],
    )
    def test_task_rejects_malicious_thread_id(self, client, evil_thread):
        """/api/task 必须拒绝含路径成分或超界的 thread_id"""
        c, executed = client
        resp = c.post("/api/task", json={"query": "hello", "thread_id": evil_thread})
        assert resp.status_code == 400
        # 被拒绝的请求不应创建后台任务
        assert executed == []

    def test_task_accepts_valid_thread_id(self, client):
        """合法 thread_id（uuid / 字母数字下划线连字符）正常启动"""
        c, executed = client
        resp = c.post("/api/task", json={"query": "hello", "thread_id": "abc-123_X"})
        assert resp.status_code == 200
        assert resp.json() == {"status": "started", "thread_id": "abc-123_X"}
        assert ("hello", "abc-123_X") in executed

    def test_task_generates_uuid_when_thread_id_missing(self, client):
        """未传 thread_id 时由服务端生成 uuid"""
        c, _ = client
        resp = c.post("/api/task", json={"query": "hello"})
        assert resp.status_code == 200
        thread_id = resp.json()["thread_id"]
        assert server_module._valid_thread_id(thread_id)


class TestQueryValidation:
    """query 校验"""

    def test_rejects_empty_query(self, client):
        c, executed = client
        resp = c.post("/api/task", json={"query": "   "})
        assert resp.status_code == 400
        assert executed == []

    def test_rejects_oversized_query(self, client, monkeypatch):
        c, executed = client
        monkeypatch.setattr(server_module, "MAX_TASK_QUERY_LENGTH", 10)
        resp = c.post("/api/task", json={"query": "x" * 11})
        assert resp.status_code == 400
        assert executed == []


class TestConcurrencyLimit:
    """全局并发上限"""

    def test_rejects_task_over_limit(self, client, monkeypatch):
        """>= 上限的运行中任务时，新任务返回 429"""
        c, executed = client
        monkeypatch.setattr(server_module, "MAX_CONCURRENT_TASKS", 1)

        class FakeRunningTask:
            def done(self) -> bool:
                return False

        server_module.active_tasks["occupied-thread"] = FakeRunningTask()
        try:
            resp = c.post("/api/task", json={"query": "hello"})
            assert resp.status_code == 429
            assert executed == []
        finally:
            server_module.active_tasks.pop("occupied-thread", None)


class TestAuthMiddleware:
    """可选 Bearer Token 鉴权（VALID_TOKENS 是中间件实际读取的派生量，需一并 patch）"""

    def _enable_auth(self, monkeypatch, token: str = "secret-token") -> None:
        monkeypatch.setattr(server_module, "AUTH_TOKEN", token)
        monkeypatch.setattr(server_module, "VALID_TOKENS", {token})

    def test_missing_token_rejected_when_enabled(self, client, monkeypatch):
        c, executed = client
        self._enable_auth(monkeypatch)
        resp = c.post("/api/task", json={"query": "hello"})
        assert resp.status_code == 401
        assert resp.json()["code"] == 40100
        assert executed == []

    def test_wrong_token_rejected(self, client, monkeypatch):
        c, _ = client
        self._enable_auth(monkeypatch)
        resp = c.post(
            "/api/task",
            json={"query": "hello"},
            headers={"Authorization": "Bearer wrong"},
        )
        assert resp.status_code == 401

    def test_correct_token_accepted(self, client, monkeypatch):
        c, executed = client
        self._enable_auth(monkeypatch)
        resp = c.post(
            "/api/task",
            json={"query": "hello"},
            headers={"Authorization": "Bearer secret-token"},
        )
        assert resp.status_code == 200
        scope = server_module._scope("secret-token")
        assert scope and ("hello", scope + resp.json()["thread_id"]) in executed

    def test_health_probe_exempt_from_auth(self, client, monkeypatch):
        """探针不参与鉴权，避免负载均衡误判实例死亡"""
        c, _ = client
        monkeypatch.setattr(server_module, "AUTH_TOKEN", "secret-token")
        assert c.get("/health").status_code == 200


class TestTaskReplacement:
    """同一会话重复提交（P1-10：先等旧任务退出）"""

    @pytest.mark.asyncio
    async def test_retire_old_task_cancels_and_waits(self, monkeypatch):
        """_retire_old_task 取消旧任务并等待其退出"""
        monkeypatch.setattr(server_module, "TASK_REPLACE_WAIT_SECONDS", 0.2)

        started = asyncio.Event()
        cancelled = asyncio.Event()

        async def slow_task() -> None:
            started.set()
            try:
                await asyncio.sleep(30)
            except asyncio.CancelledError:
                cancelled.set()
                raise

        old = asyncio.create_task(slow_task())
        server_module.active_tasks["replace-thread"] = old
        await started.wait()

        await server_module._retire_old_task("replace-thread")
        # 被取消的任务在等待窗口内退出（cancelled 状态由事件循环在任务收尾时置位）
        assert cancelled.is_set()
        # 注意：不要 await 一个已取消的任务——Python 3.11+ 会把 CancelledError
        # 重新抛进等待方，这里用 task.cancelled() 断言收尾状态即可
        for _ in range(10):
            if old.cancelled():
                break
            await asyncio.sleep(0.01)
        assert old.cancelled()

    @pytest.mark.asyncio
    async def test_retire_old_task_times_out_without_raising(self, monkeypatch):
        """旧任务不退出时（阻塞在不可中断调用上）不抛异常，只放行"""
        monkeypatch.setattr(server_module, "TASK_REPLACE_WAIT_SECONDS", 0.1)

        release = asyncio.Event()

        async def stuck_task() -> None:
            try:
                await release.wait()
            except asyncio.CancelledError:
                # 模拟同步阻塞：收到取消但短时间内不退出
                await asyncio.sleep(0.3)

        old = asyncio.create_task(stuck_task())
        await asyncio.sleep(0.05)

        # 不应抛异常
        await server_module._retire_old_task("stuck-thread")
        release.set()
        await old

    @pytest.mark.asyncio
    async def test_retire_missing_task_is_noop(self):
        """thread_id 不存在或已结束时是幂等空操作"""
        await server_module._retire_old_task("never-exists")


class TestCancelEndpoint:
    """取消接口"""

    def test_cancel_unknown_task_returns_404(self, client):
        c, _ = client
        resp = c.post("/api/task/unknown-thread/cancel")
        assert resp.status_code == 404


class TestReadinessReporting:
    """/health/ready 上报配置状态（P0-7）"""

    def test_ready_response_shape(self, client):
        c, _ = client
        resp = c.get("/health/ready")
        assert resp.status_code in (200, 503)
        body = resp.json()
        assert "required_missing" in body
        assert "optional_groups" in body
        # 本地 .env 齐备时应为 ready；缺配置时也能给出结构化缺失清单
        if body["status"] == "ready":
            assert body["required_missing"] == []
