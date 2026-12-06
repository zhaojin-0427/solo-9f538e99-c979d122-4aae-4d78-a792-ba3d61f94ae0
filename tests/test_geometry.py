"""Geometry planner tests: feasibility, gaps, endpoints, diagnostics, remnants."""

import math

import pytest

from app.geometry import compare_seam, normalize_actual_cuts, plan_cuts

YS = [0.0, 45.0, 90.0, 135.0, 180.0]
W, D = 1000.0, 180.0


def _pts(Ls, Rs):
    return [
        {"y_mm": y, "left_x_mm": L, "right_x_mm": R}
        for y, L, R in zip(YS, Ls, Rs)
    ]


def assert_gaps_in_band(plan, gmin, gmax):
    assert plan["feasible"] is True, plan["reasons"]
    for g in plan["gaps"]:
        assert gmin - 1e-6 <= g["left_gap_mm"] <= gmax + 1e-6, g
        assert gmin - 1e-6 <= g["right_gap_mm"] <= gmax + 1e-6, g
        assert g["left_gap_ok"] and g["right_gap_ok"]


def test_perfect_linear_edges_get_constant_min_gap_cuts():
    # Boundaries are exactly straight lines; the minimax solution hugs the
    # lower seam bound (gap_min = 3) on both sides.
    pts = _pts([300, 302, 304, 306, 308], [720, 718, 716, 714, 712])
    plan = plan_cuts(pts, W, D, 3.0, 8.0)
    assert_gaps_in_band(plan, 3.0, 8.0)
    assert plan["max_gap_mm"] == pytest.approx(3.0, abs=1e-6)
    left, right = plan["cuts"]["left"], plan["cuts"]["right"]
    # Endpoints lie on the two depth edges of the raw rectangle.
    assert left["endpoints"][0] == {"x_mm": 303.0, "y_mm": 0.0}
    assert left["endpoints"][1]["y_mm"] == 180.0
    assert left["endpoints"][1]["x_mm"] == pytest.approx(311.0, abs=1e-6)
    assert right["endpoints"][0]["x_mm"] == pytest.approx(717.0, abs=1e-6)
    assert right["endpoints"][1]["x_mm"] == pytest.approx(709.0, abs=1e-6)
    # Cut length is consistent with endpoint delta.
    assert left["cut_length_mm"] == pytest.approx(math.hypot(180, 8), abs=1e-3)


def test_noise_data_is_feasible_with_angled_cuts():
    pts = _pts([300, 304, 302, 306, 308], [720, 716, 719, 715, 712])
    plan = plan_cuts(pts, W, D, 3.0, 8.0)
    assert_gaps_in_band(plan, 3.0, 8.0)
    assert len(plan["gaps"]) == 5
    # The uneven edges force a visibly tilted left cut.
    assert plan["cuts"]["left"]["tilt_angle_deg"] > 0.5
    # Cuts stay ordered and inside the blank.
    for side in ("left", "right"):
        for ep in plan["cuts"][side]["endpoints"]:
            assert 0.0 <= ep["x_mm"] <= W
    assert plan["cuts"]["left"]["endpoints"][0]["x_mm"] < plan["cuts"]["right"]["endpoints"][0]["x_mm"]
    assert plan["cuts"]["left"]["endpoints"][1]["x_mm"] < plan["cuts"]["right"]["endpoints"][1]["x_mm"]


def test_jagged_edges_infeasible_with_quantified_reason():
    pts = _pts([300, 306, 298, 305, 300], [720, 714, 722, 715, 720])
    plan = plan_cuts(pts, W, D, 3.0, 8.0)
    assert plan["feasible"] is False
    assert plan["reasons"]
    joined = " ".join(plan["reasons"])
    assert "8.0" in joined  # quotes the allowed upper seam
    assert plan["diagnostics"]["left_best_max_gap_mm"] is not None
    assert plan["diagnostics"]["left_best_max_gap_mm"] > 8.0


def test_opening_too_narrow_reason():
    # Opening only 5mm while each side needs >= 3mm seams -> impossible.
    pts = _pts([500, 500, 500, 500, 500], [505, 505, 505, 505, 505])
    plan = plan_cuts(pts, W, D, 3.0, 8.0)
    assert plan["feasible"] is False
    assert any("净开口" in r for r in plan["reasons"])


