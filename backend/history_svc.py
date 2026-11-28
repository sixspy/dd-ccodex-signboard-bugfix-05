"""变更历史。"""
from __future__ import annotations

from fastapi import APIRouter, Header

from auth import current_user
from db import connect, rows_to_list

router = APIRouter(prefix="/api/history", tags=["history"])

# 页面过滤白名单，避免裸拼 SQL
ENTITY_FILTERS = {
    "override": ("override",),
    "publish": ("publication", "publish_shadow"),
    "panic": ("panic", "panic_shadow"),
    "screen": ("screen",),
}


@router.get("")
def list_history(
    limit: int = 100,
    entity: str | None = None,
    authorization: str | None = Header(default=None),
):
    current_user(authorization)
    kinds = ENTITY_FILTERS.get((entity or "").strip())
    sql = "SELECT * FROM change_history"
    params: list = []
    if kinds:
        placeholders = ",".join("?" for _ in kinds)
        sql += f" WHERE entity_kind IN ({placeholders})"
        params.extend(kinds)
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(max(1, min(limit, 300)))
    with connect() as conn:
        rows = rows_to_list(conn.execute(sql, params).fetchall())
    return {"items": rows, "filter": entity or "all"}
