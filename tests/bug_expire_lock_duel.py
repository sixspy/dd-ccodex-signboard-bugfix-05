"""BUGFIX-05 后件（并发红灯）：覆盖过期熄火互斥 duel_ovr_expire_pack。

红：两路并发抢同一屏的「覆盖过期熄火」，无锁时双方都判自己成功（双成），
正式区被重复熄火、重复记痕。
绿：互斥串行——胜方落库（active=0 + 同事务历史/审计），败方零正式改只痕
（override.expire_loser）；每轮恰一胜一负。争用口径与甲乙正确性拆开。

压测命令：
    python tests/bug_expire_lock_duel.py            # 直接跑 duel_ovr_expire_pack
    python -m pytest tests/bug_expire_lock_duel.py  # pytest 形态
"""
from __future__ import annotations

import os
import sys
import threading
import time
import uuid
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parents[1]
os.environ.setdefault("PYTHONPATH", str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "backend"))

from db import connect, init_db  # noqa: E402
from app import app  # noqa: E402

DUEL_PACK = "duel_ovr_expire_pack"
ROUNDS = 5


@pytest.fixture(autouse=True)
def _fresh_db(tmp_path, monkeypatch):
    db = tmp_path / "app.db"
    monkeypatch.setattr("db.DB_PATH", db)
    monkeypatch.setattr("db.DATA", tmp_path)
    if db.exists():
        db.unlink()
    init_db()
    yield


