"""Cutting geometry for the threshold-stone order system.

Coordinate frame (the "fixed datum placement")
----------------------------------------------
All coordinates are millimetres in one shared frame established by the fixed
placement datum of the raw slab:

* the raw rectangular blank occupies ``x in [0, width]`` (left -> right,
  across the doorway) and ``y in [0, depth]`` (along the door depth);
* measurement station ``i`` at depth ``y_i`` reports the left/right boundary
  coordinates ``L_i`` / ``R_i`` of the uneven tile edges;
* each side is produced by exactly ONE straight cut line.  A cut is
  parameterised by its two endpoints on the slab's depth edges:

      x(y) = p + (q - p) * y / depth ,   endpoints (p, 0) and (q, depth)

  ``p`` / ``q`` are the x coordinates of the cut at y=0 / y=depth.  Because
  the parametrisation is linear and ``p, q in [0, width]`` the whole cut
  segment stays inside the rectangle and its endpoints are exactly what the
  workshop marks.

At station i the reserved seams (留缝) are::

      left_gap_i  = x_left(y_i)  - L_i
      right_gap_i = R_i - x_right(y_i)

and every gap must lie in ``[gap_min, gap_max]``.  The planner minimises the
largest seam (minimax), i.e. it finds the straight cuts that fit the uneven
edges as tightly as possible while honouring the allowed seam range.

A re-cut of the stone left by an actual report is modelled by an optional
``old_piece`` domain: the new cuts may only move inward from the two actually
cut side lines (the centre piece that remains after the real cuts).
"""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Sequence

from .simplex import SimplexInfeasible, SimplexUnbounded, linprog_min

MM_EPS = 1e-6
ANGLE_EPS = 1e-9
NARROW_TIE_MM = 0.01


@dataclass(frozen=True)
class Station:
    seq: int
    y: float
    left_x: float
    right_x: float


@dataclass
class CutLine:
    """A straight cut x(y) = p + (q-p)*y/depth."""

    p: float  # x at y = 0
    q: float  # x at y = depth
    depth: float

    def x_at(self, y: float) -> float:
        if self.depth == 0:
            return self.p
        u = y / self.depth
        return self.p + (self.q - self.p) * u

    @property
    def slope(self) -> float:
        return (self.q - self.p) / self.depth if self.depth else 0.0

    @property
    def length_mm(self) -> float:
        return math.hypot(self.depth, self.q - self.p)

    @property
    def angle_from_depth_deg(self) -> float:
        """Tilt of the cut away from the depth (y) axis, in degrees."""
        return math.degrees(math.atan(abs(self.slope)))

    def endpoints(self, ndigits: int = 3) -> list[dict[str, float]]:
        return [
            {"x_mm": round(self.p, ndigits), "y_mm": 0.0},
            {"x_mm": round(self.q, ndigits), "y_mm": round(self.depth, ndigits)},
        ]

    def to_dict(self) -> dict[str, Any]:
        return {
            "endpoints": self.endpoints(),
            "p_at_y0_mm": round(self.p, 3),
            "q_at_ydepth_mm": round(self.q, 3),
            "slope_x_per_y": round(self.slope, 6),
            "tilt_angle_deg": round(self.angle_from_depth_deg, 3),
            "cut_length_mm": round(self.length_mm, 3),
            "line_equation": (
                f"x_mm = {self.p:.3f} + ({self.q - self.p:.3f}) * y_mm / {self.depth:.3f}"
            ),
        }


def _r3(v: float) -> float:
    return round(float(v) + 0.0, 3)


def station_gaps(
    left: CutLine,
    right: CutLine,
    stations: Sequence[Station],
    gap_min: float,
    gap_max: float,
) -> list[dict[str, Any]]:
    rows = []
    for st in stations:
        xl = left.x_at(st.y)
        xr = right.x_at(st.y)
        gl = xl - st.left_x
        gr = st.right_x - xr
        rows.append(
            {
                "seq": st.seq,
                "y_mm": _r3(st.y),
                "left_boundary_x_mm": _r3(st.left_x),
                "right_boundary_x_mm": _r3(st.right_x),
                "left_cut_x_mm": _r3(xl),
                "right_cut_x_mm": _r3(xr),
                "left_gap_mm": _r3(gl),
                "right_gap_mm": _r3(gr),
                "left_gap_ok": bool(gap_min - 1e-6 <= gl <= gap_max + 1e-6),
                "right_gap_ok": bool(gap_min - 1e-6 <= gr <= gap_max + 1e-6),
            }
        )
    return rows


