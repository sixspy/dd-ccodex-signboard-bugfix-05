"""BUGFIX-05 中件（乙路径红灯）：求值仍按过期覆盖吐强制清单（假绿）。

红：过期 active 覆盖让 /api/evaluate/screen 回 source=override 强制空屏，
掩盖了其下正常的正式发布。
绿：求值正式拒认过期覆盖（同事务熄火或互斥失败只痕），回落到正式发布；
拒认须在审计留痕；未到期覆盖仍然优先。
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


def _audit_matches(audit_rows, action_prefix, oid):
    for a in audit_rows:
        if not a["action"].startswith(action_prefix):
            continue
        try:
            payload = json.loads(a["payload"])
        except (TypeError, json.JSONDecodeError):
            continue
        # 胜方痕按 id；败方只痕记事件，过期 id 在 expired_ids 内
        if payload.get("id") == oid or oid in payload.get("expired_ids", []):
            return True
    return False


def _seed_override(screen_code: str, expires_offset: float, effect: str = "force_blank") -> int:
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
                effect,
                None,
                None,
                "BUGFIX-05 夹具",
                1,
                1,
                now + expires_offset,
                now - 7200,
                "admin",
            ),
        )
        oid = cur.lastrowid
        conn.commit()
    return oid


def test_evaluate_rejects_expired_override_instead_of_force_list(client):
    h = _login(client)
    # scr_lobby_main 有已发布正式清单（pl_lobby_day + win_workday）
    oid = _seed_override("scr_lobby_main", expires_offset=-3600)

    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": 1, "now_hm": "10:00", "weekday": "1"},
    )
    assert ev.status_code == 200, ev.text
    data = ev.json()
    assert data["source"] != "override", (
        "红：过期覆盖仍被求值认作强制清单，假绿；绿：须正式拒认并回落正式发布"
    )
    assert data["source"] == "publication"
    assert data["play"] is not None

    # 拒认/熄火须记痕：审计里能找到该覆盖的过期处理记录
    audit = client.get("/api/audit/recent?limit=200", headers=h).json()["items"]
    assert _audit_matches(audit, "override.expire", oid), "过期覆盖被求值拒认却无审计痕迹"

    # 再次求值保持稳定：不再吐出 override，且不重复制造噪声痕迹
    ev2 = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": 1, "now_hm": "10:00", "weekday": "1"},
    )
    assert ev2.json()["source"] == "publication"


def test_evaluate_when_lock_lost_only_traces_and_formal_row_untouched(client):
    """互斥分支：熄火锁被他人持有时，求值拒认只痕，正式区零改由锁方负责。"""
    h = _login(client, "writer", "writer123")
    admin_h = _login(client, "admin", "admin123")
    oid = _seed_override("scr_lobby_main", expires_offset=-600)
    # 第三方先占住该屏覆盖熄火锁（不同持锁人，writer 必争失败）
    lock = client.post(
        "/api/locks/acquire",
        headers=admin_h,
        json={"lock_key": "override:1", "ttl_sec": 30},
    )
    assert lock.status_code == 200

    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": 1, "now_hm": "10:00", "weekday": "1"},
    )
    assert ev.status_code == 200
    assert ev.json()["source"] == "publication"

    with connect() as conn:
        got = conn.execute("SELECT active FROM overrides WHERE id=?", (oid,)).fetchone()
    assert got["active"] == 1, "败方不得做正式 active 零改"

    audit = client.get("/api/audit/recent?limit=200", headers=h).json()["items"]
    assert _audit_matches(audit, "override.expire_loser", oid), "败方须只痕：留下 override.expire_loser 审计"
    client.post("/api/locks/release", headers=admin_h, json={"lock_key": "override:1"})


def test_unexpired_override_still_takes_priority(client):
    """联检边界：未到期覆盖仍然优先于正式发布。"""
    h = _login(client)
    _seed_override("scr_lobby_main", expires_offset=3600)
    ev = client.post(
        "/api/evaluate/screen",
        headers=h,
        json={"screen_id": 1, "now_hm": "10:00", "weekday": "1"},
    )
    assert ev.status_code == 200
    data = ev.json()
    assert data["source"] == "override"
    assert data["play"] is None  # force_blank
