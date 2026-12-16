"""
知识库管理端点（/api/kb/*）与重建锁测试

覆盖 docs/kb-upload-design.md 中 MVP 的核心验收点：
- 写端点权限红线：APP_AUTH_TOKEN 未启用时 503 拒绝
- 上传校验链：分类名白名单 → 后缀 → 重复检测 → 解析预检 → 落盘
- 重建状态机：idle → building → success/failed，进度与 last_error 透传
- 全局重建锁：并发触发不双跑（RebuildInProgressError / 409）
- 原子写：重建成功后无 .tmp 残片；失败时旧索引继续可用

所有用例 mock 掉 EmbeddingClient，不依赖真实 embedding 服务。
"""

import threading
import time

import numpy as np
import pytest
from fastapi.testclient import TestClient

from app.api import server as server_module
from app.knowledge import local_kb

# ---------------------------------------------------------------------------
# 测试替身
# ---------------------------------------------------------------------------


class FakeEmbeddingClient:
    """可编程的假 Embedding 客户端：记录调用次数，可注入故障与延迟"""

    call_count = 0
    fail_after: int | None = None  # 第 N 次调用后抛错（模拟限流/断网）
    delay: float = 0.0  # 每次 embed 的延迟秒数（拉长重建窗口，测并发互斥）
    batch_size = 2

    def __init__(self, *args, **kwargs) -> None:
        FakeEmbeddingClient.call_count += 1

    def validate(self) -> None:
        pass

    def embed(self, texts) -> np.ndarray:
        if FakeEmbeddingClient.fail_after is not None:
            assert FakeEmbeddingClient.call_count <= FakeEmbeddingClient.fail_after, (
                "模拟 embedding 服务故障"
            )
        if FakeEmbeddingClient.delay:
            time.sleep(FakeEmbeddingClient.delay)
        return np.ones((len(list(texts)), 4), dtype="float32")


@pytest.fixture
def kb_client(tmp_path, monkeypatch):
    """
    隔离的 TestClient：

    - updated_dir 指向临时目录；
    - KB_ROOT / INDEX_DIR 指向临时知识库，不污染真实 docs/knowledge_base；
    - 关闭鉴权与写端点红线（由专项用例单独开启）；
    - EmbeddingClient 替换为假实现。
    """
    fake_updated = tmp_path / "updated"
    fake_updated.mkdir()
    monkeypatch.setattr(server_module, "updated_dir", fake_updated)
    monkeypatch.setattr(server_module, "AUTH_TOKEN", "")
    monkeypatch.setattr(server_module, "KB_UPLOAD_REQUIRE_AUTH", False)

    kb_root = tmp_path / "kb_root"
    kb_root.mkdir()
    monkeypatch.setattr(local_kb, "KB_ROOT", kb_root)
    monkeypatch.setattr(local_kb, "INDEX_DIR", kb_root / ".kb_index")

    FakeEmbeddingClient.call_count = 0
    FakeEmbeddingClient.fail_after = None
    FakeEmbeddingClient.delay = 0.0
    monkeypatch.setattr(local_kb, "EmbeddingClient", FakeEmbeddingClient)

    # 重置重建状态机，避免用例间串扰
    monkeypatch.setattr(
        local_kb,
        "_rebuild_state",
        {
            "status": "idle",
            "progress": 0,
            "stage": "",
            "docs": 0,
            "chunks": 0,
            "last_error": "",
            "started_at": 0.0,
            "finished_at": 0.0,
        },
    )
    return TestClient(server_module.app), kb_root


def _make_text_file(root, category: str, name: str, content: str):
    category_dir = root / category
    category_dir.mkdir(parents=True, exist_ok=True)
    path = category_dir / name
    path.write_text(content, encoding="utf-8")
    return path


# ---------------------------------------------------------------------------
# 写端点权限红线
# ---------------------------------------------------------------------------


