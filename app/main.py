"""FastAPI application factory."""

from __future__ import annotations

from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.responses import JSONResponse

from . import services
from .db import init_db
from .routers import installation, materials, orders, system


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(
    title="过门石照实裁 · 裁单系统",
    version="1.0.0",
    description=(
        "门口两边地砖边不齐，过门石照实地裁。\n\n"
        "录入矩形毛料尺寸、沿门深各测点的左右边界坐标与允许缝宽；"
        "石料按固定基准摆放，左右各一条直裁线，保证每个测点两侧留缝都在允许范围内。\n\n"
        "能力：\n"
        "- 自动求两刀端点与逐测点留缝（纯 Python 两阶段单纯形 minimax 求解），无解给出量化原因；\n"
        "- SQLite 持久化裁单与测量版本，重启后仍可报原单；\n"
        "- 车间凭单报实裁边线，可附带现场改测；同单重报只记一次（幂等）；\n"
        "- 原单回报后按最新测量与实裁剩余石料派生下一单：优先修切旧料，"
        "也可换同规格新毛料做更窄的缝；\n"
        "- 留存实裁记录与余料几何；\n"
        "- 安装核验：选有实裁记录的裁单，给出左右地砖边沿门深每毫米横移上限，"
        "按实裁边线、最新测点与裁单缝宽核验，左右分别列实测超限点与可能超限的深度区间；"
        "仅两侧全深都合格才签发安装凭证，测量换版自动标记待重核。\n\n"
        "交互演示见 Swagger：**/docs**。"
    ),
    docs_url="/docs",
    redoc_url="/redoc",
    lifespan=lifespan,
)

app.include_router(system.router)
app.include_router(orders.router)
app.include_router(installation.router)
app.include_router(materials.router)


@app.exception_handler(services.NotFoundError)
async def not_found_handler(request, exc: services.NotFoundError) -> JSONResponse:
    return JSONResponse(status_code=404, content={"detail": str(exc)})


@app.exception_handler(services.ConflictError)
async def conflict_handler(request, exc: services.ConflictError) -> JSONResponse:
    return JSONResponse(status_code=409, content={"detail": str(exc)})


@app.exception_handler(services.ValidationError)
async def validation_handler(request, exc: services.ValidationError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})


@app.exception_handler(ValueError)
async def value_error_handler(request, exc: ValueError) -> JSONResponse:
    return JSONResponse(status_code=422, content={"detail": str(exc)})
