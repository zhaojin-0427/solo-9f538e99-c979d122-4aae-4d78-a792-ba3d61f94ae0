"""Order / measurement / actual-report / derive-next routes."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends, HTTPException

from .. import repository, services
from ..db import get_db
from ..schemas import ActualReportIn, DeriveNextIn, OrderCreate, RemeasureIn

router = APIRouter(prefix="/api/orders", tags=["裁单 Orders"])


def _resolve(conn: sqlite3.Connection, order_ref: str) -> dict:
    order = repository.get_order(conn, order_ref)
    if order is None:
        raise HTTPException(status_code=404, detail=f"裁单 {order_ref} 不存在。")
    return order


@router.post(
    "",
    response_model=dict,
    status_code=201,
    summary="录入毛料尺寸、各测点左右边界与允许缝宽，生成裁单（自动算两刀端点与留缝）",
)
def create_order(payload: OrderCreate, conn: sqlite3.Connection = Depends(get_db)) -> dict:
    try:
        return services.create_order_from_payload(conn, payload)
    except services.ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("", response_model=list[dict], summary="列出裁单（可按状态/父单过滤）")
def list_orders(
    status: str | None = None,
    parent_id: int | None = None,
    limit: int = 100,
    conn: sqlite3.Connection = Depends(get_db),
) -> list[dict]:
    return repository.list_orders(conn, status=status, parent_id=parent_id, limit=limit)


@router.get("/{order_ref}", response_model=dict, summary="查看裁单详情：两刀端点、各测点留缝、是否换料、实裁记录")
def get_order(order_ref: str, conn: sqlite3.Connection = Depends(get_db)) -> dict:
    return _resolve(conn, order_ref)


@router.post(
    "/{order_ref}/measurements",
    response_model=dict,
    status_code=201,
    summary="现场改测：提交最新测点（生成新版本，历史版本保留）",
)
def remeasure(
    order_ref: str, payload: RemeasureIn, conn: sqlite3.Connection = Depends(get_db)
) -> dict:
    order = _resolve(conn, order_ref)
    try:
        return services.remeasure(conn, order["id"], payload)
    except services.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/{order_ref}/actual-report",
    response_model=dict,
    summary="车间凭单报实裁边线（可附带现场改测）；同单重报只记一次，重复提交返回首条记录",
)
def report_actual(
    order_ref: str,
    payload: ActualReportIn,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    order = _resolve(conn, order_ref)
    try:
        return services.submit_actual_report(conn, order["id"], payload)
    except services.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get(
    "/{order_ref}/actual-report",
    response_model=dict,
    summary="读取该单留存的实裁记录（含实裁边线与剩余石料几何）",
)
def get_actual_report(order_ref: str, conn: sqlite3.Connection = Depends(get_db)) -> dict:
    order = _resolve(conn, order_ref)
    try:
        return services.get_report(conn, order["id"])
    except services.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc


@router.post(
    "/{order_ref}/derive-next",
    response_model=dict,
    status_code=201,
    summary="原单回报后，按最新测量与实裁剩余石料出下一单（优先修旧料，也可换同规格新毛料）",
)
def derive_next(
    order_ref: str,
    payload: DeriveNextIn = DeriveNextIn(),
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    order = _resolve(conn, order_ref)
    try:
        return services.derive_next_order(conn, order["id"], payload)
    except services.NotFoundError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc
    except services.ConflictError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except services.ValidationError as exc:
        raise HTTPException(status_code=422, detail=str(exc)) from exc


@router.get("/{order_ref}/events", response_model=list[dict], summary="查看裁单时间线事件")
def order_events(order_ref: str, conn: sqlite3.Connection = Depends(get_db)) -> list[dict]:
    order = _resolve(conn, order_ref)
    return repository.list_events(conn, order["id"])
