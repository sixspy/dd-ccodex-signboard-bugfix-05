"""单屏覆盖。"""
from __future__ import annotations

import sqlite3
import time
import uuid
from fastapi import APIRouter, Header, HTTPException

from audit_svc import audit_with_conn, history_with_conn, write_audit, write_history
from auth import current_user, require_writer
from db import connect, rows_to_list
from locks import acquire, release
from policies import assert_override_payload
from validators import require_effect, require_positive_int

router = APIRouter(prefix="/api/overrides", tags=["overrides"])

SWEEP_TTL_SEC = 60


def try_acquire_sweep_lock(conn, screen_id: int, holder: str, now: float) -> bool:
    """覆盖过期熄火互斥：原子占锁。

    现成 locks.acquire 的「先 SELECT 再 UPSERT」在并发下两事务都读到无锁，
    后写覆盖前写，等于无锁双成；而 INSERT ... ON CONFLICT DO NOTHING 在
    BEGIN IMMEDIATE 并发下两路仍都拿到 rowcount=1（UPSERT 并发判定缺陷）。
    正解：单条裸 INSERT，让 write_locks.lock_key 唯一约束抛 IntegrityError
    裁决——插入成功即胜方占锁，约束冲突即败方。过期锁（TTL 已过）先原子
    清掉再占，全程在同一 IMMEDIATE 事务内。
    """
    lock_key = f"override:{screen_id}"
    conn.execute(
        "DELETE FROM write_locks WHERE lock_key=? AND expires_at<=?",
        (lock_key, now),
    )
    try:
        conn.execute(
            "INSERT INTO write_locks(lock_key,holder,expires_at) VALUES(?,?,?)",
            (lock_key, holder, now + SWEEP_TTL_SEC),
        )
    except sqlite3.IntegrityError:
        return False
    return True


def release_sweep_lock(conn, screen_id: int, holder: str) -> None:
    """持锁方主动让锁（仅清自己的），供后续轮次/请求继续裁决。"""
    conn.execute(
        "DELETE FROM write_locks WHERE lock_key=? AND holder=?",
        (f"override:{screen_id}", holder),
    )


def is_override_expired(row, now: float | None = None) -> bool:
    """失效时刻与 active 联检口径：expires_at 非空且早于当前时刻即过期。"""
    expires_at = row["expires_at"]
    return expires_at is not None and expires_at <= (now if now is not None else time.time())


def deactivate_expired_in_conn(conn, screen_id: int, actor: str, now: float | None = None) -> list[int]:
    """甲路径核心：同事务把该屏过期覆盖 active 置零并记痕。

    条件更新自带原子性（WHERE active=1 AND expires_at<=?），
    与 change_history / audit_log 在同一连接同一事务提交，跨表账实一致。
    返回被本事务正式熄火的覆盖 id 列表；幂等：无过期时返回空列表。
    """
    now = now if now is not None else time.time()
    rows = conn.execute(
        """
        SELECT id, effect FROM overrides
        WHERE screen_id=? AND official=1 AND active=1
          AND expires_at IS NOT NULL AND expires_at<=?
        ORDER BY id
        """,
        (screen_id, now),
    ).fetchall()
    deactivated: list[int] = []
    for row in rows:
        oid = row["id"]
        cur = conn.execute(
            "UPDATE overrides SET active=0 WHERE id=? AND active=1 AND expires_at<=?",
            (oid, now),
        )
        if cur.rowcount != 1:
            # 并发下被其他事务抢先熄火：本事务零正式改
            continue
        history_with_conn(
            conn, "override", oid, "expire_off",
            f"覆盖到期熄火：{row['effect']}", actor,
        )
        audit_with_conn(
            conn, actor, "override.expire_sweep", {"id": oid, "screen_id": screen_id}
        )
        deactivated.append(oid)
    return deactivated


def _connect_autocommit():
    """扫熄专用连接：autocommit + 零忙等。

    - isolation_level=None：关闭 Python sqlite3 的遗留隐式事务控制，
      事务边界只由显式 BEGIN/COMMIT 决定，IMMEDIATE 写锁裁决才真实生效；
    - busy_timeout=0：并发占锁抢不到立即 OperationalError，而不是默认 5 秒
      静默重试后串行执行（那会让两路请求都自称胜方）。抢不到即按败方只痕。
    """
    conn = connect()
    conn.isolation_level = None
    conn.execute("PRAGMA busy_timeout=0")
    return conn