class TestKbWriteGuard:
    def test_upload_rejected_without_auth_token(self, tmp_path, monkeypatch):
        """KB_UPLOAD_REQUIRE_AUTH=true 且未配置 token 时，上传端点 503"""
        monkeypatch.setattr(server_module, "AUTH_TOKEN", "")
        monkeypatch.setattr(server_module, "KB_UPLOAD_REQUIRE_AUTH", True)
        client = TestClient(server_module.app)
        resp = client.post(
            "/api/kb/documents",
            files={"files": ("a.txt", b"hello world content", "text/plain")},
        )
        assert resp.status_code == 503

    def test_rebuild_rejected_without_auth_token(self, monkeypatch):
        """重建端点同受红线约束"""
        monkeypatch.setattr(server_module, "AUTH_TOKEN", "")
        monkeypatch.setattr(server_module, "KB_UPLOAD_REQUIRE_AUTH", True)
        client = TestClient(server_module.app)
        resp = client.post("/api/kb/rebuild")
        assert resp.status_code == 503

    def test_guard_disabled_allows_upload(self, kb_client):
        """KB_UPLOAD_REQUIRE_AUTH=false（本机调试）时放行"""
        c, _root = kb_client
        resp = c.post(
            "/api/kb/documents",
            files={
                "files": ("a.txt", "这是一段用于测试的正常中文内容" * 2, "text/plain")
            },
            data={"category": "未分类"},
        )
        assert resp.status_code == 200
        assert resp.json()["accepted"] == ["a.txt"]


# ---------------------------------------------------------------------------
# 上传校验链
# ---------------------------------------------------------------------------


class TestKbUploadValidation:
    def test_category_traversal_rejected(self, kb_client):
        """分类名含路径成分必须拒绝（目录穿越防线）"""
        c, root = kb_client
        for evil in ["../escape", "a/b", "..", "a\\b", "."]:
            resp = c.post(
                "/api/kb/documents",
                files={"files": ("a.txt", b"content", "text/plain")},
                data={"category": evil},
            )
            assert resp.status_code == 400, evil
        # 越界目录不应被创建
        assert not (root.parent / "escape").exists()

    def test_unsupported_suffix_rejected(self, kb_client):
        c, root = kb_client
        resp = c.post(
            "/api/kb/documents",
            files={"files": ("virus.exe", b"MZ...", "application/x-msdownload")},
            data={"category": "测试分类"},
        )
        body = resp.json()
        assert resp.status_code == 200
        assert body["accepted"] == []
        assert body["rejected"][0]["name"] == "virus.exe"
        assert "不支持的格式" in body["rejected"][0]["reason"]
        # 被拒文件不应落盘
        assert not list(root.rglob("virus.exe"))

    def test_duplicate_same_name_same_size_rejected(self, kb_client):
        """同名同大小默认拒绝；overwrite=true 时覆盖"""
        c, root = kb_client
        content = "重复上传检测用的内容，长度保持一致。" * 3
        first = c.post(
            "/api/kb/documents",
            files={"files": ("dup.txt", content, "text/plain")},
            data={"category": "测试分类"},
        )
        assert first.json()["accepted"] == ["dup.txt"]

        second = c.post(
            "/api/kb/documents",
            files={"files": ("dup.txt", content, "text/plain")},
            data={"category": "测试分类"},
        )
        assert second.json()["accepted"] == []
        assert "同名同大小" in second.json()["rejected"][0]["reason"]

        third = c.post(
            "/api/kb/documents",
            files={"files": ("dup.txt", content, "text/plain")},
            data={"category": "测试分类", "overwrite": "true"},
        )
        assert third.json()["accepted"] == ["dup.txt"]
        assert (root / "测试分类" / "dup.txt").exists()

    def test_empty_document_rejected_by_precheck(self, kb_client):
        """解析预检：全文少于 10 字拒绝，临时文件不残留"""
        c, root = kb_client
        resp = c.post(
            "/api/kb/documents",
            files={"files": ("empty.txt", b"hi", "text/plain")},
            data={"category": "测试分类"},
        )
        body = resp.json()
        assert body["accepted"] == []
        assert "过少" in body["rejected"][0]["reason"]
        assert not (root / "测试分类" / "empty.txt").exists()
        # .tmp_ 残片也应清理
        assert not list((root / "测试分类").glob(".tmp_*"))

    def test_accepted_file_lands_in_category(self, kb_client):
        """入库文件落在对应分类目录，且不产生临时文件"""
        c, root = kb_client
        content = "这是一段用于验证落盘位置的正常中文内容。" * 2
        resp = c.post(
            "/api/kb/documents",
            files={"files": ("doc.txt", content, "text/plain")},
            data={"category": "金融行业"},
        )
        body = resp.json()
        assert body["accepted"] == ["doc.txt"]
        assert body["rebuild_required"] is True
        assert (root / "金融行业" / "doc.txt").read_text(encoding="utf-8") == content
        assert not list((root / "金融行业").glob(".tmp_*"))