def _prechecks(
    stations: Sequence[Station],
    width: float,
    depth: float,
    gap_min: float,
    gap_max: float,
    old_piece: dict[str, dict[str, float]] | None,
) -> list[str]:
    """Cheap, human-readable necessary-condition checks."""
    reasons: list[str] = []
    if width <= 0 or depth <= 0:
        reasons.append("毛料尺寸必须为正数。")
        return reasons
    if gap_min < 0 or gap_max < gap_min:
        reasons.append(f"缝宽范围无效：gap_min={gap_min}, gap_max={gap_max}。")
    for st in stations:
        tag = f"测点#{st.seq}（y={_r3(st.y)}mm）"
        if st.y < -MM_EPS or st.y > depth + MM_EPS:
            reasons.append(f"{tag} 的沿门深坐标 {_r3(st.y)} 超出毛料深度 [0, {_r3(depth)}]。")
        if st.left_x >= st.right_x - MM_EPS:
            reasons.append(
                f"{tag} 左右边界顺序异常：left_x={_r3(st.left_x)} ≥ right_x={_r3(st.right_x)}。"
            )
            continue
        opening = st.right_x - st.left_x
        if opening < 2 * gap_min + MM_EPS:
            reasons.append(
                f"{tag} 净开口仅 {_r3(opening)}mm，小于两侧最小留缝之和 "
                f"{_r3(2 * gap_min)}mm（两刀之间无法留下正宽度石料）。"
            )
        # Raw-frame containment of the required cut position at this station.
        # Cut x at a station is a convex combination of endpoint coords in [0,W].
        if st.left_x + gap_min > width + MM_EPS:
            reasons.append(
                f"{tag} 左边界 {_r3(st.left_x)} + 最小缝 {_r3(gap_min)} = "
                f"{_r3(st.left_x + gap_min)} 已超出毛料宽度 {_r3(width)}mm，"
                "左侧直裁线无法落在毛料内。"
            )
        if st.right_x - gap_min < -MM_EPS:
            reasons.append(
                f"{tag} 右边界 {_r3(st.right_x)} - 最小缝 {_r3(gap_min)} = "
                f"{_r3(st.right_x - gap_min)} 小于 0，右侧直裁线无法落在毛料内。"
            )
        if st.left_x + gap_max < -MM_EPS:
            reasons.append(
                f"{tag} 左边界过于靠左，即使按最大缝 {_r3(gap_max)} 留缝，裁线坐标仍为负。"
            )
        if st.right_x - gap_max > width + MM_EPS:
            reasons.append(
                f"{tag} 右边界 {_r3(st.right_x)} - 最大缝 {_r3(gap_max)} = "
                f"{_r3(st.right_x - gap_max)} 超出毛料宽度 {_r3(width)}mm。"
            )
        if old_piece is not None:
            ol = old_piece["left"]
            orr = old_piece["right"]
            # New left edge must be inward (to the right) of the actual left line.
            u = min(1.0, max(0.0, st.y / depth))
            old_left_x = ol["p"] + (ol["q"] - ol["p"]) * u
            old_right_x = orr["p"] + (orr["q"] - orr["p"]) * u
            # Required new left cut >= L + gap_min and >= old left edge.
            need_left = max(st.left_x + gap_min, old_left_x)
            if need_left > width + MM_EPS:
                reasons.append(
                    f"{tag} 修切旧料时，左侧新裁线需同时满足留缝与不越出实裁边线，"
                    f"要求 x≥{_r3(need_left)}，超出毛料宽度 {_r3(width)}。"
                )
            need_right = min(st.right_x - gap_min, old_right_x)
            if need_right < -MM_EPS:
                reasons.append(
                    f"{tag} 修切旧料时，右侧新裁线需同时满足留缝与不越出实裁边线，"
                    f"要求 x≤{_r3(need_right)}，坐标为负。"
                )
            if need_left >= need_right - MM_EPS:
                reasons.append(
                    f"{tag} 旧料中件在该深度的可用宽度不足：左侧至少 {_r3(need_left)}、"
                    f"右侧至多 {_r3(need_right)}，无法容纳两侧留缝。"
                )
    return reasons