def _login(client, username="admin", password="admin123"):
    r = client.post("/api/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200
    return {"Authorization": f"Bearer {r.json()['token']}"}


def _seed_expired_active_override(screen_id: int) -> int:
    now = time.time()
    with connect() as conn:
        cur = conn.execute(
            """
            INSERT INTO overrides(
                screen_id, effect, playlist_id, asset_id, note,
                official, active, expires_at, created_at, created_by
            ) VALUES(?,?,?,?,?,?,?,?,?,?)
            """,
            (
                screen_id,
                "force_blank",
                None,
                None,
                f"{DUEL_PACK} 夹具：过期仍 active",
                1,
                1,
                now - 1800,
                now - 3600,
                "admin",
            ),
        )
        oid = cur.lastrowid
        conn.commit()
    return oid


def _sweep_once(results: list, barrier: threading.Barrier, screen_id: int) -> None:
    try:
        with TestClient(app) as client:
            h = _login(client)
            barrier.wait()
            # 每路请求独立 holder_hint：同账号两路也是不同持锁人，必须真争锁
            r = client.post(
                "/api/overrides/expire_sweep",
                headers=h,
                json={"screen_id": screen_id, "holder_hint": uuid.uuid4().hex},
            )
            results.append((r.status_code, r.json() if r.headers.get("content-type", "").startswith("application/json") else r.text))
    except Exception as exc:  # 线程内异常回传，主线程统一断言
        results.append(("exc", repr(exc)))


def duel_ovr_expire_pack() -> None:
    """五路轮询，每轮两路并发抢熄火；验收每轮恰一胜一败、无双成。"""
    with connect() as conn:
        screen_id = conn.execute(
            "SELECT id FROM screens WHERE code='scr_lobby_main'"
        ).fetchone()["id"]

    for round_no in range(ROUNDS):
        oid = _seed_expired_active_override(screen_id)
        barrier = threading.Barrier(2)
        results: list = []
        t1 = threading.Thread(target=_sweep_once, args=(results, barrier, screen_id))
        t2 = threading.Thread(target=_sweep_once, args=(results, barrier, screen_id))
        t1.start()
        t2.start()
        t1.join()
        t2.join()

        assert len(results) == 2, f"第{round_no}轮：应有两路响应，实际 {results}"
        assert all(code == 200 for code, _ in results), f"第{round_no}轮红：熄火接口缺失或报错 {results}"

        winners = [b for code, b in results if b.get("winner") is True]
        losers = [b for code, b in results if b.get("winner") is False]
        assert len(winners) == 1, f"第{round_no}轮红：无锁双成/零胜，胜方数={len(winners)}，响应={results}"
        assert len(losers) == 1, f"第{round_no}轮：败方数={len(losers)}"
        assert winners[0]["deactivated"] == [oid], "胜方须落库该过期覆盖"
        assert losers[0]["deactivated"] == [], "败方零正式改"

        with connect() as conn:
            active = conn.execute(
                "SELECT active FROM overrides WHERE id=?", (oid,)
            ).fetchone()["active"]
            hist_n = conn.execute(
                "SELECT COUNT(*) c FROM change_history WHERE entity_kind='override' "
                "AND entity_id=? AND action='expire_off'",
                (oid,),
            ).fetchone()["c"]
        assert active == 0, f"第{round_no}轮：胜方落库后 active 须为 0"
        assert hist_n == 1, f"第{round_no}轮：同事务熄火历史须恰一条，实际 {hist_n}"
        # 办完即让锁：write_locks 不得残留该屏的熄火锁（TTL 仅兜底崩溃）
        lock_left = conn.execute(
            "SELECT COUNT(*) c FROM write_locks WHERE lock_key=?",
            (f"override:{screen_id}",),
        ).fetchone()["c"]
        assert lock_left == 0, f"第{round_no}轮：胜方办完须让锁，残留 {lock_left} 条"

    # 全程账实：每个过期覆盖恰一条胜方审计 + 一条败方只痕
    with connect() as conn:
        sweep_n = conn.execute(
            "SELECT COUNT(*) c FROM audit_log WHERE action='override.expire_sweep'"
        ).fetchone()["c"]
        loser_n = conn.execute(
            "SELECT COUNT(*) c FROM audit_log WHERE action='override.expire_loser'"
        ).fetchone()["c"]
    assert sweep_n == ROUNDS, f"胜方审计 {sweep_n} 条，期望 {ROUNDS}"
    assert loser_n == ROUNDS, f"败方只痕 {loser_n} 条，期望 {ROUNDS}"


def test_duel_ovr_expire_pack():
    duel_ovr_expire_pack()


def test_loser_branch_is_deterministic_under_held_lock():
    """确定性补枪：锁被他人持有时，熄火请求必为败方，只痕零改。"""
    with connect() as conn:
        screen_id = conn.execute(
            "SELECT id FROM screens WHERE code='scr_lift_b3'"
        ).fetchone()["id"]
    oid = _seed_expired_active_override(screen_id)

    with TestClient(app) as client:
        admin_h = _login(client, "admin", "admin123")
        writer_h = _login(client, "writer", "writer123")
        # admin 先占住该屏覆盖熄火锁（不同持锁人，writer 必争失败）
        got = client.post(
            "/api/locks/acquire",
            headers=admin_h,
            json={"lock_key": f"override:{screen_id}", "ttl_sec": 30},
        )
        assert got.status_code == 200
        r = client.post(
            "/api/overrides/expire_sweep",
            headers=writer_h,
            json={"screen_id": screen_id},
        )
        assert r.status_code == 200
        body = r.json()
        assert body["winner"] is False
        assert body["deactivated"] == []
        assert oid in body["loser_traces"]

    with connect() as conn:
        active = conn.execute(
            "SELECT active FROM overrides WHERE id=?", (oid,)
        ).fetchone()["active"]
        hist_n = conn.execute(
            "SELECT COUNT(*) c FROM change_history WHERE entity_id=? AND action='expire_off'",
            (oid,),
        ).fetchone()["c"]
        loser_n = conn.execute(
            "SELECT COUNT(*) c FROM audit_log WHERE action='override.expire_loser'"
        ).fetchone()["c"]
    assert active == 1, "败方零正式改：active 不得动"
    assert hist_n == 0, "败方不得写正式变更历史"
    assert loser_n == 1, "败方只痕"


if __name__ == "__main__":
    # 压测命令 duel_ovr_expire_pack：python tests/bug_expire_lock_duel.py
    import tempfile

    _tmp = Path(tempfile.mkdtemp(prefix="sb_duel_"))
    import db as _db

    _db.DB_PATH = _tmp / "app.db"
    _db.DATA = _tmp
    _db.init_db()
    print(f"[duel_ovr_expire_pack] 临时库 {_db.DB_PATH}，{ROUNDS} 轮双路并发熄火")
    duel_ovr_expire_pack()
    print("[duel_ovr_expire_pack] 全部轮次恰一胜一败，胜方落库、败方只痕，验收通过")
    raise SystemExit(0)