# ---------------------------------------------------------------------------
# 分类与文档清单
# ---------------------------------------------------------------------------


class TestKbListing:
    def test_categories_counts(self, kb_client):
        c, root = kb_client
        _make_text_file(root, "金融行业", "a.txt", "内容" * 20)
        _make_text_file(root, "金融行业", "b.txt", "内容" * 20)
        _make_text_file(root, "电商行业", "c.txt", "内容" * 20)
        resp = c.get("/api/kb/categories")
        cats = {item["name"]: item["docs"] for item in resp.json()["categories"]}
        assert cats == {"金融行业": 2, "电商行业": 1}

    def test_documents_indexed_flag(self, kb_client):
        c, root = kb_client
        _make_text_file(root, "金融行业", "a.txt", "内容" * 20)
        resp = c.get("/api/kb/documents")
        docs = resp.json()["documents"]
        assert len(docs) == 1
        assert docs[0]["name"] == "a.txt"
        assert docs[0]["category"] == "金融行业"
        # 索引缺失时全部标记为未索引
        assert docs[0]["indexed"] is False


# ---------------------------------------------------------------------------
# 重建端点与全局锁
# ---------------------------------------------------------------------------


class TestKbRebuildEndpoint:
    def test_rebuild_accepted(self, kb_client, monkeypatch):
        """空闲时触发返回 building，后台线程被启动"""
        c, _root = kb_client
        calls = []
        monkeypatch.setattr(server_module, "_run_kb_rebuild", lambda: calls.append(1))
        resp = c.post("/api/kb/rebuild")
        assert resp.status_code == 200
        assert resp.json() == {"status": "building"}
        assert len(calls) == 1

    def test_rebuild_conflict_while_running(self, kb_client, monkeypatch):
        """已有重建在执行时返回 409"""
        c, _root = kb_client
        monkeypatch.setattr(local_kb, "rebuild_running", lambda: True)
        resp = c.post("/api/kb/rebuild")
        assert resp.status_code == 409

    def test_rebuild_status_snapshot(self, kb_client):
        c, _root = kb_client
        resp = c.get("/api/kb/rebuild/status")
        body = resp.json()
        for key in ("status", "progress", "stage", "docs", "chunks", "last_error"):
            assert key in body
        assert body["status"] == "idle"


class TestRebuildLock:
    """local_kb 全局重建锁：手动重建与自动重建互斥"""

    def test_nonblocking_rebuild_raises_when_locked(self):
        """锁被占用时 nonblocking 触发立即抛 RebuildInProgressError"""
        with local_kb._rebuild_lock:
            assert local_kb.rebuild_running() is True
            with pytest.raises(local_kb.RebuildInProgressError):
                local_kb.rebuild_index(nonblocking=True)

    def test_lock_released_after_failure(self, tmp_path, monkeypatch):
        """重建失败后锁必须释放，否则后续重建永远 409"""
        kb_root = tmp_path / "kb"
        kb_root.mkdir()
        monkeypatch.setattr(local_kb, "KB_ROOT", kb_root)
        monkeypatch.setattr(local_kb, "INDEX_DIR", kb_root / ".kb_index")
        FakeEmbeddingClient.call_count = 0
        monkeypatch.setattr(local_kb, "EmbeddingClient", FakeEmbeddingClient)

        # 知识库为空 → build_chunks 抛 ValueError → 重建失败
        with pytest.raises(ValueError):
            local_kb.rebuild_index(nonblocking=True)
        assert local_kb.rebuild_running() is False