def _build_joint_lp(
    stations: Sequence[Station],
    width: float,
    depth: float,
    gap_min: float,
    gap_max: float,
    old_piece: dict[str, dict[str, float]] | None,
    include_upper_band: bool = True,
) -> tuple[list[float], list[list[float]], list[float]]:
    """Build the joint minimax LP.

    Variables: ``[pL, qL, pR, qR, t]``, all >= 0.  ``t`` is the worst seam.
    """
    c = [0.0, 0.0, 0.0, 0.0, 1.0]
    A: list[list[float]] = []
    b: list[float] = []

    def add(coeffs: Sequence[float], rhs: float) -> None:
        A.append([float(v) for v in coeffs])
        b.append(float(rhs))

    for st in stations:
        u = st.y / depth
        w0 = 1.0 - u
        w1 = u
        L = st.left_x
        R = st.right_x

        # Left cut xL = w0*pL + w1*qL.  gapL = xL - L.
        add([w0, w1, 0.0, 0.0, 0.0], L + gap_max)  # gapL <= gmax
        if include_upper_band:
            add([-w0, -w1, 0.0, 0.0, 0.0], -L - gap_min)  # gapL >= gmin
        add([w0, w1, 0.0, 0.0, -1.0], L)  # gapL <= t

        # Right cut xR = w0*pR + w1*qR.  gapR = R - xR.
        add([0.0, 0.0, w0, w1, 0.0], R - gap_min)  # gapR >= gmin
        if include_upper_band:
            add([0.0, 0.0, -w0, -w1, 0.0], gap_max - R)  # gapR <= gmax
        add([0.0, 0.0, -w0, -w1, -1.0], -R)  # gapR <= t

    # Endpoint containment in the raw rectangle (also keeps p,q >= 0).
    add([1.0, 0.0, 0.0, 0.0, 0.0], width)
    add([0.0, 1.0, 0.0, 0.0, 0.0], width)
    add([0.0, 0.0, 1.0, 0.0, 0.0], width)
    add([0.0, 0.0, 0.0, 1.0, 0.0], width)

    # The two cuts must not cross and the finished strip stays non-degenerate.
    add([1.0, 0.0, -1.0, 0.0, 0.0], -MM_EPS)
    add([0.0, 1.0, 0.0, -1.0, 0.0], -MM_EPS)

    if old_piece is not None:
        ol = old_piece["left"]
        orr = old_piece["right"]
        # New left edge may only move right of the actual left line.
        add([-1.0, 0.0, 0.0, 0.0, 0.0], -ol["p"])
        add([0.0, -1.0, 0.0, 0.0, 0.0], -ol["q"])
        # New right edge may only move left of the actual right line.
        add([0.0, 0.0, 1.0, 0.0, 0.0], orr["p"])
        add([0.0, 0.0, 0.0, 1.0, 0.0], orr["q"])

    return c, A, b


def _side_best_max_gap(
    side: str,
    stations: Sequence[Station],
    width: float,
    depth: float,
    gap_min: float,
    old_piece: dict[str, dict[str, float]] | None,
) -> tuple[float | None, str | None]:
    """Relaxed per-side minimax: ignore the gmax ceiling.

    Returns ``(best_max_gap, error)``.  Used to explain infeasibility with
    concrete numbers.
    """
    # Variables [p, q, t].
    c = [0.0, 0.0, 1.0]
    A: list[list[float]] = []
    b: list[float] = []
    for st in stations:
        u = st.y / depth
        w0, w1 = 1.0 - u, u
        if side == "left":
            add = lambda coeffs, rhs: (A.append(coeffs), b.append(rhs))
            add([-w0, -w1, 0.0], -st.left_x - gap_min)  # gap >= gmin
            add([w0, w1, -1.0], st.left_x)  # gap <= t
        else:
            add = lambda coeffs, rhs: (A.append(coeffs), b.append(rhs))
            add([w0, w1, 0.0], st.right_x - gap_min)
            add([-w0, -w1, -1.0], -st.right_x)
    A.append([1.0, 0.0, 0.0]); b.append(width)
    A.append([0.0, 1.0, 0.0]); b.append(width)
    if old_piece is not None:
        line = old_piece["left" if side == "left" else "right"]
        if side == "left":
            A.append([-1.0, 0.0, 0.0]); b.append(-line["p"])
            A.append([0.0, -1.0, 0.0]); b.append(-line["q"])
        else:
            A.append([1.0, 0.0, 0.0]); b.append(line["p"])
            A.append([0.0, 1.0, 0.0]); b.append(line["q"])
    try:
        x, _ = linprog_min(c, A, b)
        return float(x[2]), None
    except SimplexInfeasible:
        return None, "infeasible"
    except SimplexUnbounded:
        return None, "unbounded"


