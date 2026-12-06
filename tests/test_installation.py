"""Tests for installation verification and certificate issuance.

Two business situations are exercised end to end:

* 中段有风险：测点稀疏且横移上限偏松时，核验给出可能超限的深度区间，
  签发被拒（409），安装暂缓并提示补测段；
* 补测后签发：补测点照常入账（测量换版，旧凭证待重核），密集测点下
  核验通过并签发，凭证记录签发时的测量版号与横移上限。
"""

from __future__ import annotations

from fastapi.testclient import TestClient

from app import db as dbmod
from app.geometry import CutLine
from app.installation import find_blockers, verify_installation, verify_side
from app.main import app

from .conftest import actual_report, order_payload

# Cuts keep a nominal ~5mm seam from the tile edges below.
SAFE_OLD_PIECE = {
    "left": {"p": 305.0, "q": 309.0},
    "right": {"p": 715.0, "q": 711.0},
}

# Dense (45mm spacing), self-consistent stations: edge slope 0.0222 mm/mm.
DENSE_POINTS = [
    {"y_mm": 0.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
    {"y_mm": 45.0, "left_x_mm": 301.0, "right_x_mm": 719.0},
    {"y_mm": 90.0, "left_x_mm": 302.0, "right_x_mm": 718.0},
    {"y_mm": 135.0, "left_x_mm": 303.0, "right_x_mm": 717.0},
    {"y_mm": 180.0, "left_x_mm": 304.0, "right_x_mm": 716.0},
]

# Sparse stations: with a loose per-mm cap the admissible edge can wander far
# enough between stations to push some seams outside [3, 8].
SPARSE_POINTS = [DENSE_POINTS[0], DENSE_POINTS[2], DENSE_POINTS[4]]

LIMIT_TIGHT = {"left_limit_mm_per_mm": 0.03, "right_limit_mm_per_mm": 0.03}
LIMIT_LOOSE = {"left_limit_mm_per_mm": 0.08, "right_limit_mm_per_mm": 0.08}

ORDER = {"id": 1, "code": "CD-UNIT", "raw_depth_mm": 180.0,
         "gap_min_mm": 3.0, "gap_max_mm": 8.0}


# ---------------------------------------------------------------------------
# Pure verification-unit tests
# ---------------------------------------------------------------------------


def test_verify_safe_dense_measurements_pass_full_depth():
    result = verify_installation(
        order=ORDER, points=DENSE_POINTS, measurement_version=1,
        old_piece=SAFE_OLD_PIECE, left_limit=0.03, right_limit=0.03,
    )
    assert result["installable"] is True
    assert result["blockers"] == []
    assert result["remeasure_advice"]["needed"] is False
    for side in ("left", "right"):
        side_result = result["sides"][side]
        assert side_result["passes_full_depth"] is True
        assert side_result["measured_violations"] == []
        assert side_result["risk_intervals"] == []
        # Every measured station sits inside the seam band.
        assert all(row["gap_ok"] for row in side_result["measured_stations"])


def test_sparse_stations_with_loose_cap_yield_mid_depth_risk_intervals():
    result = verify_installation(
        order=ORDER, points=SPARSE_POINTS, measurement_version=1,
        old_piece=SAFE_OLD_PIECE, left_limit=0.08, right_limit=0.08,
    )
    assert result["installable"] is False
    assert result["blockers"] == []  # no hard contradiction: purely mid-span risk
    left = result["sides"]["left"]
    assert left["measured_violations"] == []  # stations themselves are fine
    kinds = {item["kind"] for item in left["risk_intervals"]}
    assert "gap_too_big_risk" in kinds and "gap_too_small_risk" in kinds
    # Risk lives between stations, never at a measured station.
    station_ys = {0.0, 90.0, 180.0}
    for item in left["risk_intervals"]:
        assert item["y_from_mm"] >= 0.0
        assert item["y_to_mm"] <= 180.0
        assert item["y_from_mm"] not in station_ys or item["y_to_mm"] != item["y_from_mm"]
        assert item["peak_gap_mm"] > 8.0 or item["kind"] == "gap_too_small_risk"
    # The crew is told which depth spans need extra readings.
    assert result["remeasure_advice"]["needed"] is True
    assert result["remeasure_advice"]["depth_segments_mm"]


def test_risk_interval_matches_dense_ground_truth():
    # Independent dense scan (0.01mm) over the first 90mm span.
    cut = CutLine(SAFE_OLD_PIECE["left"]["p"], SAFE_OLD_PIECE["left"]["q"], 180.0)
    anchors = SPARSE_POINTS
    k = 0.08

    def edge_lo(y: float) -> float:
        vals = [p["left_x_mm"] - k * abs(y - p["y_mm"]) for p in anchors]
        if y in (0.0, 90.0, 180.0):
            return next(p["left_x_mm"] for p in anchors if p["y_mm"] == y)
        return max(vals)

    dense = [i * 0.01 for i in range(9001)]
    flagged = [y for y in dense if cut.x_at(y) - edge_lo(y) > 8.0 + 1e-9]
    truth_from, truth_to = min(flagged), max(flagged)

    side = verify_side("left", SPARSE_POINTS, cut, k, 180.0, 3.0, 8.0)
    big = [i for i in side["risk_intervals"] if i["kind"] == "gap_too_big_risk"
           and i["y_to_mm"] <= 90.0][0]
    # Boundaries are bisection-refined to ~1e-3 once the 0.1mm grid locates
    # the transition cell.
    assert abs(big["y_from_mm"] - truth_from) < 0.01
    assert abs(big["y_to_mm"] - truth_to) < 0.01
    # Peak at the cone intersection y = 32.5mm (analytic).
    assert abs(big["peak_at_y_mm"] - 32.5) < 0.1


def test_missing_reading_at_either_depth_end_blocks():
    blockers = find_blockers(DENSE_POINTS[1:], 180.0, SAFE_OLD_PIECE, 0.03, 0.03)
    codes = {b["code"] for b in blockers}
    assert "missing_reading_at_y0" in codes
    blockers = find_blockers(DENSE_POINTS[:-1], 180.0, SAFE_OLD_PIECE, 0.03, 0.03)
    assert "missing_reading_at_ydepth" in {b["code"] for b in blockers}


def test_contradictory_measurements_under_cap_block():
    # 5mm sideways jump over 10mm needs k >= 0.5; cap 0.03 cannot explain it.
    contradictory = [
        {"y_mm": 0.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
        {"y_mm": 10.0, "left_x_mm": 305.0, "right_x_mm": 715.0},
        {"y_mm": 180.0, "left_x_mm": 308.0, "right_x_mm": 712.0},
    ]
    blockers = find_blockers(contradictory, 180.0, SAFE_OLD_PIECE, 0.03, 0.03)
    assert any(b["code"] == "measurements_contradict_shift_cap" for b in blockers)
    detail = next(b for b in blockers if b["code"] == "measurements_contradict_shift_cap")
    assert detail["observed_shift_mm"] == 5.0
    assert detail["allowed_shift_mm"] == 0.3


def test_degenerate_center_piece_blocks():
    bad_piece = {
        "left": {"p": 400.0, "q": 400.0},
        "right": {"p": 399.0, "q": 401.0},  # crosses at the y=0 end
    }
    blockers = find_blockers(DENSE_POINTS, 180.0, bad_piece, 0.03, 0.03)
    assert any(b["code"] == "no_valid_center_piece" for b in blockers)


def test_without_actual_report_verification_is_blocked():
    result = verify_installation(
        order=ORDER, points=DENSE_POINTS, measurement_version=1,
        old_piece=None, left_limit=0.03, right_limit=0.03,
    )
    assert result["installable"] is False
    assert result["actual_lines"] is None
    assert any(b["code"] == "no_actual_report" for b in result["blockers"])


# ---------------------------------------------------------------------------
# API-level tests
# ---------------------------------------------------------------------------


def _make_reported_order(client: TestClient, points=DENSE_POINTS) -> int:
    order = client.post("/api/orders", json=order_payload(points=points)).json()
    oid = order["id"]
    body = actual_report(
        left_p=(SAFE_OLD_PIECE["left"]["p"], SAFE_OLD_PIECE["left"]["q"]),
        right_p=(SAFE_OLD_PIECE["right"]["p"], SAFE_OLD_PIECE["right"]["q"]),
    )
    r = client.post(f"/api/orders/{oid}/actual-report", json=body)
    assert r.status_code == 200, r.text
    return oid


def test_verify_requires_actual_report(client: TestClient):
    order = client.post("/api/orders", json=order_payload(points=DENSE_POINTS)).json()
    r = client.post(f"/api/orders/{order['id']}/installation/verify", json=LIMIT_TIGHT)
    assert r.status_code == 200
    data = r.json()
    assert data["installable"] is False
    assert any(b["code"] == "no_actual_report" for b in data["blockers"])
    # And issuance is refused.
    issued = client.post(f"/api/orders/{order['id']}/installation/certificate", json=LIMIT_TIGHT)
    assert issued.status_code == 409
    assert "暂缓安装" in issued.json()["detail"]


def test_mid_depth_risk_withholds_certificate_and_lists_spans(client: TestClient):
    oid = _make_reported_order(client, points=SPARSE_POINTS)

    r = client.post(f"/api/orders/{oid}/installation/verify", json=LIMIT_LOOSE)
    assert r.status_code == 200
    data = r.json()
    assert data["installable"] is False
    assert data["measurement_version"] == 1
    assert data["sides"]["left"]["risk_intervals"]
    assert data["remeasure_advice"]["depth_segments_mm"]

    # Issuance must fail while the mid-span guarantee cannot be made.
    issued = client.post(f"/api/orders/{oid}/installation/certificate", json=LIMIT_LOOSE)
    assert issued.status_code == 409
    detail = issued.json()["detail"]
    assert "暂缓安装" in detail and "补测" in detail

    # The withheld attempt is recorded on the timeline.
    events = client.get(f"/api/orders/{oid}/events").json()
    assert any(e["event_type"] == "installation_withheld" for e in events)

    # No certificate row exists yet.
    assert client.get(f"/api/orders/{oid}/installation/certificate").status_code == 404


def test_supplementary_measurements_then_issue_certificate(client: TestClient):
    oid = _make_reported_order(client, points=SPARSE_POINTS)

    # First, a loose-cap verification fails; then the crew supplements dense
    # readings through the normal re-measurement endpoint (new version).
    assert client.post(
        f"/api/orders/{oid}/installation/verify", json=LIMIT_LOOSE
    ).json()["installable"] is False

    rm = client.post(
        f"/api/orders/{oid}/measurements",
        json={"points": DENSE_POINTS, "note": "中段补测加密到 45mm 间距"},
    )
    assert rm.status_code == 201
    assert rm.json()["new_version"] == 2

    # With the tight cap and dense readings, full-depth verification passes.
    verify = client.post(f"/api/orders/{oid}/installation/verify", json=LIMIT_TIGHT)
    assert verify.status_code == 200
    assert verify.json()["installable"] is True
    assert verify.json()["measurement_version"] == 2

    # Issue the certificate.
    issued = client.post(
        f"/api/orders/{oid}/installation/certificate",
        json={**LIMIT_TIGHT, "reporter": "安装班-李师傅", "note": "两侧全深合格"},
    )
    assert issued.status_code == 201, issued.text
    cert = issued.json()["certificate"]
    assert cert["status"] == "issued"
    assert cert["code"].startswith("IC-")
    # The certificate carries the verification-time version and shift caps.
    assert cert["measurement_version"] == 2
    assert cert["left_limit_mm_per_mm"] == 0.03
    assert cert["right_limit_mm_per_mm"] == 0.03
    # The stored evidence snapshot shows both sides passing.
    snapshot = cert["verification"]
    assert snapshot["installable"] is True
    assert snapshot["actual_lines"]["left"]["p_at_y0_mm"] == SAFE_OLD_PIECE["left"]["p"]

    # Re-issuing with identical evidence is idempotent (same certificate row).
    again = client.post(f"/api/orders/{oid}/installation/certificate", json=LIMIT_TIGHT)
    assert again.status_code == 201
    assert again.json()["replayed"] is True
    assert again.json()["certificate"]["id"] == cert["id"]

    # GET shows the certificate with the issuance basis.
    got = client.get(f"/api/orders/{oid}/installation/certificate")
    assert got.status_code == 200
    assert got.json()["certificate"]["code"] == cert["code"]
    assert "recheck_hint" not in got.json()


def test_new_measurement_version_marks_certificate_needs_recheck(client: TestClient):
    oid = _make_reported_order(client, points=DENSE_POINTS)
    issued = client.post(f"/api/orders/{oid}/installation/certificate", json=LIMIT_TIGHT)
    assert issued.status_code == 201
    code = issued.json()["certificate"]["code"]

    # A fresh field re-measurement supersedes the version the cert was based on.
    shifted = [
        {**p, "left_x_mm": p["left_x_mm"] + 0.5, "right_x_mm": p["right_x_mm"] - 0.5}
        for p in DENSE_POINTS
    ]
    rm = client.post(
        f"/api/orders/{oid}/measurements", json={"points": shifted, "note": "安装前复尺"}
    )
    assert rm.json()["new_version"] == 2

    got = client.get(f"/api/orders/{oid}/installation/certificate").json()
    assert got["certificate"]["status"] == "needs_recheck"
    assert got["certificate"]["measurement_version"] == 1  # original basis preserved
    assert "待重核" in got["recheck_hint"]

    # Verify now surfaces the version-change hint.
    verify = client.post(f"/api/orders/{oid}/installation/verify", json=LIMIT_TIGHT).json()
    assert verify["certificate_state"]["status"] == "needs_recheck"
    assert "重核" in verify["measurement_changed_hint"]

    events = client.get(f"/api/orders/{oid}/events").json()
    assert any(e["event_type"] == "certificate_needs_recheck" for e in events)

    # Re-verify (still pass after the small shift) and re-issue: same identity,
    # refreshed evidence, status back to issued.
    re_verify = client.post(f"/api/orders/{oid}/installation/verify", json=LIMIT_TIGHT)
    assert re_verify.json()["installable"] is True
    re_issued = client.post(f"/api/orders/{oid}/installation/certificate", json=LIMIT_TIGHT)
    assert re_issued.status_code == 201
    assert re_issued.json()["re_issued"] is True
    new_cert = re_issued.json()["certificate"]
    assert new_cert["id"] == got["certificate"]["id"]
    assert new_cert["code"] == code
    assert new_cert["status"] == "issued"
    assert new_cert["measurement_version"] == 2


def test_report_attached_remeasurement_also_invalidates_certificate(client: TestClient):
    # Issue on v1, then a (replayed) report carrying new measurements must also
    # flag the certificate, because any measurement version change invalidates it.
    oid = _make_reported_order(client, points=DENSE_POINTS)
    issued = client.post(f"/api/orders/{oid}/installation/certificate", json=LIMIT_TIGHT)
    assert issued.status_code == 201

    body = actual_report(
        left_p=(SAFE_OLD_PIECE["left"]["p"], SAFE_OLD_PIECE["left"]["q"]),
        right_p=(SAFE_OLD_PIECE["right"]["p"], SAFE_OLD_PIECE["right"]["q"]),
        measurements=DENSE_POINTS,
    )
    replay = client.post(f"/api/orders/{oid}/actual-report", json=body)
    assert replay.json()["replayed"] is True
    assert replay.json()["new_measurement_version"] == 2

    got = client.get(f"/api/orders/{oid}/installation/certificate").json()
    assert got["certificate"]["status"] == "needs_recheck"


def test_measured_station_violation_blocks_issuance(client: TestClient):
    # Actual left cut 4mm further right than the safe one -> every measured
    # left seam becomes ~9mm, exceeding the 8mm ceiling on hard evidence.
    order = client.post("/api/orders", json=order_payload(points=DENSE_POINTS)).json()
    oid = order["id"]
    client.post(
        f"/api/orders/{oid}/actual-report",
        json=actual_report(left_p=(309.0, 313.0), right_p=(715.0, 711.0)),
    )
    verify = client.post(f"/api/orders/{oid}/installation/verify", json=LIMIT_TIGHT).json()
    assert verify["installable"] is False
    assert len(verify["sides"]["left"]["measured_violations"]) == 5
    assert verify["sides"]["right"]["passes_full_depth"] is True
    issued = client.post(f"/api/orders/{oid}/installation/certificate", json=LIMIT_TIGHT)
    assert issued.status_code == 409


def test_certificate_persists_across_restart(client: TestClient):
    oid = _make_reported_order(client, points=DENSE_POINTS)
    issued = client.post(f"/api/orders/{oid}/installation/certificate", json=LIMIT_TIGHT)
    cert_id = issued.json()["certificate"]["id"]

    with TestClient(app) as restarted:
        got = restarted.get(f"/api/orders/{oid}/installation/certificate")
        assert got.status_code == 200
        cert = got.json()["certificate"]
        assert cert["id"] == cert_id
        assert cert["status"] == "issued"
        assert cert["verification"]["installable"] is True
        assert cert["verification"]["lateral_shift_limit_mm_per_mm"]["left"] == 0.03

        # SQLite really holds one certificate row for this order.
        conn = dbmod.connect()
        try:
            count = conn.execute(
                "SELECT COUNT(*) c FROM installation_certificates WHERE order_id=?", (oid,)
            ).fetchone()["c"]
            assert count == 1
        finally:
            conn.close()


def test_verify_accepts_limit_aliases_and_rejects_bad_caps(client: TestClient):
    oid = _make_reported_order(client)
    r = client.post(
        f"/api/orders/{oid}/installation/verify",
        json={"left_limit": 0.03, "right_limit": 0.03},
    )
    assert r.status_code == 200
    assert r.json()["lateral_shift_limit_mm_per_mm"] == {"left": 0.03, "right": 0.03}
    assert client.post(
        f"/api/orders/{oid}/installation/verify",
        json={"left_limit_mm_per_mm": 0.0, "right_limit_mm_per_mm": 0.03},
    ).status_code == 422
    assert client.post(
        f"/api/orders/{oid}/installation/verify",
        json={"left_limit_mm_per_mm": -1.0, "right_limit_mm_per_mm": 0.03},
    ).status_code == 422
