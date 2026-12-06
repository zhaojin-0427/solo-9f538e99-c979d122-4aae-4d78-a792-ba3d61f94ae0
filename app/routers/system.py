"""System routes: health, landing page and one-click demo data."""

from __future__ import annotations

import sqlite3

from fastapi import APIRouter, Depends
from fastapi.responses import HTMLResponse

from .. import services
from ..db import DB_PATH, get_db
from ..schemas import ActualReportIn, DemoSeedIn, OrderCreate

router = APIRouter(tags=["系统 System"])

DEMO_ORDER = {
    "raw_width_mm": 1000.0,
    "raw_depth_mm": 180.0,
    "gap_min_mm": 3.0,
    "gap_max_mm": 8.0,
    "note": "演示单：门口两侧地砖边不齐，沿门深 5 个测点（单边偏差约 ±1~2mm，带倾斜趋势）",
    "points": [
        {"y_mm": 0.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
        {"y_mm": 45.0, "left_x_mm": 304.0, "right_x_mm": 716.0},
        {"y_mm": 90.0, "left_x_mm": 302.0, "right_x_mm": 719.0},
        {"y_mm": 135.0, "left_x_mm": 306.0, "right_x_mm": 715.0},
        {"y_mm": 180.0, "left_x_mm": 308.0, "right_x_mm": 712.0},
    ],
}

DEMO_ACTUAL_REPORT = {
    "left_cut": {
        "p1": {"x_mm": 305.0, "y_mm": 0.0},
        "p2": {"x_mm": 314.0, "y_mm": 180.0},
    },
    "right_cut": {
        "p1": {"x_mm": 714.0, "y_mm": 0.0},
        "p2": {"x_mm": 709.0, "y_mm": 180.0},
    },
    "reporter": "演示车间-王师傅",
    "note": "按单下料，实裁边线与规划基本一致",
}

LANDING_HTML = """<!doctype html>
<html lang="zh-CN">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width, initial-scale=1"/>
<title>过门石裁单系统 · FastAPI</title>
<style>
  :root { color-scheme: light; }
  body { font-family: -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
         margin:0; background:#f4f6f8; color:#1f2937; line-height:1.7; }
  header { background:linear-gradient(135deg,#0f766e,#155e75); color:#fff; padding:40px 24px; }
  header h1 { margin:0 0 8px; font-size:28px; }
  header p { margin:0; opacity:.92; }
  main { max-width:960px; margin:-24px auto 48px; padding:0 20px; }
  .card { background:#fff; border-radius:12px; box-shadow:0 6px 24px rgba(15,23,42,.08);
          padding:24px 28px; margin:18px 0; }
  h2 { font-size:20px; margin:0 0 12px; color:#0f766e; }
  a.btn { display:inline-block; background:#0f766e; color:#fff !important; text-decoration:none;
          padding:10px 18px; border-radius:8px; margin:6px 8px 6px 0; font-weight:600; }
  a.btn.secondary { background:#e2e8f0; color:#0f172a !important; }
  code, pre { font-family: ui-monospace, SFMono-Regular, Menlo, Consolas, monospace; }
  pre { background:#0f172a; color:#e2e8f0; padding:16px; border-radius:8px; overflow-x:auto; font-size:13px; }
  .flow li { margin-bottom:6px; }
  table { border-collapse:collapse; width:100%; font-size:14px; }
  th, td { border:1px solid #e2e8f0; padding:8px 10px; text-align:left; }
  th { background:#f1f5f9; }
  .muted { color:#64748b; font-size:13px; }
</style>
</head>
<body>
<header>
  <h1>过门石照实裁 · 裁单系统</h1>
  <p>矩形毛料 + 沿门深测点左右边界 + 允许缝宽 → 左右各一条直裁线 → 两刀端点与逐点留缝</p>
</header>
<main>
  <div class="card">
    <h2>在线演示（Swagger /docs）</h2>
    <p>所有接口都在 OpenAPI 文档中，可直接在页面上填参数执行：</p>
    <a class="btn" href="/docs">打开 /docs 交互文档</a>
    <a class="btn secondary" href="/redoc">打开 /redoc 只读文档</a>
    <a class="btn secondary" href="/health">健康检查 /health</a>
    <p class="muted">想一键造好演示数据，可在 /docs 调用 <code>POST /api/demo/seed</code>，
       或运行 <code>scripts/demo_flow.py</code> 走完整流程（下单→改测/回报→重报幂等→派生下一单）。</p>
  </div>

  <div class="card">
    <h2>业务流程</h2>
    <ol class="flow">
      <li><b>建单</b> <code>POST /api/orders</code>：录入毛料 W×D、各测点 (y, left_x, right_x)、缝宽 [min,max]；
          求解器用两阶段单纯形求两条直裁线的最优（最窄）方案，返回两刀端点、各测点两侧留缝；无可行裁法时给出量化原因。</li>
      <li><b>现场改测</b> <code>POST /api/orders/{id}/measurements</code>：新测点生成新版本，历史保留。</li>
      <li><b>车间回报实裁边线</b> <code>POST /api/orders/{id}/actual-report</code>：可附带改测数据；
          同一单重复回报只保留首条记录（返回 <code>replayed=true</code>），并留存实裁记录与剩余石料几何。</li>
      <li><b>出下一单</b> <code>POST /api/orders/{id}/derive-next</code>：按最新测量 + 实裁中件（旧料）求解；
          默认优先修切旧料，旧料不可行或选 <code>narrowest</code> 时换同规格新毛料，返回是否换料与两版对比。</li>
      <li><b>安装核验</b> <code>POST /api/orders/{id}/installation/verify</code>：选有实裁记录的裁单，填左右地砖边
          沿门深每毫米最多横移多少（mm/mm）；按实裁边线、最新测点与裁单缝宽核验，测点之间只认横移上限，
          左右分别列实测超限点与可能超限的深度区间，并给出需补测的门深段；缺端读数/测点矛盾/无有效中件时说明原因。</li>
      <li><b>签发安装凭证</b> <code>POST /api/orders/{id}/installation/certificate</code>：仅两侧全深都保证合格才签发，
          凭证带核验时的测量版号与横移上限；测量换版自动标记待重核，<code>GET</code> 可查签发依据与重核提示。</li>
      <li>数据落 SQLite（<code>DB_PATH</code>，默认 <code>data/cutting.db</code>），容器卷持久化，重启后仍可凭原单回报。</li>
    </ol>
  </div>

  <div class="card">
    <h2>快速体验（curl）</h2>
<pre>curl -s http://localhost:8000/health

curl -s -X POST http://localhost:8000/api/demo/seed \\
  -H 'Content-Type: application/json' -d '{"with_report": true}'

curl -s http://localhost:8000/api/orders | python3 -m json.tool</pre>
    <p class="muted">完整端到端脚本：<code>python3 scripts/demo_flow.py</code>（可用 <code>API_BASE</code> 覆盖地址）。</p>
  </div>

  <div class="card">
    <h2>核心规则</h2>
    <table>
      <tr><th>项</th><th>约定</th></tr>
      <tr><td>坐标系</td><td>固定基准摆放：毛料矩形 x∈[0,W]（左右）、y∈[0,D]（沿门深）；测量坐标与裁线共用该 frame。</td></tr>
      <tr><td>裁线</td><td>每侧一条直线，端点为 (p,0) 与 (q,D)；线方程 x(y)=p+(q−p)y/D。</td></tr>
      <tr><td>留缝</td><td>左缝 = x_左(yᵢ)−Lᵢ；右缝 = Rᵢ−x_右(yᵢ)；均须 ∈ [gap_min, gap_max]。</td></tr>
      <tr><td>优化目标</td><td>最小化所有测点所有留缝的最大值（minimax 最贴合），LP 全局最优；并列时取单纯形顶点解。</td></tr>
      <tr><td>旧料修切</td><td>新裁线只能落在原单实裁两刀之间的中件内（新左线 ≥ 实裁左线、新右线 ≤ 实裁右线）。</td></tr>
      <tr><td>换料</td><td>同规格 W×D 新毛料解除旧料约束；<code>narrowest</code> 策略比较两版最大缝后决定。</td></tr>
    </table>
  </div>
</main>
</body>
</html>
"""


@router.get("/", response_class=HTMLResponse, include_in_schema=False)
def landing() -> HTMLResponse:
    return HTMLResponse(LANDING_HTML)


@router.get("/health", tags=["系统 System"], summary="健康检查")
def health(conn: sqlite3.Connection = Depends(get_db)) -> dict:
    try:
        conn.execute("SELECT 1").fetchone()
        db_ok = True
    except Exception as exc:  # pragma: no cover
        db_ok = False
        return {"status": "error", "db_ok": False, "error": str(exc), "db_path": DB_PATH}
    order_count = conn.execute("SELECT COUNT(*) AS c FROM orders").fetchone()["c"]
    report_count = conn.execute("SELECT COUNT(*) AS c FROM actual_reports").fetchone()["c"]
    certificate_count = conn.execute(
        "SELECT COUNT(*) AS c FROM installation_certificates"
    ).fetchone()["c"]
    recheck_count = conn.execute(
        "SELECT COUNT(*) AS c FROM installation_certificates WHERE status = 'needs_recheck'"
    ).fetchone()["c"]
    return {
        "status": "ok",
        "db_ok": db_ok,
        "db_path": DB_PATH,
        "order_count": order_count,
        "actual_report_count": report_count,
        "certificate_count": certificate_count,
        "certificate_needs_recheck_count": recheck_count,
        "docs": "/docs",
    }


@router.post(
    "/api/demo/seed",
    tags=["系统 System"],
    summary="一键创建演示裁单（可选附带实裁回报，便于接着调用 derive-next）",
    status_code=201,
)
def demo_seed(payload: DemoSeedIn = DemoSeedIn(), conn: sqlite3.Connection = Depends(get_db)) -> dict:
    order = services.create_order_from_payload(conn, OrderCreate(**DEMO_ORDER))
    result: dict = {"order": order, "actual_report": None, "next_hint": None}
    if payload.with_report:
        report_result = services.submit_actual_report(
            conn, order["id"], ActualReportIn(**DEMO_ACTUAL_REPORT)
        )
        result["actual_report"] = report_result
        result["next_hint"] = (
            f"现在可调用 POST /api/orders/{order['id']}/derive-next，"
            'body 例如 {"strategy":"remnant_first"} 或 {"strategy":"narrowest"}'
        )
    return result