def test_raw_width_overflow_reason():
    pts = _pts([990, 990, 990, 990, 990], [1200, 1200, 1200, 1200, 1200])
    plan = plan_cuts(pts, 1000.0, 180.0, 3.0, 8.0)
    assert plan["feasible"] is False
    assert any("超出毛料宽度" in r or "超出毛料" in r for r in plan["reasons"])


def test_old_piece_domain_forces_wider_seam_but_feasible():
    # Smooth edges whose unconstrained optimum is a constant 3mm seam.
    pts = _pts([300, 302, 304, 306, 308], [720, 718, 716, 714, 712])
    # Actual (rough) cuts sit inward, pinning the re-cut domain.
    old_piece = {
        "left": {"p": 306.0, "q": 306.0},
        "right": {"p": 714.0, "q": 714.0},
    }
    remnant = plan_cuts(pts, W, D, 3.0, 8.0, old_piece=old_piece)
    fresh = plan_cuts(pts, W, D, 3.0, 8.0)
    assert_gaps_in_band(remnant, 3.0, 8.0)
    assert_gaps_in_band(fresh, 3.0, 8.0)
    assert remnant["max_gap_mm"] == pytest.approx(6.0, abs=1e-6)
    assert fresh["max_gap_mm"] == pytest.approx(3.0, abs=1e-6)
    cmp = compare_seam(remnant, fresh)
    assert cmp["narrower"] == "new_slab"
    # The remnant plan respects the inward-only domain.
    lp = remnant["cuts"]["left"]["endpoints"]
    assert lp[0]["x_mm"] >= 306.0 - 1e-6
    assert lp[1]["x_mm"] >= 306.0 - 1e-6
    rp = remnant["cuts"]["right"]["endpoints"]
    assert rp[0]["x_mm"] <= 714.0 + 1e-6
    assert rp[1]["x_mm"] <= 714.0 + 1e-6


def test_old_piece_domain_can_make_plan_infeasible():
    pts = _pts([290, 294, 292, 296, 298], [730, 726, 729, 725, 722])
    old_piece = {
        "left": {"p": 312.0, "q": 312.0},
        "right": {"p": 708.0, "q": 708.0},
    }
    remnant = plan_cuts(pts, W, D, 3.0, 8.0, old_piece=old_piece)
    fresh = plan_cuts(pts, W, D, 3.0, 8.0)
    assert remnant["feasible"] is False
    assert fresh["feasible"] is True
    assert compare_seam(remnant, fresh)["narrower"] == "new_slab"


def test_normalize_actual_cuts_and_remnant_geometry():
    report = {
        "left_cut": {
            "p1": {"x_mm": 306.0, "y_mm": 0.0},
            "p2": {"x_mm": 304.0, "y_mm": 180.0},
        },
        "right_cut": {
            "p1": {"x_mm": 714.0, "y_mm": 0.0},
            "p2": {"x_mm": 716.0, "y_mm": 180.0},
        },
    }
    norm = normalize_actual_cuts(report["left_cut"], report["right_cut"], W, D)
    assert norm["left"]["p_at_y0_mm"] == 306.0
    assert norm["left"]["q_at_ydepth_mm"] == 304.0
    assert norm["right"]["p_at_y0_mm"] == 714.0
    assert norm["right"]["q_at_ydepth_mm"] == 716.0
    assert norm["old_piece"]["left"] == {"p": 306.0, "q": 304.0}
    rem = norm["remnant"]
    assert rem["center_cut_piece"]["area_mm2"] > 0
    assert rem["left_offcut"]["area_mm2"] > 0
    assert rem["right_offcut"]["area_mm2"] > 0
    # Areas partition the whole rectangle (within rounding).
    total = (
        rem["center_cut_piece"]["area_mm2"]
        + rem["left_offcut"]["area_mm2"]
        + rem["right_offcut"]["area_mm2"]
    )
    assert total == pytest.approx(W * D, abs=1.0)


def test_normalize_rejects_horizontal_cut():
    cut = {"p1": {"x_mm": 100.0, "y_mm": 90.0}, "p2": {"x_mm": 500.0, "y_mm": 90.0}}
    with pytest.raises(ValueError):
        normalize_actual_cuts(cut, cut, W, D)
