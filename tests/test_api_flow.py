"""End-to-end API tests: orders, measurements, idempotent reports, derivation,
persistence across a simulated restart, and the /docs surface."""

from fastapi.testclient import TestClient

from app import db as dbmod
from app.main import app

from .conftest import JAGGED_POINTS, NOISE_POINTS, WIDER_POINTS, actual_report, order_payload


def test_health_docs_and_landing(client: TestClient):
    r = client.get("/health")
    assert r.status_code == 200
    assert r.json()["status"] == "ok"
    assert r.json()["db_ok"] is True

    docs = client.get("/docs")
    assert docs.status_code == 200
    assert "swagger" in docs.text.lower()

    landing = client.get("/")
    assert landing.status_code == 200
    assert "过门石" in landing.text


def test_create_order_returns_cut_sheet(client: TestClient):
    r = client.post("/api/orders", json=order_payload())
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["code"].startswith("CD-")
    assert order["status"] == "planned"
    assert order["switched_material"] is False
    plan = order["plan"]
    assert plan["feasible"] is True
    assert set(plan["cuts"].keys()) == {"left", "right"}
    assert len(plan["cuts"]["left"]["endpoints"]) == 2
    assert len(plan["gaps"]) == 5
    for g in plan["gaps"]:
        assert 3.0 - 1e-6 <= g["left_gap_mm"] <= 8.0 + 1e-6
        assert 3.0 - 1e-6 <= g["right_gap_mm"] <= 8.0 + 1e-6
    assert order["measurements"]["latest_version"] == 1
    assert len(order["measurements"]["points"]) == 5


def test_input_validation_errors(client: TestClient):
    assert client.post("/api/orders", json=order_payload(gap_min_mm=9, gap_max_mm=3)).status_code == 422
    bad_y = order_payload(points=[
        {"y_mm": 200.0, "left_x_mm": 300, "right_x_mm": 700}
    ])
    assert client.post("/api/orders", json=bad_y).status_code == 422
    bad_order = order_payload(points=[
        {"y_mm": 0, "left_x_mm": 700, "right_x_mm": 300}
    ])
    assert client.post("/api/orders", json=bad_order).status_code == 422
    assert client.post("/api/orders", json=order_payload(points=[])).status_code == 422
    assert client.post("/api/orders", json=order_payload(raw_width_mm=0)).status_code == 422


def test_infeasible_order_is_stored_with_reasons(client: TestClient):
    r = client.post("/api/orders", json=order_payload(points=JAGGED_POINTS))
    assert r.status_code == 201
    order = r.json()
    assert order["plan"]["feasible"] is False
    assert order["plan"]["reasons"]
    assert order["status"] == "infeasible"
    lst = client.get("/api/orders", params={"status": "infeasible"}).json()
    assert any(o["id"] == order["id"] for o in lst)
    detail = client.get(f"/api/orders/{order['code']}").json()
    assert detail["plan"]["reasons"] == order["plan"]["reasons"]