def _trace_loser(screen_id: int, holder: str, now: float, hint: str = "lock_busy") -> dict:
    """败方只痕：独立短事务无条件写一条审计，正式区（overrides/change_history）零改。

    痕迹记录的是「本次熄火请求争锁失败」这一事件本身，不依赖此刻还能否
    查到 active=1 的过期行——胜方可能已抢先提交。用零忙等连接，抢不到
    写锁就短暂退避重试，绝不向调用方冒泡 OperationalError。
    """
    for attempt in range(50):  # 最多等约 5 秒，覆盖胜方持锁窗口
        trace_conn = _connect_autocommit()
        try:
            trace_conn.execute("BEGIN IMMEDIATE")
            pending = rows_to_list(
                trace_conn.execute(
                    """
                    SELECT id FROM overrides
                    WHERE screen_id=? AND official=1
                      AND expires_at IS NOT NULL AND expires_at<=?
                    ORDER BY id
                    """,
                    (screen_id, now),
                ).fetchall()
            )
            # 无条件留痕：即使行已被胜方熄火，也要为败方请求留一条只痕
            audit_with_conn(
                trace_conn, holder, "override.expire_loser",
                {
                    "screen_id": screen_id,
                    "reason": hint,
                    "expired_ids": [r["id"] for r in pending],
                },
            )
            trace_conn.execute("COMMIT")
            return {
                "winner": False,
                "deactivated": [],
                "loser_traces": [r["id"] for r in pending if r["id"] is not None],
            }
        except sqlite3.OperationalError as exc:
            try:
                trace_conn.execute("ROLLBACK")
            except Exception:
                pass
            trace_conn.close()
            if "locked" not in str(exc).lower() or attempt == 49:
                raise
            time.sleep(0.1)
        else:
            trace_conn.close()
    return {"winner": False, "deactivated": [], "loser_traces": []}


def sweep_expired(screen_id: int, holder: str) -> dict:
    """带互斥的过期熄火：胜方落库，败方只痕。争用与甲乙正确性拆开。

    两层裁决：
    1. 并发互斥——零忙等连接上显式 BEGIN IMMEDIATE 抢数据库写锁，
       抢不到立即 OperationalError → 败方零正式改只痕；
    2. 串行裁决——持锁方用裸 INSERT 占 write_locks（唯一约束兜底），
       再用条件 UPDATE（active=1 AND expires_at<=?）熄火，行已被前序
       轮次熄火则 rowcount=0，不重复落痕。
    持锁方办完即让锁；TTL 只兜底异常崩溃，不阻塞后续正常轮次。
    """
    now = time.time()
    conn = _connect_autocommit()
    try:
        try:
            # IMMEDIATE + busy_timeout=0：抢不到写锁立即抛错，不静默排队
            conn.execute("BEGIN IMMEDIATE")
        except sqlite3.OperationalError as exc:
            if "locked" not in str(exc).lower():
                raise
            conn.close()
            return _trace_loser(screen_id, holder, now)

        if not conn.execute("SELECT id FROM screens WHERE id=?", (screen_id,)).fetchone():
            conn.execute("ROLLBACK")
            raise HTTPException(404, "屏幕不存在")
        if not try_acquire_sweep_lock(conn, screen_id, holder, now):
            # 唯一约束兜底冲突：败方只痕（同事务回滚占锁意图，另起短事务记痕）
            conn.execute("ROLLBACK")
            conn.close()
            return _trace_loser(screen_id, holder, now)

        # 胜方：同事务熄火 + 历史 + 审计，一次提交跨表账实一致
        deactivated = deactivate_expired_in_conn(conn, screen_id, holder, now=now)
        # 办完即让锁，后续轮次可继续裁决；TTL 仅兜底崩溃残留
        release_sweep_lock(conn, screen_id, holder)
        conn.execute("COMMIT")
    except HTTPException:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        conn.close()
        raise
    except Exception:
        try:
            conn.execute("ROLLBACK")
        except Exception:
            pass
        conn.close()
        raise
    else:
        conn.close()
    return {"winner": True, "deactivated": deactivated, "loser_traces": []}