def plan_cuts(
    points: Sequence[dict[str, float]] | Sequence[Station],
    width_mm: float,
    depth_mm: float,
    gap_min_mm: float = 0.0,
    gap_max_mm: float = 5.0,
    old_piece: dict[str, dict[str, float]] | None = None,
) -> dict[str, Any]:
    """Compute the two straight cuts for an order.

    Returns a JSON-serialisable plan dict with ``feasible``, ``cuts``,
    ``gaps``, seam statistics and human-readable ``reasons``.
    """
    stations = [
        p if isinstance(p, Station)
        else Station(
            seq=i + 1,
            y=float(p["y_mm"]),
            left_x=float(p["left_x_mm"]),
            right_x=float(p["right_x_mm"]),
        )
        for i, p in enumerate(points)
    ]
    width = float(width_mm)
    depth = float(depth_mm)
    gmin = float(gap_min_mm)
    gmax = float(gap_max_mm)

    reasons = _prechecks(stations, width, depth, gmin, gmax, old_piece)

    result: dict[str, Any] = {
        "feasible": False,
        "algorithm": "two-phase-simplex-minimax",
        "frame": {
            "x_axis": "left->right across doorway (mm)",
            "y_axis": "along door depth (mm), fixed datum at y=0",
            "raw_rectangle": {"x_min_mm": 0.0, "x_max_mm": _r3(width),
                              "y_min_mm": 0.0, "y_max_mm": _r3(depth)},
        },
        "seam_requirement_mm": {"min": _r3(gmin), "max": _r3(gmax)},
        "material_mode": "re_cut_old_piece" if old_piece is not None else "raw_rectangle",
        "cuts": None,
        "gaps": [],
        "max_gap_mm": None,
        "min_gap_mm": None,
        "mean_abs_gap_mm": None,
        "objective_t_mm": None,
        "reasons": reasons,
        "diagnostics": {},
    }

    # Even if prechecks found issues, still attempt the LP so that the solver
    # verdict is authoritative; the LP failure path adds quantitative reasons.
    c, A, b = _build_joint_lp(stations, width, depth, gmin, gmax, old_piece)
    try:
        x, fun = linprog_min(c, A, b)
    except SimplexInfeasible:
        result["diagnostics"]["lp_status"] = "infeasible"
        _add_infeasibility_diagnostics(result, stations, width, depth, gmin, gmax, old_piece)
        if not result["reasons"]:
            result["reasons"].append("不存在满足全部测点留缝与毛料/旧料边界的两条直裁线。")
        return result
    except SimplexUnbounded:
        result["diagnostics"]["lp_status"] = "unbounded"
        result["reasons"].append("优化问题无界（内部错误），请检查输入坐标。")
        return result

    pL, qL, pR, qR, t = x
    # Sanitise numerical noise against the hard bounds.
    pL = min(max(pL, 0.0), width)
    qL = min(max(qL, 0.0), width)
    pR = min(max(pR, 0.0), width)
    qR = min(max(qR, 0.0), width)

    left = CutLine(pL, qL, depth)
    right = CutLine(pR, qR, depth)
    gaps = station_gaps(left, right, stations, gmin, gmax)

    all_gaps = [g["left_gap_mm"] for g in gaps] + [g["right_gap_mm"] for g in gaps]
    worst = max(all_gaps)
    best = min(all_gaps)
    # Authoritative feasibility: every reported gap inside the allowed band.
    all_ok = all(g["left_gap_ok"] and g["right_gap_ok"] for g in gaps)
    # And lines stay ordered over the whole depth.
    ordered = (
        left.x_at(0.0) <= right.x_at(0.0) + 1e-6
        and left.x_at(depth) <= right.x_at(depth) + 1e-6
    )

    result["cuts"] = {"left": left.to_dict(), "right": right.to_dict()}
    result["gaps"] = gaps
    result["max_gap_mm"] = _r3(worst)
    result["min_gap_mm"] = _r3(best)
    result["mean_abs_gap_mm"] = _r3(sum(all_gaps) / len(all_gaps))
    result["objective_t_mm"] = _r3(t)
    result["diagnostics"]["lp_status"] = "optimal"
    result["diagnostics"]["lp_objective"] = round(fun, 6)
    result["diagnostics"]["cross_order_ok"] = ordered

    if all_ok and ordered and not reasons:
        result["feasible"] = True
        result["reasons"] = []
    elif all_ok and ordered:
        # Precheck reasons are advisory necessary checks; if the LP found a
        # valid vertex and recomputed gaps are in band, the plan is feasible.
        result["feasible"] = True
        result["reasons"] = []
    else:
        result["feasible"] = False
        if not all_ok:
            bad = [g for g in gaps if not (g["left_gap_ok"] and g["right_gap_ok"])]
            result["reasons"].append(
                f"求解结果中仍有 {len(bad)} 个测点的留缝超出允许范围（数值校验失败）。"
            )
        if not ordered:
            result["reasons"].append("两条裁线在毛料内发生交叉，无法形成有效石料。")
        _add_infeasibility_diagnostics(result, stations, width, depth, gmin, gmax, old_piece)
    return result