def test_remeasure_creates_version_and_report_is_idempotent(client: TestClient):
    order = client.post("/api/orders", json=order_payload(points=NOISE_POINTS)).json()
    oid = order["id"]

    # Standalone field re-measurement.
    rm = client.post(f"/api/orders/{oid}/measurements", json={"points": NOISE_POINTS, "note": "改测1"})
    assert rm.status_code == 201, rm.text
    assert rm.json()["new_version"] == 2

    # Workshop reports actual cut lines together with another re-measurement.
    body = actual_report(
        left_p=(305.0, 314.0),
        right_p=(714.0, 709.0),
        measurements=[
            {"y_mm": 0.0, "left_x_mm": 300.5, "right_x_mm": 719.5},
            {"y_mm": 45.0, "left_x_mm": 304.5, "right_x_mm": 715.5},
            {"y_mm": 90.0, "left_x_mm": 302.5, "right_x_mm": 718.5},
            {"y_mm": 135.0, "left_x_mm": 306.5, "right_x_mm": 714.5},
            {"y_mm": 180.0, "left_x_mm": 308.5, "right_x_mm": 711.5},
        ],
    )
    r1 = client.post(f"/api/orders/{oid}/actual-report", json=body)
    assert r1.status_code == 200, r1.text
    first = r1.json()
    assert first["replayed"] is False
    assert first["new_measurement_version"] == 3
    report_id = first["report"]["id"]
    assert first["report"]["actual_lines"]["old_piece"]["left"]["p"] == 305.0
    assert first["report"]["remnant"]["center_cut_piece"]["area_mm2"] > 0

    # Re-reporting the same order keeps the single actual report (idempotent),
    # but supplementary measurements are still booked as a new measurement
    # version — re-measurements must always enter the ledger.
    body["note"] = "duplicate retry"
    r2 = client.post(f"/api/orders/{oid}/actual-report", json=body)
    assert r2.status_code == 200
    replay = r2.json()
    assert replay["replayed"] is True
    assert replay["report"]["id"] == report_id
    assert replay["new_measurement_version"] == 4

    # A replay without measurements must not create another version.
    body_no_pts = {k: v for k, v in body.items() if k != "measurements"}
    r3 = client.post(f"/api/orders/{oid}/actual-report", json=body_no_pts)
    assert r3.status_code == 200
    assert r3.json()["replayed"] is True
    assert r3.json()["new_measurement_version"] is None

    # Exactly one report row in SQLite, while measurement versions accumulate.
    conn = dbmod.connect()
    try:
        count = conn.execute(
            "SELECT COUNT(*) c FROM actual_reports WHERE order_id=?", (oid,)
        ).fetchone()["c"]
        assert count == 1
        version_count = conn.execute(
            "SELECT COUNT(*) c FROM measurement_versions WHERE order_id=?", (oid,)
        ).fetchone()["c"]
        assert version_count == 4
        events = conn.execute(
            "SELECT event_type FROM order_events WHERE order_id=? ORDER BY id", (oid,)
        ).fetchall()
        types = [e["event_type"] for e in events]
        assert "actual_reported" in types
        assert "actual_report_replay" in types
    finally:
        conn.close()

    detail = client.get(f"/api/orders/{oid}").json()
    assert detail["status"] == "reported"
    assert detail["measurements"]["latest_version"] == 4
    assert detail["actual_report"]["id"] == report_id
    got = client.get(f"/api/orders/{oid}/actual-report")
    assert got.status_code == 200
    assert got.json()["report"]["id"] == report_id

    # Reporting a missing order -> 404.
    assert client.post("/api/orders/999999/actual-report", json=body).status_code == 404


def test_derive_remnant_first_prefers_old_material(client: TestClient):
    order = client.post("/api/orders", json=order_payload(points=order_payload()["points"])).json()
    oid = order["id"]
    # Actual cuts match the smooth optimum lines; latest points stay the smooth set.
    client.post(
        f"/api/orders/{oid}/actual-report",
        json=actual_report((303.0, 311.0), (717.0, 709.0)),
    )

    d = client.post(f"/api/orders/{oid}/derive-next", json={"strategy": "remnant_first"})
    assert d.status_code == 201, d.text
    data = d.json()
    assert data["chosen"] == "remnant"
    assert data["switched_material"] is False
    child = data["child"]
    assert child["parent_id"] == oid
    assert child["source"] == "derived_remnant"
    assert child["switched_material"] is False
    assert child["material_lot_id"] is None
    assert child["plan"]["feasible"] is True
    assert len(child["plan"]["gaps"]) == 5
    assert data["comparison"]["remnant_feasible"] is True

    # Child is reachable by code and linked in the list.
    got = client.get(f"/api/orders/{child['code']}").json()
    assert got["parent_id"] == oid
    children = client.get("/api/orders", params={"parent_id": oid}).json()
    assert any(c["id"] == child["id"] for c in children)
    events = client.get(f"/api/orders/{oid}/events").json()
    assert any(e["event_type"] == "next_order_derived" for e in events)


def test_derive_requires_prior_report(client: TestClient):
    order = client.post("/api/orders", json=order_payload()).json()
    r = client.post(f"/api/orders/{order['id']}/derive-next", json={})
    assert r.status_code == 409
    assert "回报" in r.json()["detail"]


