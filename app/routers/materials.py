"""Material stock routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from .. import repository
from ..db import get_db
from ..schemas import MaterialCreate

router = APIRouter(prefix="/api/materials", tags=["物料库存 Materials"])


@router.get("", response_model=list[dict], summary="列出毛料/旧料库存")
def list_materials(
    status: str | None = None, conn: sqlite3.Connection = Depends(get_db)
) -> list[dict]:
    return repository.list_materials(conn, status=status)


@router.post("", response_model=dict, status_code=201, summary="登记一块同规格毛料/旧料")
def create_material(
    payload: MaterialCreate, conn: sqlite3.Connection = Depends(get_db)
) -> dict:
    return repository.create_material(
        conn,
        code=payload.code,
        width_mm=payload.width_mm,
        depth_mm=payload.depth_mm,
        kind=payload.kind,
    )


@router.get("/{code}", response_model=dict, summary="按料号查询库存")
def get_material(code: str, conn: sqlite3.Connection = Depends(get_db)) -> dict:
    row = conn.execute("SELECT * FROM material_lots WHERE code = ?", (code,)).fetchone()
    if row is None:
        raise HTTPException(status_code=404, detail=f"毛料 {code} 不存在。")
    return dict(row)