@router.get("")
def list_overrides(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        rows = rows_to_list(
            conn.execute(
                """
                SELECT o.*, s.code screen_code
                FROM overrides o JOIN screens s ON s.id=o.screen_id
                WHERE o.official=1
                ORDER BY o.id DESC
                """
            ).fetchall()
        )
    now = time.time()
    for row in rows:
        # 失效时刻与 active 联检，读侧即呈现真实生效状态
        row["expired"] = is_override_expired(row, now)
        row["effective"] = row["active"] == 1 and not row["expired"]
    return {"items": rows}


@router.get("/shadows")
def list_shadows(authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        rows = rows_to_list(conn.execute("SELECT * FROM override_shadows ORDER BY id DESC").fetchall())
    return {"items": rows}


@router.post("/official")
def override_official(body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    screen_id = require_positive_int(body.get("screen_id"), "屏幕编号")
    effect = require_effect(body.get("effect"))
    playlist_id = body.get("playlist_id")
    asset_id = body.get("asset_id")
    assert_override_payload(effect, playlist_id, asset_id)
    expires_at = body.get("expires_at")
    if expires_at is not None:
        try:
            expires_at = float(expires_at)
        except (TypeError, ValueError):
            raise HTTPException(400, "失效时刻须为时间戳数字")
        if expires_at <= time.time():
            raise HTTPException(422, "失效时刻已过：不得写入即过期的正式覆盖")
    lock_key = f"override:{screen_id}"
    acquire(lock_key, user["username"])
    try:
        with connect() as conn:
            if not conn.execute("SELECT id FROM screens WHERE id=?", (screen_id,)).fetchone():
                raise HTTPException(404, "屏幕不存在")
            # 新覆盖落库前，同屏旧覆盖先做过期联检熄火，账实不留过期 active
            deactivated = deactivate_expired_in_conn(conn, screen_id, user["username"])
            conn.execute(
                "UPDATE overrides SET active=0 WHERE screen_id=? AND official=1",
                (screen_id,),
            )
            cur = conn.execute(
                "INSERT INTO overrides(screen_id,effect,playlist_id,asset_id,note,official,active,expires_at,created_at,created_by) VALUES(?,?,?,?,?,?,?,?,?,?)",
                (
                    screen_id,
                    effect,
                    playlist_id,
                    asset_id,
                    body.get("note") or "",
                    1,
                    1,
                    expires_at,
                    time.time(),
                    user["username"],
                ),
            )
            oid = cur.lastrowid
            conn.commit()
        write_history("override", oid, "official", effect, user["username"])
        write_audit(user["username"], "override.official", {"id": oid, "expired_swept": deactivated})
        return {"id": oid, "path": "official"}
    finally:
        release(lock_key, user["username"])


@router.post("/expire_sweep")
def expire_sweep(body: dict | None = None, authorization: str | None = Header(default=None)):
    """覆盖过期熄火互斥入口：胜方落库，败方只痕。

    持锁人按登录身份 + 请求号生成：同一账号的并发请求也是不同 holder，
    必须真争「覆盖过期熄火互斥」锁，胜方落库、败方只痕。
    """
    user = current_user(authorization)
    body = body or {}
    holder = f"{user['username']}#{body.get('holder_hint') or uuid.uuid4().hex}"
    screen_id = body.get("screen_id")
    if screen_id is None:
        # 全屏扫熄：逐屏取锁，各屏互不阻塞
        with connect() as conn:
            targets = [
                r["screen_id"]
                for r in conn.execute(
                    """
                    SELECT DISTINCT screen_id FROM overrides
                    WHERE official=1 AND active=1
                      AND expires_at IS NOT NULL AND expires_at<=?
                    """,
                    (time.time(),),
                ).fetchall()
            ]
        swept = [sweep_expired(sid, holder) for sid in targets]
        return {
            "winner": True,
            "screens": targets,
            "deactivated": [oid for s in swept for oid in s["deactivated"]],
            "loser_traces": [oid for s in swept for oid in s["loser_traces"]],
        }
    screen_id = require_positive_int(screen_id, "屏幕编号")
    return sweep_expired(screen_id, holder)


@router.post("/shadow")
def override_shadow(body: dict, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    screen_id = require_positive_int(body.get("screen_id"), "屏幕编号")
    effect = require_effect(body.get("effect"))
    playlist_id = body.get("playlist_id")
    asset_id = body.get("asset_id")
    assert_override_payload(effect, playlist_id, asset_id)
    with connect() as conn:
        if not conn.execute("SELECT id FROM screens WHERE id=?", (screen_id,)).fetchone():
            raise HTTPException(404, "屏幕不存在")
        cur = conn.execute(
            "INSERT INTO override_shadows(screen_id,effect,playlist_id,asset_id,note,status,created_at,created_by) VALUES(?,?,?,?,?,?,?,?)",
            (
                screen_id,
                effect,
                playlist_id,
                asset_id,
                body.get("note") or "",
                "open",
                time.time(),
                user["username"],
            ),
        )
        sid = cur.lastrowid
        conn.commit()
    return {"id": sid, "path": "shadow"}


@router.post("/shadow/{shadow_id}/promote")
def promote_override(shadow_id: int, authorization: str | None = Header(default=None)):
    user = current_user(authorization)
    require_writer(user)
    with connect() as conn:
        sh = conn.execute("SELECT * FROM override_shadows WHERE id=?", (shadow_id,)).fetchone()
        if not sh or sh["status"] != "open":
            raise HTTPException(409, "影子不可升正")
        screen_id = sh["screen_id"]
    lock_key = f"override:{screen_id}"
    acquire(lock_key, user["username"])
    try:
        with connect() as conn:
            sh = conn.execute("SELECT * FROM override_shadows WHERE id=?", (shadow_id,)).fetchone()
            # 升正前先联检熄火同屏过期覆盖，同事务账实一致
            deactivate_expired_in_conn(conn, screen_id, user["username"])
            conn.execute(
                "UPDATE overrides SET active=0 WHERE screen_id=? AND official=1",
                (screen_id,),
            )
            cur = conn.execute(
                "INSERT INTO overrides(screen_id,effect,playlist_id,asset_id,note,official,active,created_at,created_by) VALUES(?,?,?,?,?,?,?,?,?)",
                (
                    sh["screen_id"],
                    sh["effect"],
                    sh["playlist_id"],
                    sh["asset_id"],
                    sh["note"],
                    1,
                    1,
                    time.time(),
                    user["username"],
                ),
            )
            oid = cur.lastrowid
            conn.execute("UPDATE override_shadows SET status='promoted' WHERE id=?", (shadow_id,))
            conn.commit()
        write_history("override", oid, "promote_shadow", sh["effect"], user["username"])
        return {"id": oid, "path": "shadow_promote"}
    finally:
        release(lock_key, user["username"])
