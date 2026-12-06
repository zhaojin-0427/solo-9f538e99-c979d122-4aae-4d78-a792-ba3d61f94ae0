import pytest
from fastapi.testclient import TestClient

from app import db as dbmod
from app.main import app


@pytest.fixture()
def client(tmp_path, monkeypatch):
    db_path = tmp_path / "cutting_test.db"
    monkeypatch.setattr(dbmod, "DB_PATH", str(db_path))
    dbmod.init_db(str(db_path))
    with TestClient(app) as c:
        yield c


def order_payload(**overrides):
    """Canonical smooth, fully feasible scenario (unconstrained best gap 3)."""
    payload = {
        "raw_width_mm": 1000.0,
        "raw_depth_mm": 180.0,
        "gap_min_mm": 3.0,
        "gap_max_mm": 8.0,
        "points": [
            {"y_mm": 0.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
            {"y_mm": 45.0, "left_x_mm": 302.0, "right_x_mm": 718.0},
            {"y_mm": 90.0, "left_x_mm": 304.0, "right_x_mm": 716.0},
            {"y_mm": 135.0, "left_x_mm": 306.0, "right_x_mm": 714.0},
            {"y_mm": 180.0, "left_x_mm": 308.0, "right_x_mm": 712.0},
        ],
        "note": "pytest canonical",
    }
    payload.update(overrides)
    return payload


# Scenario data reused across API tests.
NOISE_POINTS = [
    {"y_mm": 0.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
    {"y_mm": 45.0, "left_x_mm": 304.0, "right_x_mm": 716.0},
    {"y_mm": 90.0, "left_x_mm": 302.0, "right_x_mm": 719.0},
    {"y_mm": 135.0, "left_x_mm": 306.0, "right_x_mm": 715.0},
    {"y_mm": 180.0, "left_x_mm": 308.0, "right_x_mm": 712.0},
]

WIDER_POINTS = [
    {"y_mm": 0.0, "left_x_mm": 290.0, "right_x_mm": 730.0},
    {"y_mm": 45.0, "left_x_mm": 294.0, "right_x_mm": 726.0},
    {"y_mm": 90.0, "left_x_mm": 292.0, "right_x_mm": 729.0},
    {"y_mm": 135.0, "left_x_mm": 296.0, "right_x_mm": 725.0},
    {"y_mm": 180.0, "left_x_mm": 298.0, "right_x_mm": 722.0},
]

JAGGED_POINTS = [
    {"y_mm": 0.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
    {"y_mm": 45.0, "left_x_mm": 306.0, "right_x_mm": 714.0},
    {"y_mm": 90.0, "left_x_mm": 298.0, "right_x_mm": 722.0},
    {"y_mm": 135.0, "left_x_mm": 305.0, "right_x_mm": 715.0},
    {"y_mm": 180.0, "left_x_mm": 300.0, "right_x_mm": 720.0},
]


def actual_report(left_p, right_p, reporter="测试车间", measurements=None):
    """Build an actual-report body from (x_at_y0, x_at_yD) endpoint pairs."""
    return {
        "left_cut": {
            "p1": {"x_mm": left_p[0], "y_mm": 0.0},
            "p2": {"x_mm": left_p[1], "y_mm": 180.0},
        },
        "right_cut": {
            "p1": {"x_mm": right_p[0], "y_mm": 0.0},
            "p2": {"x_mm": right_p[1], "y_mm": 180.0},
        },
        "reporter": reporter,
        "note": "pytest 实裁",
        **({"measurements": measurements} if measurements else {}),
    }