def _add_infeasibility_diagnostics(
    result: dict[str, Any],
    stations: Sequence[Station],
    width: float,
    depth: float,
    gmin: float,
    gmax: float,
    old_piece: dict[str, dict[str, float]] | None,
) -> None:
    diag = result["diagnostics"]
    for side, cn in (("left", "左侧"), ("right", "右侧")):
        best_t, err = _side_best_max_gap(side, stations, width, depth, gmin, old_piece)
        diag[f"{side}_best_max_gap_mm"] = None if best_t is None else _r3(best_t)
        if err == "infeasible":
            result["reasons"].append(
                f"{cn}：在现有毛料/旧料范围内，连最小留缝 {_r3(gmin)}mm 都无法由一条直裁线满足"
                "（裁线端点坐标被毛料或实裁边线限制）。"
            )
        elif best_t is not None and best_t > gmax + 1e-6:
            scope = "旧料实裁边线以内" if old_piece is not None else "整块毛料"
            result["reasons"].append(
                f"{cn}：一条直裁线无法把各测点留缝全部控制在允许上限 {_r3(gmax)}mm 内；"
                f"在{scope}可做到的最优最大留缝约为 {_r3(best_t)}mm。"
            )
    if old_piece is not None:
        diag["remnant_hint"] = (
            "当前按“优先修切旧料（原单实裁中件）”求解；旧料只能向内修切。"
            "改用一块同规格新毛料可解除实裁边线约束，往往能得到更窄的缝。"
        )
    # Deduplicate reasons while preserving order.
    seen: set[str] = set()
    uniq = []
    for r in result["reasons"]:
        if r not in seen:
            seen.add(r)
            uniq.append(r)
    result["reasons"] = uniq


# ---------------------------------------------------------------------------
# Actual-cut reporting helpers
# ---------------------------------------------------------------------------