def test_derive_fallback_switches_to_same_spec_new_slab(client: TestClient):
    order = client.post("/api/orders", json=order_payload(points=WIDER_POINTS)).json()
    oid = order["id"]
    # Rough actual cuts leave a narrow central piece far inside the wider
    # re-measured opening (latest points = WIDER_POINTS, no report measurements).
    client.post(
        f"/api/orders/{oid}/actual-report",
        json=actual_report((312.0, 312.0), (708.0, 708.0)),
    )

    d = client.post(f"/api/orders/{oid}/derive-next", json={"strategy": "remnant_first"})
    assert d.status_code == 201, d.text
    data = d.json()
    assert data["chosen"] == "new_slab"
    assert data["switched_material"] is True
    child = data["child"]
    assert child["source"] == "derived_new_slab"
    assert child["plan"]["feasible"] is True
    assert child["material_lot"] is not None
    assert child["material_lot"]["width_mm"] == 1000.0
    assert child["material_lot"]["depth_mm"] == 180.0
    assert child["material_lot"]["status"] == "consumed"
    assert "旧料" in data["decision_reason"]
    # The remnant evaluation carried the quantitative impossibility.
    assert data["remnant_plan_summary"]["feasible"] is False
    assert data["new_slab_plan_summary"]["feasible"] is True

    lots = client.get("/api/materials", params={"status": "consumed"}).json()
    assert any(l["id"] == child["material_lot"]["id"] for l in lots)


def test_narrowest_strategy_switches_for_narrower_seam(client: TestClient):
    # Smooth edges: fresh slab achieves a 3mm worst seam; the rough actual
    # center piece pins re-cut lines so the old material only reaches 6mm.
    order = client.post("/api/orders", json=order_payload()).json()
    oid = order["id"]
    client.post(
        f"/api/orders/{oid}/actual-report",
        json=actual_report((306.0, 306.0), (714.0, 714.0)),
    )

    d = client.post(f"/api/orders/{oid}/derive-next", json={"strategy": "narrowest"})
    assert d.status_code == 201, d.text
    data = d.json()
    assert data["comparison"]["narrower"] == "new_slab"
    assert data["comparison"]["remnant_max_gap_mm"] == 6.0
    assert data["comparison"]["new_slab_max_gap_mm"] == 3.0
    assert data["chosen"] == "new_slab"
    assert data["switched_material"] is True

    # Forcing remnant on the same parent keeps the old material.
    d2 = client.post(f"/api/orders/{oid}/derive-next", json={"strategy": "remnant"})
    assert d2.status_code == 201
    assert d2.json()["chosen"] == "remnant"
    assert d2.json()["switched_material"] is False
    assert d2.json()["child"]["plan"]["max_gap_mm"] == 6.0


def test_persistence_across_restart_like_new_client(client: TestClient, tmp_path, monkeypatch):
    # `client` already points at a tmp DB via the fixture. Create an order and
    # report with the first client, then simulate a process restart by opening
    # a brand-new TestClient against the same SQLite file.
    order = client.post("/api/orders", json=order_payload()).json()
    oid = order["id"]
    client.post(
        f"/api/orders/{oid}/actual-report",
        json=actual_report((303.0, 311.0), (717.0, 709.0)),
    )

    with TestClient(app) as restarted:
        got = restarted.get(f"/api/orders/{order['code']}")
        assert got.status_code == 200
        assert got.json()["status"] == "reported"
        # After restart the original order can still receive a (replay) report.
        replay = restarted.post(
            f"/api/orders/{oid}/actual-report",
            json=actual_report((303.0, 311.0), (717.0, 709.0)),
        )
        assert replay.status_code == 200
        assert replay.json()["replayed"] is True
        # And a derived next order can be created after restart.
        d = restarted.post(f"/api/orders/{oid}/derive-next", json={"strategy": "remnant"})
        assert d.status_code == 201
        assert d.json()["child"]["parent_id"] == oid


def test_material_registration(client: TestClient):
    r = client.post("/api/materials", json={"width_mm": 1200, "depth_mm": 300, "code": "RAW-TEST-1"})
    assert r.status_code == 201
    assert r.json()["code"] == "RAW-TEST-1"
    got = client.get("/api/materials/RAW-TEST-1")
    assert got.status_code == 200
    assert got.json()["status"] == "available"
    assert client.get("/api/materials/NOPE").status_code == 404


def test_demo_seed_endpoint(client: TestClient):
    r = client.post("/api/demo/seed", json={"with_report": True})
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["order"]["plan"]["feasible"] is True
    assert data["actual_report"]["replayed"] is False
    assert data["next_hint"]
    # The seeded+reported demo order can directly derive.
    oid = data["order"]["id"]
    d = client.post(f"/api/orders/{oid}/derive-next", json={"strategy": "remnant_first"})
    assert d.status_code == 201, d.text
