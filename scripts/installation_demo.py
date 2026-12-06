"""End-to-end demo of installation verification & certificates (stdlib only).

Flow exercised against a running server:

1. create a cutting order with sparse stations and report the actual cuts;
2. verify with a loose per-mm shift cap -> mid-depth risk intervals,
   issuance is withheld (HTTP 409) with re-measurement advice;
3. supplement dense measurements (new measurement version, booked normally);
4. verify with a tight cap -> full-depth pass, issue the certificate carrying
   the verification-time measurement version and shift caps;
5. another field re-measurement supersedes the version -> the certificate is
   marked needs_recheck, GET surfaces the hint;
6. re-verify and re-issue; confirm the persisted evidence and idempotency.
"""

from __future__ import annotations

import json
import os
import urllib.error
import urllib.request

BASE = os.environ.get("API_BASE", "http://127.0.0.1:8000")

SAFE_CUTS = {
    "left_cut": {"p1": {"x_mm": 305.0, "y_mm": 0.0}, "p2": {"x_mm": 309.0, "y_mm": 180.0}},
    "right_cut": {"p1": {"x_mm": 715.0, "y_mm": 0.0}, "p2": {"x_mm": 711.0, "y_mm": 180.0}},
    "reporter": "车间王师傅",
    "note": "实裁边线，名义留缝约 5mm",
}

