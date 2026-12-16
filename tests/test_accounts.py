"""Offline checks plus opt-in MySQL integration using disposable accounts."""

import os
import secrets

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from app.api import accounts, server


def test_password_hash():
    value = secrets.token_urlsafe(18)
    saved = accounts.checked(value)
    assert value not in saved and accounts.matches(value, saved)
    assert not accounts.matches(value + "x", saved)
    assert accounts.checked(value) != saved
    with pytest.raises(HTTPException):
        accounts.checked("too short")


def test_account_principal(monkeypatch):
    monkeypatch.setattr(accounts, "enabled", True)
    monkeypatch.setattr(
        accounts,
        "identity",
        lambda t: (
            {"id": 1, "role": "assistant", "scope": "own", "username": "member"}
            if t == "valid"
            else None
        ),
    )
    client = TestClient(server.app)
    assert client.get("/api/auth/whoami").status_code == 401
    client.headers["Authorization"] = "Bearer valid"
    assert client.get("/api/auth/whoami").json()["username"] == "member"
    assert client.get("/api/kb/documents").status_code == 403
    assert client.get("/api/files?path=outside").status_code == 403


@pytest.mark.skipif(
    os.getenv("TEST_ACCOUNT_MYSQL") != "1", reason="requires local account schema"
)
def test_account_mysql(monkeypatch, tmp_path):
    from fastapi import FastAPI

    monkeypatch.setattr(accounts, "enabled", True)
    monkeypatch.setattr(server, "output_dir", tmp_path)
    app = FastAPI()
    app.middleware("http")(server.auth_middleware)
    app.include_router(accounts.router)
    app.get("/api/kb/documents")(server.kb_documents)
    app.get("/api/download")(server.download_file)
    admin, member = TestClient(app), TestClient(app)
    names = ["test_" + secrets.token_hex(8) for _ in range(2)]
    pwd = secrets.token_urlsafe(18)

    def sign(client, name, password=pwd):
        r = client.post(
            "/api/auth/login", json={"username": name, "password": password}
        )
        if r.is_success:
            client.headers["Authorization"] = "Bearer " + r.json()["token"]
        return r.status_code

    scopes = []
    try:
        with accounts.db() as c:
            aid = accounts.create_user(
                c, accounts.NewUser(username=names[0], password=pwd, role="admin")
            )["id"]
        assert sign(admin, names[0]) == 200
        assert (
            admin.patch(f"/api/users/{aid}", json={"active": False}).status_code == 400
        )
        create = {"username": names[1], "password": pwd}
        uid = admin.post("/api/users", json=create).json()["id"]
        assert admin.post("/api/users", json=create).status_code == 409
        assert sign(member, names[1]) == 200
        assert member.get("/api/users").status_code == 403
        assert member.post("/api/users", json=create).status_code == 403
        assert member.get("/api/kb/documents").status_code == 403
        for client in (admin, member):
            scopes.append(
                accounts.identity(client.headers["Authorization"][7:])["scope"]
            )
        folder = tmp_path / ("session_" + scopes[0] + "_same")
        folder.mkdir()
        (folder / "report.txt").write_text("private")
        path = {"path": str(folder / "report.txt")}
        assert admin.get("/api/download", params=path).text == "private"
        assert member.get("/api/download", params=path).status_code == 403
        record = dict(
            threadId="same",
            query="我的记录",
            resultPreview="",
            sessionPath="",
            status="success",
            updatedAt="2026-01-01",
            favorite=True,
        )
        assert member.put("/api/history", json=record).is_success
        assert admin.get("/api/history").json() == []
        assert admin.delete("/api/history/same").is_success
        assert member.post("/api/auth/logout").is_success
        assert member.get("/api/history").status_code == 401
        assert sign(member, names[1]) == 200
        assert member.get("/api/history").json() == [record]
        assert admin.patch(f"/api/users/{uid}", json={"active": False}).is_success
        assert member.get("/api/history").status_code == 401
        assert sign(member, names[1]) == 401
        assert admin.patch(
            f"/api/users/{uid}", json={"active": True, "role": "admin"}
        ).is_success
        assert sign(member, names[1]) == 200
        assert member.get("/api/users").is_success
        assert member.get("/api/history").json() == []
        for _ in range(5):
            assert sign(member, names[1], "invalid") == 401
        assert sign(member, names[1]) == 429
    finally:
        with accounts.db() as c:
            for scope in scopes:
                c.execute("DELETE FROM history WHERE scope=%s", (scope,))
            c.execute("DELETE FROM users WHERE username IN (%s,%s)", tuple(names))
