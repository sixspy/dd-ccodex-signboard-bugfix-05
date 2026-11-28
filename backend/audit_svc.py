"""审计与辅助查询。"""
from __future__ import annotations

import json
import time
from fastapi import APIRouter, Header

from auth import current_user
from db import connect, rows_to_list

router = APIRouter(prefix="/api/audit", tags=["audit"])


def write_audit(actor: str, action: str, payload: dict) -> None:
    with connect() as conn:
        audit_with_conn(conn, actor, action, payload)
        conn.commit()


def write_history(entity_kind: str, entity_id: int, action: str, detail: str, actor: str) -> None:
    with connect() as conn:
        history_with_conn(conn, entity_kind, entity_id, action, detail, actor)
        conn.commit()


def audit_with_conn(conn, actor: str, action: str, payload: dict) -> None:
    """同事务审计：随调用方连接一起提交，跨表账实同生共死。"""
    conn.execute(
        "INSERT INTO audit_log(actor,action,payload,created_at) VALUES(?,?,?,?)",
        (actor, action, json.dumps(payload, ensure_ascii=False), time.time()),
    )


def history_with_conn(conn, entity_kind: str, entity_id: int, action: str, detail: str, actor: str) -> None:
    """同事务变更历史：随调用方连接一起提交。"""
    conn.execute(
        "INSERT INTO change_history(entity_kind,entity_id,action,detail,actor,created_at) VALUES(?,?,?,?,?,?)",
        (entity_kind, entity_id, action, detail, actor, time.time()),
    )


@router.get("/recent")
def recent(limit: int = 50, authorization: str | None = Header(default=None)):
    current_user(authorization)
    with connect() as conn:
        rows = conn.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?",
            (max(1, min(limit, 200)),),
        ).fetchall()
    return {"items": rows_to_list(rows)}