DENSE = [
    {"y_mm": 0.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
    {"y_mm": 45.0, "left_x_mm": 301.0, "right_x_mm": 719.0},
    {"y_mm": 90.0, "left_x_mm": 302.0, "right_x_mm": 718.0},
    {"y_mm": 135.0, "left_x_mm": 303.0, "right_x_mm": 717.0},
    {"y_mm": 180.0, "left_x_mm": 304.0, "right_x_mm": 716.0},
]
SPARSE = [DENSE[0], DENSE[2], DENSE[4]]
TIGHT = {"left_limit_mm_per_mm": 0.03, "right_limit_mm_per_mm": 0.03}
LOOSE = {"left_limit_mm_per_mm": 0.08, "right_limit_mm_per_mm": 0.08}


def call(method: str, path: str, body: dict | None = None, expect: int | None = None):
    data = json.dumps(body).encode("utf-8") if body is not None else None
    req = urllib.request.Request(
        BASE + path, data=data, method=method,
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            status, payload = resp.status, json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        status, payload = exc.code, json.loads(exc.read().decode("utf-8"))
    if expect is not None:
        assert status == expect, f"{method} {path} -> {status}: {payload}"
    return status, payload


def main() -> None:
    checks = 0

    def check(cond: bool, label: str) -> None:
        nonlocal checks
        assert cond, label
        checks += 1
        print(f"  ✓ {label}")

    # 1. Order with sparse stations + actual report.
    _, order = call("POST", "/api/orders", {
        "raw_width_mm": 1000.0, "raw_depth_mm": 180.0,
        "gap_min_mm": 3.0, "gap_max_mm": 8.0,
        "points": SPARSE, "note": "安装核验端到端演示-稀疏测点",
    }, expect=201)
    oid = order["id"]
    print(f"[1] 建裁单 {order['code']} (#{oid})，规划可行={order['plan']['feasible']}")
    check(order["plan"]["feasible"] is True, "裁单规划可行")

    _, report = call("POST", f"/api/orders/{oid}/actual-report", SAFE_CUTS, expect=200)
    check(report["replayed"] is False, "实裁回报成功")

    # 2. Loose-cap verification: mid-depth risk, issuance withheld.
    print("[2] 松横移上限（0.08mm/mm）核验稀疏测点……")
    _, risky = call("POST", f"/api/orders/{oid}/installation/verify", LOOSE, expect=200)
    check(risky["installable"] is False, "核验判定不可安装")
    left_risks = risky["sides"]["left"]["risk_intervals"]
    check(len(left_risks) > 0, f"左侧给出 {len(left_risks)} 个可能超限深度区间")
    sample = left_risks[0]
    print(f"    例：{sample['kind']} 门深 {sample['y_from_mm']}~{sample['y_to_mm']}mm，"
          f"最坏缝 {sample['peak_gap_mm']}mm")
    check(risky["remeasure_advice"]["needed"] is True, "给出补测深度段建议")
    print(f"    补测段：{risky['remeasure_advice']['depth_segments_mm']}")

    status, withheld = call("POST", f"/api/orders/{oid}/installation/certificate", LOOSE)
    check(status == 409, "风险未消除时签发被拒（409 暂缓安装）")
    check("补测" in withheld["detail"], "拒绝原因指明补测")

    # 3. Supplementary dense measurements booked as a new version.
    print("[3] 补测加密测点并照常入账……")
    _, rm = call("POST", f"/api/orders/{oid}/measurements",
                 {"points": DENSE, "note": "中段补测，间距 45mm"}, expect=201)
    check(rm["new_version"] == 2, f"补测生成测量版本 v{rm['new_version']}")

    # 4. Tight-cap verification passes; issue certificate.
    print("[4] 紧横移上限（0.03mm/mm）重新核验并签发……")
    _, ok = call("POST", f"/api/orders/{oid}/installation/verify", TIGHT, expect=200)
    check(ok["installable"] is True, "补测后两侧全深核验通过")
    check(ok["measurement_version"] == 2, "核验依据为最新第 2 版测量")

    status, issued = call("POST", f"/api/orders/{oid}/installation/certificate",
                          {**TIGHT, "reporter": "安装班李师傅", "note": "两侧全深合格，准予安装"},
                          expect=201)
    cert = issued["certificate"]
    check(cert["status"] == "issued", "凭证状态 issued")
    check(cert["measurement_version"] == 2, "凭证记录签发时测量版号 v2")
    check(cert["left_limit_mm_per_mm"] == 0.03 and cert["right_limit_mm_per_mm"] == 0.03,
          "凭证记录两侧横移上限 0.03")
    check(cert["verification"]["actual_lines"] is not None, "凭证留存实裁边线依据快照")
    print(f"    凭证号 {cert['code']}，签发于 {cert['issued_at']}")

    # Idempotent re-submission with identical evidence.
    _, again = call("POST", f"/api/orders/{oid}/installation/certificate", TIGHT, expect=201)
    check(again["replayed"] is True and again["certificate"]["id"] == cert["id"],
          "同依据重复签发幂等（沿用首条凭证）")

    # 5. Another re-measurement -> needs_recheck.
    print("[5] 安装前再次复尺（测量换版 v3）……")
    shifted = [{**p, "left_x_mm": p["left_x_mm"] + 0.4,
                "right_x_mm": p["right_x_mm"] - 0.4} for p in DENSE]
    _, rm2 = call("POST", f"/api/orders/{oid}/measurements",
                  {"points": shifted, "note": "安装前复尺"}, expect=201)
    check(rm2["new_version"] == 3, "复尺生成测量版本 v3")
    _, got = call("GET", f"/api/orders/{oid}/installation/certificate", expect=200)
    check(got["certificate"]["status"] == "needs_recheck", "原凭证自动标记待重核")
    check("待重核" in got["recheck_hint"], "查凭证可见重核提示")
    check(got["certificate"]["measurement_version"] == 2, "凭证仍保留原签发依据 v2")

    # 6. Re-verify and re-issue against v3.
    print("[6] 按 v3 重核通过后重新签发……")
    _, reverify = call("POST", f"/api/orders/{oid}/installation/verify", TIGHT, expect=200)
    check(reverify["installable"] is True, "v3 核验通过")
    check(reverify["certificate_state"]["status"] == "needs_recheck", "核验响应提示凭证待重核")
    _, reissued = call("POST", f"/api/orders/{oid}/installation/certificate", TIGHT, expect=201)
    check(reissued["re_issued"] is True, "重新签发返回 re_issued")
    new_cert = reissued["certificate"]
    check(new_cert["id"] == cert["id"] and new_cert["code"] == cert["code"],
          "重签沿用同一凭证编号")
    check(new_cert["status"] == "issued" and new_cert["measurement_version"] == 3,
          "凭证恢复 issued 且依据更新为 v3")

    # Timeline shows the whole story.
    _, events = call("GET", f"/api/orders/{oid}/events", expect=200)
    types = [e["event_type"] for e in events]
    for required in ("installation_withheld", "certificate_issued",
                     "certificate_needs_recheck", "certificate_issue_replay",
                     "certificate_reissued"):
        check(required in types, f"时间线包含事件 {required}")

    print(f"\n全部通过：{checks} 项断言。凭证查询：GET {BASE}/api/orders/{oid}/installation/certificate")


if __name__ == "__main__":
    main()