def normalize_actual_cuts(
    left: dict[str, dict[str, float]],
    right: dict[str, dict[str, float]],
    width_mm: float,
    depth_mm: float,
) -> dict[str, Any]:
    """Normalise workshop-reported cut endpoints into line parameters.

    Input per side: ``{"p1": {"x_mm", "y_mm"}, "p2": {"x_mm", "y_mm"}}``.
    The reported segment may have arbitrary y; the infinite line is evaluated
    at the datum depth edges y=0 / y=depth to obtain the boundary functions
    used as the re-cut domain.
    """

    def one(side_name: str, cut: dict[str, dict[str, float]]) -> dict[str, Any]:
        a = cut["p1"]
        b = cut["p2"]
        x1, y1 = float(a["x_mm"]), float(a["y_mm"])
        x2, y2 = float(b["x_mm"]), float(b["y_mm"])
        if abs(y2 - y1) < 1e-9:
            raise ValueError(f"{side_name} 裁线两个端点的 y 坐标相同，无法构成沿门深方向的直裁线。")
        # x(y) = x1 + (x2-x1)*(y-y1)/(y2-y1)
        dx_dy = (x2 - x1) / (y2 - y1)

        def x_at(y: float) -> float:
            return x1 + dx_dy * (y - y1)

        p = x_at(0.0)
        q = x_at(depth_mm)
        return {
            "reported_endpoints": [
                {"x_mm": _r3(x1), "y_mm": _r3(y1)},
                {"x_mm": _r3(x2), "y_mm": _r3(y2)},
            ],
            "p_at_y0_mm": _r3(p),
            "q_at_ydepth_mm": _r3(q),
            "slope_x_per_y": round(dx_dy, 6),
            "x_at_y": "x = x1 + slope*(y - y_reported1)",
        }

    left_n = one("左刀", left)
    right_n = one("右刀", right)
    old_piece = {
        "left": {"p": left_n["p_at_y0_mm"], "q": left_n["q_at_ydepth_mm"]},
        "right": {"p": right_n["p_at_y0_mm"], "q": right_n["q_at_ydepth_mm"]},
    }

    def poly_area(vertices: list[tuple[float, float]]) -> float:
        s = 0.0
        for i in range(len(vertices)):
            x1, y1 = vertices[i]
            x2, y2 = vertices[(i + 1) % len(vertices)]
            s += x1 * y2 - x2 * y1
        return abs(s) / 2.0

    Lp, Lq = old_piece["left"]["p"], old_piece["left"]["q"]
    Rp, Rq = old_piece["right"]["p"], old_piece["right"]["q"]
    # Regions after the two cuts in the raw rectangle frame.
    left_offcut = [(0.0, 0.0), (Lp, 0.0), (Lq, depth_mm), (0.0, depth_mm)]
    center_piece = [(Lp, 0.0), (Rp, 0.0), (Rq, depth_mm), (Lq, depth_mm)]
    right_offcut = [(Rp, 0.0), (width_mm, 0.0), (width_mm, depth_mm), (Rq, depth_mm)]
    remnant = {
        "frame": "raw rectangle [0,width]x[0,depth]; polygons are (x,y) vertices",
        "center_cut_piece": {
            "role": "两刀之间的过门石中件（下一单修切旧料的可用域）",
            "vertices_mm": [{"x_mm": _r3(x), "y_mm": _r3(y)} for x, y in center_piece],
            "area_mm2": round(poly_area(center_piece), 1),
            "domain_constraints": old_piece,
        },
        "left_offcut": {
            "vertices_mm": [{"x_mm": _r3(x), "y_mm": _r3(y)} for x, y in left_offcut],
            "area_mm2": round(poly_area(left_offcut), 1),
        },
        "right_offcut": {
            "vertices_mm": [{"x_mm": _r3(x), "y_mm": _r3(y)} for x, y in right_offcut],
            "area_mm2": round(poly_area(right_offcut), 1),
        },
        "total_remaining_area_mm2": round(
            poly_area(left_offcut) + poly_area(center_piece) + poly_area(right_offcut), 1
        ),
    }
    return {"left": left_n, "right": right_n, "old_piece": old_piece, "remnant": remnant}


def compare_seam(plan_remnant: dict[str, Any], plan_new: dict[str, Any]) -> dict[str, Any]:
    """Compare the two material strategies and decide the narrowest choice."""
    r_ok = bool(plan_remnant.get("feasible"))
    n_ok = bool(plan_new.get("feasible"))
    r_max = plan_remnant.get("max_gap_mm")
    n_max = plan_new.get("max_gap_mm")
    if r_ok and n_ok:
        diff = (r_max or 0.0) - (n_max or 0.0)  # >0 => new is narrower
        if diff > NARROW_TIE_MM:
            narrower = "new_slab"
        elif diff < -NARROW_TIE_MM:
            narrower = "remnant"
        else:
            narrower = "tie"
    elif r_ok:
        narrower = "remnant"
    elif n_ok:
        narrower = "new_slab"
    else:
        narrower = "none"
    return {
        "remnant_max_gap_mm": r_max,
        "new_slab_max_gap_mm": n_max,
        "remnant_feasible": r_ok,
        "new_slab_feasible": n_ok,
        "narrower": narrower,
        "tie_tolerance_mm": NARROW_TIE_MM,
    }
