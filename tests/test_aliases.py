"""Tolerance for common field-name shorthands in the entry API."""

from fastapi.testclient import TestClient


def test_order_accepts_short_aliases_and_single_gap(client: TestClient):
    # Uses width/depth/gap shorthand and [y, left, right] array points.
    payload = {
        "width": 1000,
        "depth": 180,
        "gap": 8,
        "points": [
            [0, 300, 720],
            [90, 302, 716],
            [180, 308, 712],
        ],
    }
    r = client.post("/api/orders", json=payload)
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["raw_width_mm"] == 1000.0
    assert order["raw_depth_mm"] == 180.0
    assert order["gap_max_mm"] == 8.0
    assert order["gap_min_mm"] == 0.0
    assert order["plan"]["feasible"] is True
    assert len(order["measurements"]["points"]) == 3


def test_order_accepts_named_alias_points(client: TestClient):
    payload = {
        "raw_width_mm": 1000,
        "raw_depth_mm": 180,
        "gap_min": 3,
        "allowed_gap_mm": 8,
        "measurements": [
            {"y": 0, "left": 300, "right": 720},
            {"y": 180, "left": 308, "right": 712},
        ],
    }
    r = client.post("/api/orders", json=payload)
    assert r.status_code == 201, r.text
    order = r.json()
    assert order["gap_min_mm"] == 3.0
    assert order["gap_max_mm"] == 8.0
    assert order["measurements"]["points"][1]["left_x_mm"] == 308.0


def test_actual_report_accepts_array_cuts_and_alias_sides(client: TestClient):
    order = client.post("/api/orders", json={
        "raw_width_mm": 1000, "raw_depth_mm": 180,
        "gap_min_mm": 3, "gap_max_mm": 8,
        "points": [{"y_mm": 0, "left_x_mm": 300, "right_x_mm": 720},
                  {"y_mm": 180, "left_x_mm": 308, "right_x_mm": 712}],
    }).json()
    # Shorthand: left/right as [ [x,y], [x,y] ] arrays.
    body = {
        "left": [[303, 0], [311, 180]],
        "right": [[717, 0], [709, 180]],
        "reporter": "alias-test",
    }
    r = client.post(f"/api/orders/{order['id']}/actual-report", json=body)
    assert r.status_code == 200, r.text
    rep = r.json()
    assert rep["replayed"] is False
    assert rep["report"]["actual_lines"]["old_piece"]["left"] == {"p": 303.0, "q": 311.0}


def test_missing_gap_still_422(client: TestClient):
    r = client.post("/api/orders", json={
        "raw_width_mm": 1000, "raw_depth_mm": 180,
        "points": [{"y_mm": 0, "left_x_mm": 300, "right_x_mm": 720}],
    })
    assert r.status_code == 422
