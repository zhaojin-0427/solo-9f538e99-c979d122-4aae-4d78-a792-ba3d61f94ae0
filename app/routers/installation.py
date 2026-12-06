"""Installation verification and certificate routes.

These routes operate on cutting orders that already carry an actual-cut
report.  Verification uses the actually cut side lines, the latest
measurement version and the order's seam band; between stations only the
per-mm lateral-shift cap is assumed, so every tile edge consistent with the
measurements is accounted for.
"""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends

from .. import services
from ..db import get_db
from ..routers.orders import _resolve
from ..schemas import InstallationVerifyIn

router = APIRouter(prefix="/api/orders", tags=["安装核验 Installation"])


@router.post(
    "/{order_ref}/installation/verify",
    response_model=dict,
    summary="安装核验：按实裁边线、最新测点、裁单缝宽与横移上限，左右分别列实测超限点和可能超限的深度区间",
)
def verify_installation(
    order_ref: str,
    payload: InstallationVerifyIn,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    order = _resolve(conn, order_ref)
    return services.verify_installation(conn, order["id"], payload)


@router.post(
    "/{order_ref}/installation/certificate",
    response_model=dict,
    status_code=201,
    summary="签发安装凭证：仅当两侧全深都能保证合格；凭证记录核验时的测量版号与横移上限",
)
def issue_certificate(
    order_ref: str,
    payload: InstallationVerifyIn,
    conn: sqlite3.Connection = Depends(get_db),
) -> dict:
    order = _resolve(conn, order_ref)
    return services.issue_installation_certificate(conn, order["id"], payload)


@router.get(
    "/{order_ref}/installation/certificate",
    response_model=dict,
    summary="查看安装凭证及其签发依据；测量换版后凭证显示待重核提示",
)
def get_certificate(order_ref: str, conn: sqlite3.Connection = Depends(get_db)) -> dict:
    order = _resolve(conn, order_ref)
    return services.get_certificate(conn, order["id"])
