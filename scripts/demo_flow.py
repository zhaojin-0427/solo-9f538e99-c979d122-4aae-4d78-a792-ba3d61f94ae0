#!/usr/bin/env python3
"""End-to-end demo for the threshold-stone cutting order system.

Walks the full story from the task statement against a running server:

  1. create cutting orders from raw dimensions + measured boundary points;
  2. inspect the two cut endpoints and per-station seams;
  3. workshop reports actual cut lines (with field re-measurement);
  4. re-submit the same report -> idempotent (recorded once);
  5. derive the next order:
       A. modest re-measurement  -> re-cut the old piece (no material switch);
       B. rough old piece vs smooth edges + strategy=narrowest -> switch to a
          same-spec new slab for narrower seams (6.0 -> 3.0 mm);
       C. widened opening the old piece cannot cover -> automatic fallback to
          a same-spec new slab.

Usage:
    python3 scripts/demo_flow.py                 # http://127.0.0.1:8000
    API_BASE=http://localhost:8000 python3 scripts/demo_flow.py

Exit code non-zero if any assertion fails.  Only the Python standard library
is required.
"""

from __future__ import annotations

import json
import os
import sys
import time
import urllib.error
import urllib.request

BASE = os.environ.get("API_BASE", "http://127.0.0.1:8000").rstrip("/")
FAILURES: list[str] = []


def log(title: str) -> None:
    print("\n" + "=" * 78)
    print(title)
    print("=" * 78)


def check(cond: bool, message: str) -> None:
    flag = "PASS" if cond else "FAIL"
    print(f"  [{flag}] {message}")
    if not cond:
        FAILURES.append(message)


