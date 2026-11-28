"""BUGFIX-05 前件（甲路径红灯）：失效时刻已过仍 active 的覆盖。

夹具：直接落库一条 expires_at 早于当前时刻、active=1 的正式覆盖，
复现「过期覆盖未熄火」埋雷。
红：熄火接口不存在（404），覆盖正式仍 active，列表无失效联检标记。
绿：同事务 active=0，变更历史/审计同事务留痕，重复熄火幂等零改。
"""
from __future__ import annotations

import json
import os
import time
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))

from db import connect, init_db  # noqa: E402
from app import app  # noqa: E402


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    monkeypatch.setattr("db.DB_PATH", db)
    monkeypatch.setattr("db.DATA", tmp_path)
    if db.exists():
        db.unlink()
    init_db()
    yield


@pytest.fixture()
def client():
    with TestClient(app) as c:
        yield c


def _login(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _audit_payloads(audit_rows):
    out = []
    for a in audit_rows:
        try:
            out.append(json.loads(a["payload"]))
        except (TypeError, json.JSONDecodeError):
            continue
    return out


def _seed_expired_active_override(screen_code: str = "scr_lobby_main") -> dict:
    """造夹具：失效时刻已过、active 仍为 1 的正式覆盖。"""
    now = time.time()
    with connect() as conn:
        sid = conn.execute(
            "SELECT id FROM screens WHERE code=?", (screen_code,)
        ).fetchone()["id"]
        cur = conn.execute(
            """
            INSERT INTO overrides(
                screen_id, effect, playlist_id, asset_id, note,
                official, active, expires_at, created_at, created_by
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """,
            (
                sid,
                "force_blank",
                None,
                None,
                "BUGFIX-05 夹具：失效时刻已过仍 active",
                1,
                1,
                now - 3600,
                now - 7200,
                "admin",
            ),
        )
        oid = cur.lastrowid
        conn.commit()
    return {"screen_id": sid, "override_id": oid}


def test_expired_override_formally_still_active_is_red(client):
    h = _login(client)
    planted = _seed_expired_active_override()
    oid, sid = planted["override_id"], planted["screen_id"]

    # 联检口径：失效时刻与 active 必须同时呈现，列表须标出已过期
    listing = client.get("/api/overrides", headers=h).json()["items"]
    row = next(o for o in listing if o["id"] == oid)
    assert row["active"] == 1
    assert row["expired"] is True, "红：覆盖列表未联检 expires_at，过期仍显示为生效"

    # 甲路径：过期覆盖须同事务置 active=0
    r = client.post("/api/overrides/expire_sweep", headers=h, json={"screen_id": sid})
    assert r.status_code == 200, r.text
    body = r.json()
    assert oid in body["deactivated"]
    assert body["winner"] is True

    with connect() as conn:
        got = conn.execute("SELECT active, expires_at FROM overrides WHERE id=?", (oid,)).fetchone()
    assert got["active"] == 0, "绿：过期覆盖正式 active 必须落零"
    assert got["expires_at"] is not None

    # 跨表账实：熄火同事务写入变更历史与审计
    history = client.get("/api/history", headers=h).json()["items"]
    hrow = next(x for x in history if x["entity_kind"] == "override" and x["entity_id"] == oid)
    assert hrow["action"] == "expire_off"
    audit = client.get("/api/audit/recent?limit=200", headers=h).json()["items"]
    payloads = _audit_payloads(audit)
    assert any(
        a["action"] == "override.expire_sweep" and p.get("id") == oid
        for a, p in zip(audit, payloads)
    )

    # 幂等：再次熄火零正式改、零重复历史
    again = client.post("/api/overrides/expire_sweep", headers=h, json={"screen_id": sid})
    assert again.status_code == 200
    assert again.json()["deactivated"] == []
    hist_rows = [
        x for x in client.get("/api/history", headers=h).json()["items"]
        if x["entity_kind"] == "override" and x["entity_id"] == oid and x["action"] == "expire_off"
    ]
    assert len(hist_rows) == 1


def test_not_yet_expired_override_must_not_be_deactivated(client):
    """联检边界：未到失效时刻的覆盖不得被误熄火。"""
    h = _login(client)
    now = time.time()
    with connect() as conn:
        sid = conn.execute(
            "SELECT id FROM screens WHERE code='scr_lobby_main'"
        ).fetchone()["id"]
        cur = conn.execute(
            """
            INSERT INTO overrides(
                screen_id, effect, playlist_id, asset_id, note,
                official, active, expires_at, created_at, created_by
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """,
            (sid, "force_blank", None, None, "未到期覆盖", 1, 1, now + 3600, now, "admin"),
        )
        oid = cur.lastrowid
        conn.commit()

    r = client.post("/api/overrides/expire_sweep", headers=h, json={"screen_id": sid})
    assert r.status_code == 200, r.text
    assert r.json()["deactivated"] == []
    with connect() as conn:
        got = conn.execute("SELECT active FROM overrides WHERE id=?", (oid,)).fetchone()
    assert got["active"] == 1
    listing = client.get("/api/overrides", headers=h).json()["items"]
    row = next(o for o in listing if o["id"] == oid)
    assert row["expired"] is False