class TestRebuildStateMachine:
    """重建状态机与原子写（EmbeddingClient 为假实现）"""

    @pytest.fixture
    def populated_kb(self, tmp_path, monkeypatch):
        kb_root = tmp_path / "kb"
        kb_root.mkdir()
        _make_text_file(kb_root, "金融行业", "a.txt", "知识库重建状态机测试内容。" * 20)
        monkeypatch.setattr(local_kb, "KB_ROOT", kb_root)
        monkeypatch.setattr(local_kb, "INDEX_DIR", kb_root / ".kb_index")
        FakeEmbeddingClient.call_count = 0
        FakeEmbeddingClient.fail_after = None
        FakeEmbeddingClient.delay = 0.0
        monkeypatch.setattr(local_kb, "EmbeddingClient", FakeEmbeddingClient)
        return kb_root

    def test_success_updates_state_and_writes_index(self, populated_kb, monkeypatch):
        monkeypatch.setattr(
            local_kb,
            "_rebuild_state",
            {
                "status": "idle",
                "progress": 0,
                "stage": "",
                "docs": 0,
                "chunks": 0,
                "last_error": "",
                "started_at": 0.0,
                "finished_at": 0.0,
            },
        )
        stats = local_kb.rebuild_index(nonblocking=True)
        assert stats["documents"] == 1
        assert stats["chunks"] >= 1

        state = local_kb.rebuild_status()
        assert state["status"] == "success"
        assert state["progress"] == 100
        assert state["docs"] == 1
        assert state["last_error"] == ""

        # 原子写落盘且无 .tmp 残片
        index_dir = populated_kb / ".kb_index"
        assert (index_dir / "vectors.npy").exists()
        assert (index_dir / "meta.json").exists()
        assert not list(index_dir.glob("*.tmp"))

        assert local_kb.index_exists() is True

    def test_second_rebuild_reuses_fresh_index(self, populated_kb, monkeypatch):
        """指纹未变化时再次重建直接复用现成索引（skipped=True），不重复嵌入"""
        local_kb.rebuild_index(nonblocking=True)
        calls_before = FakeEmbeddingClient.call_count
        stats = local_kb.rebuild_index(nonblocking=True)
        assert stats.get("skipped") is True
        assert FakeEmbeddingClient.call_count == calls_before

    def test_failure_keeps_old_index_serving(self, populated_kb, monkeypatch):
        """重建中途 embedding 故障：报错 + last_error，旧索引仍可用"""
        monkeypatch.setattr(
            local_kb,
            "_rebuild_state",
            {
                "status": "idle",
                "progress": 0,
                "stage": "",
                "docs": 0,
                "chunks": 0,
                "last_error": "",
                "started_at": 0.0,
                "finished_at": 0.0,
            },
        )
        local_kb.rebuild_index(nonblocking=True)
        index_dir = populated_kb / ".kb_index"
        meta_before = (index_dir / "meta.json").read_text(encoding="utf-8")

        # 修改文档使指纹过期，再注入 embedding 故障
        _make_text_file(
            populated_kb, "金融行业", "b.txt", "新增文档触发第二次重建。" * 20
        )
        FakeEmbeddingClient.fail_after = 1  # 允许客户端构造，embed 时抛错
        with pytest.raises(AssertionError):
            local_kb.rebuild_index(nonblocking=True)

        state = local_kb.rebuild_status()
        assert state["status"] == "failed"
        assert "embedding" in state["last_error"] or "模拟" in state["last_error"]

        # 旧 meta 未被破坏（原子写保证了旧索引继续服务）
        assert (index_dir / "meta.json").read_text(encoding="utf-8") == meta_before
        assert not list(index_dir.glob("*.tmp"))
        # 锁已释放
        assert local_kb.rebuild_running() is False

    def test_concurrent_rebuild_single_runner(self, populated_kb, monkeypatch):
        """两个线程同时触发重建：只有一次真实构建（锁互斥）"""
        FakeEmbeddingClient.delay = 0.3  # 拉长重建窗口，让第二个线程必然撞锁
        barrier = threading.Barrier(2)
        results: list = []

        def runner():
            barrier.wait()
            try:
                stats = local_kb.rebuild_index(nonblocking=True)
                results.append(("ok", stats.get("skipped", False)))
            except local_kb.RebuildInProgressError:
                results.append(("busy", None))

        threads = [threading.Thread(target=runner) for _ in range(2)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()

        statuses = [r[0] for r in results]
        assert statuses.count("busy") == 1
        assert statuses.count("ok") == 1


def test_cold_fallback_expiry_and_document_change(tmp_path, monkeypatch):
    import requests

    from app.tools import local_kb_tools

    monkeypatch.setattr(local_kb, "KB_ROOT", tmp_path)
    monkeypatch.setattr(local_kb, "INDEX_DIR", tmp_path / ".index")
    monkeypatch.setattr(local_kb, "_fallback", None)
    monkeypatch.setenv("KB_HYBRID", "1")
    monkeypatch.setattr(local_kb.EmbeddingClient, "validate", lambda self: None)
    for number, word in enumerate(["贷款", "电商", "药品"]):
        _make_text_file(tmp_path, "示例", f"{number}.txt", (word + "行业研究。") * 30)
    calls = []

    def outage(self, batch):
        calls.append(1)
        raise requests.HTTPError("private response")

    monkeypatch.setattr(local_kb.EmbeddingClient, "embed", outage)
    for _ in range(2):
        answer = local_kb_tools.ask_knowledge_base.invoke({"question": "贷款"})
        assert "BM25" in answer and "0.txt" in answer
    assert len(calls) == 1
    assert not local_kb.index_exists()
    assert "private response" not in local_kb.rebuild_status()["last_error"]
    fingerprint, deadline, chunks = local_kb._fallback
    local_kb._fallback = (fingerprint, 0, chunks)
    assert local_kb.keyword_snapshot() is None
    local_kb._fallback = (fingerprint, deadline, chunks)
    _make_text_file(tmp_path, "示例", "extra.txt", "新文档" * 50)
    assert local_kb.keyword_snapshot() is None


def test_cross_platform_fingerprint(tmp_path, monkeypatch):
    import hashlib

    monkeypatch.setattr(local_kb, "KB_ROOT", tmp_path)
    path = _make_text_file(tmp_path, "分类", "a.txt", "test")
    suffix = f"|4|{int(path.stat().st_mtime)}"
    for legacy, sep in [(False, "/"), (True, chr(92))]:
        expected = hashlib.sha256(f"分类{sep}a.txt{suffix}".encode()).hexdigest()
        assert local_kb._fingerprint(legacy_windows=legacy) == expected


def test_pdf_page_citations(tmp_path, monkeypatch):
    monkeypatch.setattr(local_kb, "KB_ROOT", tmp_path)
    (tmp_path / "file.pdf").touch()
    first = "First paragraph about sales and revenue."
    second = "Second paragraph with a new policy decision."
    monkeypatch.setattr(local_kb, "_read_pdf", lambda path: [(16, first), (18, second)])
    chunk = local_kb.Chunk(
        text=first + second, source="file.pdf", category="未分类", page=16
    )
    result = local_kb.cited_text(chunk)
    assert "【PDF 第16页】" + first in result
    assert "【PDF 第18页】" + second in result
    chunk.text = "unknown"
    assert "未核实" in local_kb.cited_text(chunk)


def test_same_name_changed_size_requires_overwrite(kb_client):
    client, root = kb_client
    original = "原始资料内容。" * 4
    _make_text_file(root, "测试", "a.txt", original)
    response = client.post(
        "/api/kb/documents",
        files={"files": ("a.txt", "修改后的资料内容。" * 8, "text/plain")},
        data={"category": "测试"},
    )
    assert response.json()["accepted"] == []
    assert "同名" in response.json()["rejected"][0]["reason"]
    assert (root / "测试" / "a.txt").read_text(encoding="utf8") == original


def test_documents_flags_and_scope(kb_client, monkeypatch):
    client, root = kb_client
    monkeypatch.setattr(server_module, "VALID_TOKENS", set())
    monkeypatch.setattr(server_module, "KB_UPLOAD_REQUIRE_AUTH", True)
    for category in ["甲", "乙"]:
        _make_text_file(root, category, "same.txt", "文档内容。" * 10)
    chunk = local_kb.Chunk(text="测试", page=1, source="same.txt", category="甲")
    monkeypatch.setattr(local_kb, "load_index", lambda: (object(), [chunk]))
    data = client.get("/api/kb/documents").json()
    assert data["write_enabled"] is False
    assert data["max_file_bytes"] == server_module.KB_UPLOAD_MAX_SIZE
    assert {d["category"]: d["indexed"] for d in data["documents"]} == {
        "甲": True,
        "乙": False,
    }
    monkeypatch.setattr(local_kb, "load_index", lambda: (None, [chunk]))
    assert not any(
        d["indexed"] for d in client.get("/api/kb/documents").json()["documents"]
    )