def request(method: str, path: str, body: dict | None = None, expect: int = 200) -> dict:
    url = BASE + path
    data = None
    headers = {"Accept": "application/json"}
    if body is not None:
        data = json.dumps(body, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json"
    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            raw = resp.read().decode("utf-8")
            status = resp.status
    except urllib.error.HTTPError as exc:
        raw = exc.read().decode("utf-8")
        status = exc.code
        if status != expect:
            print(f"  !! {method} {path} -> HTTP {status}: {raw[:800]}")
            raise
    if status != expect:
        print(f"  !! {method} {path} -> HTTP {status} (expected {expect}): {raw[:800]}")
        raise AssertionError(f"unexpected status {status} for {path}")
    return json.loads(raw) if raw else {}


def wait_for_health(retries: int = 40) -> dict:
    for i in range(retries):
        try:
            return request("GET", "/health", expect=200)
        except Exception:
            time.sleep(0.5)
    raise RuntimeError(f"server not reachable at {BASE}")


def print_cut_sheet(order: dict, max_rows: int = 8) -> None:
    plan = order["plan"]
    print(f"  裁单号 {order['code']}  id={order['id']}  状态={order['status']}  "
          f"换料={'是' if order['switched_material'] else '否'}  来源={order['source']}")
    print(f"  毛料 {order['raw_width_mm']:g} x {order['raw_depth_mm']:g} mm; "
          f"允许缝宽 [{order['gap_min_mm']:g}, {order['gap_max_mm']:g}] mm; "
          f"可行={plan['feasible']}")
    if not plan["feasible"]:
        for r in plan["reasons"]:
            print(f"    原因: {r}")
        return
    for side, cn in (("left", "左刀"), ("right", "右刀")):
        cut = plan["cuts"][side]
        eps = " -> ".join(f"({e['x_mm']}, {e['y_mm']})" for e in cut["endpoints"])
        print(f"  {cn} 端点(x,y) mm: {eps}")
        print(f"       线方程: {cut['line_equation']}  倾角(相对门深轴)={cut['tilt_angle_deg']}°  "
              f"刀长={cut['cut_length_mm']}mm")
    print("  各测点留缝 (mm):")
    print("    #  y     L边界   R边界 | 左缝    右缝")
    for g in plan["gaps"][:max_rows]:
        print(f"    {g['seq']}  {g['y_mm']:>5}  {g['left_boundary_x_mm']:>6}  {g['right_boundary_x_mm']:>6} | "
              f"{g['left_gap_mm']:>6.2f}  {g['right_gap_mm']:>6.2f}")
    print(f"  缝宽统计: min={plan['min_gap_mm']}  max={plan['max_gap_mm']}  "
          f"mean={plan['mean_abs_gap_mm']}")


def main() -> int:
    log(f"过门石裁单系统端到端演示  API_BASE={BASE}")
    health = wait_for_health()
    print("  health:", json.dumps(health, ensure_ascii=False))
    check(health["status"] == "ok" and health["db_ok"], "健康检查与 SQLite 正常")

    # ---- Common measurement sets -------------------------------------------
    noise_points = [
        {"y_mm": 0.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
        {"y_mm": 45.0, "left_x_mm": 304.0, "right_x_mm": 716.0},
        {"y_mm": 90.0, "left_x_mm": 302.0, "right_x_mm": 719.0},
        {"y_mm": 135.0, "left_x_mm": 306.0, "right_x_mm": 715.0},
        {"y_mm": 180.0, "left_x_mm": 308.0, "right_x_mm": 712.0},
    ]
    smooth_points = [
        {"y_mm": 0.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
        {"y_mm": 45.0, "left_x_mm": 302.0, "right_x_mm": 718.0},
        {"y_mm": 90.0, "left_x_mm": 304.0, "right_x_mm": 716.0},
        {"y_mm": 135.0, "left_x_mm": 306.0, "right_x_mm": 714.0},
        {"y_mm": 180.0, "left_x_mm": 308.0, "right_x_mm": 712.0},
    ]
    wider_points = [
        {"y_mm": 0.0, "left_x_mm": 290.0, "right_x_mm": 730.0},
        {"y_mm": 45.0, "left_x_mm": 294.0, "right_x_mm": 726.0},
        {"y_mm": 90.0, "left_x_mm": 292.0, "right_x_mm": 729.0},
        {"y_mm": 135.0, "left_x_mm": 296.0, "right_x_mm": 725.0},
        {"y_mm": 180.0, "left_x_mm": 298.0, "right_x_mm": 722.0},
    ]
    revised_small = [
        {"y_mm": 0.0, "left_x_mm": 300.5, "right_x_mm": 719.5},
        {"y_mm": 45.0, "left_x_mm": 304.5, "right_x_mm": 715.5},
        {"y_mm": 90.0, "left_x_mm": 302.5, "right_x_mm": 718.5},
        {"y_mm": 135.0, "left_x_mm": 306.5, "right_x_mm": 714.5},
        {"y_mm": 180.0, "left_x_mm": 308.5, "right_x_mm": 711.5},
    ]

    def create(tag, points, note):
        log(f"场景 {tag}：创建裁单")
        order = request("POST", "/api/orders", {
            "raw_width_mm": 1000.0, "raw_depth_mm": 180.0,
            "gap_min_mm": 3.0, "gap_max_mm": 8.0,
            "points": points, "note": note,
        }, expect=201)
        print_cut_sheet(order)
        check(order["plan"]["feasible"], f"{tag} 初始裁法可行")
        check(len(order["plan"]["cuts"]["left"]["endpoints"]) == 2, f"{tag} 列出左刀两个端点")
        check(len(order["plan"]["gaps"]) == len(points), f"{tag} 列出每个测点的留缝")
        return order

    def report(order_id, left, right, measurements=None, note="车间实裁回报"):
        body = {
            "left_cut": {"p1": {"x_mm": left[0], "y_mm": 0.0},
                         "p2": {"x_mm": left[1], "y_mm": 180.0}},
            "right_cut": {"p1": {"x_mm": right[0], "y_mm": 0.0},
                          "p2": {"x_mm": right[1], "y_mm": 180.0}},
            "reporter": "演示车间", "note": note,
        }
        if measurements is not None:
            body["measurements"] = measurements
        return request("POST", f"/api/orders/{order_id}/actual-report", body, expect=200), body

    # ---- Scenario A: normal flow + re-cut old material --------------------
    order_a = create("A", noise_points, "A：地砖边不齐的常规过门石单")
    log("场景 A：车间报实裁边线（附带现场小幅改测）")
    rep_a, body_a = report(
        order_a["id"], left=(305.0, 314.0), right=(714.0, 709.0),
        measurements=revised_small, note="实裁后现场复尺，边界整体微调 0.5mm",
    )
    check(rep_a["replayed"] is False, "A 首次实裁回报已记录")
    check(rep_a["new_measurement_version"] == 2, "A 附带改测生成第 2 版测量")
    print("  实裁记录 id=", rep_a["report"]["id"],
          " 中件面积=", rep_a["report"]["remnant"]["center_cut_piece"]["area_mm2"], "mm²")

    log("场景 A：同单重复回报（网络重试）→ 只记一次")
    replay_a = request("POST", f"/api/orders/{order_a['id']}/actual-report", body_a, expect=200)
    check(replay_a["replayed"] is True, "A 重复回报返回 replayed=true")
    check(replay_a["report"]["id"] == rep_a["report"]["id"], "A 重复回报未新增实裁记录")

    log("场景 A：原单回报后派生下一单（默认策略 remnant_first：优先修切旧料）")
    der_a = request("POST", f"/api/orders/{order_a['id']}/derive-next",
                    {"strategy": "remnant_first"}, expect=201)
    print(f"  决策: {der_a['decision_reason']}")
    print_cut_sheet(der_a["child"])
    check(der_a["chosen"] == "remnant", "A 选择修切旧料")
    check(der_a["switched_material"] is False, "A 下一单不换料")
    check(der_a["child"]["parent_id"] == order_a["id"], "A 子单正确链接原单")
    check(der_a["child"]["plan"]["feasible"], "A 旧料修切裁法可行且留缝达标")

    # ---- Scenario B: old piece feasible but new slab yields narrower seam ---
    order_b = create("B", smooth_points, "B：光滑边数据，用于对比旧料/新料缝宽")
    log("场景 B：车间按偏保守的粗糙直线实裁（旧中件被向内限制）")
    rep_b, _ = report(order_b["id"], left=(306.0, 306.0), right=(714.0, 714.0))
    check(rep_b["replayed"] is False, "B 实裁回报已记录")

    log("场景 B：narrowest 策略 —— 旧料最优最大缝 6mm，同规格新毛料可达 3mm → 换料")
    der_b = request("POST", f"/api/orders/{order_b['id']}/derive-next",
                    {"strategy": "narrowest"}, expect=201)
    cmp_b = der_b["comparison"]
    print(f"  对比: 旧料 max={cmp_b['remnant_max_gap_mm']}mm  新料 max={cmp_b['new_slab_max_gap_mm']}mm"
          f"  更窄方={cmp_b['narrower']}")
    print(f"  决策: {der_b['decision_reason']}")
    print_cut_sheet(der_b["child"])
    check(cmp_b["narrower"] == "new_slab", "B 对比判定新毛料缝更窄")
    check(der_b["chosen"] == "new_slab" and der_b["switched_material"] is True, "B 下一单换同规格新毛料")
    check(der_b["child"]["material_lot"] is not None, "B 换料已分配库存毛料")

    log("场景 B：同一原单改用 remnant 强制修旧料（对照）")
    der_b2 = request("POST", f"/api/orders/{order_b['id']}/derive-next",
                     {"strategy": "remnant"}, expect=201)
    check(der_b2["chosen"] == "remnant" and der_b2["switched_material"] is False,
          "B 强制旧料策略不换料")
    check(der_b2["child"]["plan"]["max_gap_mm"] == 6.0, "B 旧料方案最大缝为 6mm")

    # ---- Scenario C: old material cannot cover re-measured opening --------
    order_c = create("C", wider_points, "C：现场改测后开口加宽，旧中件无法修切")
    log("场景 C：实裁留下很窄的旧中件 (左刀 x=312 / 右刀 x=708)")
    rep_c, _ = report(order_c["id"], left=(312.0, 312.0), right=(708.0, 708.0))
    check(rep_c["replayed"] is False, "C 实裁回报已记录")

    log("场景 C：remnant_first —— 旧料无可行裁法，自动换同规格新毛料并说明原因")
    der_c = request("POST", f"/api/orders/{order_c['id']}/derive-next",
                    {"strategy": "remnant_first"}, expect=201)
    print(f"  旧料原因: {der_c['remnant_plan_summary']['reasons'][0] if der_c['remnant_plan_summary']['reasons'] else '-'}")
    print(f"  决策: {der_c['decision_reason']}")
    print_cut_sheet(der_c["child"])
    check(der_c["remnant_plan_summary"]["feasible"] is False, "C 旧料修切不可行")
    check(der_c["new_slab_plan_summary"]["feasible"] is True, "C 新毛料裁法可行")
    check(der_c["chosen"] == "new_slab" and der_c["switched_material"] is True, "C 自动换料")
    check("同规格" in der_c["decision_reason"], "C 原因中说明更换同规格毛料")

    # ---- Persistence / listing sanity --------------------------------------
    log("持久化核对：重启视角（新 HTTP 会话读取同一 SQLite）")
    listing = request("GET", "/api/orders?limit=50")
    codes = {o["code"] for o in listing}
    for o in (order_a, order_b, order_c, der_a["child"], der_b["child"], der_c["child"]):
        check(o["code"] in codes, f"裁单 {o['code']} 已在 SQLite 列表中")
    materials = request("GET", "/api/materials")
    print(f"  库存毛料记录 {len(materials)} 条；已消耗: "
          f"{[m['code'] for m in materials if m['status'] == 'consumed']}")

    log("演示完成")
    if FAILURES:
        print(f"\n{len(FAILURES)} 项断言失败:")
        for f in FAILURES:
            print("  -", f)
        return 1
    print("\n全部端到端断言通过 ✅")
    print("打开 http://localhost:8000/docs 可在 Swagger 中继续交互式操作；")
    print("也可运行: curl -s http://localhost:8000/api/orders | python3 -m json.tool")
    return 0


if __name__ == "__main__":
    sys.exit(main())
