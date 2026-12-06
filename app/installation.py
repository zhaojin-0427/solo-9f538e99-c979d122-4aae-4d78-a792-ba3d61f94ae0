"""Installation verification for a threshold stone that has already been cut.

The cutting order's planner only proves that the *planned* straight cuts fit
the tile edges at the measured stations.  After the workshop actually cuts
the stone, the installation crew needs a different guarantee:

* the evidence is the **actually cut side lines** (reported and normalised at
  report time), the **latest measurement version** of the tile edges and the
  seam band recorded on the order;
* between two measured stations the true tile edge is not assumed straight.
  Only a lateral-shift cap is honoured: over a door-depth run of ``dy`` mm the
  edge may move at most ``k * dy`` mm sideways, and *every* edge consistent
  with both the measurements and that cap must be accounted for;
* installation may only be signed off when, on both sides, the seam stays
  inside ``[gap_min, gap_max]`` over the *whole* door depth, not merely at
  the stations.

For stations at ``(y_i, a_i)`` on one side (``a_i`` is the measured tile-edge
x coordinate) and cap ``k`` (mm of lateral movement per mm of door depth),
any admissible edge position ``e(y)`` satisfies::

    a_i - k*|y - y_i| <= e(y) <= a_i + k*|y - y_i|      for every station i

so the tightest universal bounds on the edge are the cone envelopes

    edge_hi(y) = min_i (a_i + k*|y - y_i|)
    edge_lo(y) = max_i (a_i - k*|y - y_i|)

Both envelopes are piecewise linear.  Combined with the linear actual cut
``x_cut(y) = p + (q-p)*y/D`` they bound every seam the installation could
encounter; scanning the envelopes yields, per side, the stations that already
fail on hard evidence and the depth intervals where *some* admissible edge
would push the seam out of the allowed band.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Sequence

from .geometry import CutLine

MM_EPS = 1e-6
# Granularity of the envelope scan; interval boundaries are then refined by
# bisection, so the grid only controls the initial detection.
SCAN_STEP_MM = 0.1
BISECTION_EPS = 1e-6


@dataclass(frozen=True)
class Anchor:
    """One measured tile-edge station on one side."""

    seq: int
    y: float
    edge_x: float


def _r3(v: float) -> float:
    return round(float(v) + 0.0, 3)


# ---------------------------------------------------------------------------
# Hard preconditions (blockers -> installation is withheld)
# ---------------------------------------------------------------------------


def find_blockers(
    points: Sequence[dict[str, float]],
    depth_mm: float,
    old_piece: dict[str, dict[str, float]] | None,
    left_limit: float,
    right_limit: float,
) -> list[dict[str, Any]]:
    """Return blocker findings.  An empty list means verification may proceed.

    Covered cases required by the business rule:

    * a door-depth end (``y=0`` / ``y=D``) has no reading;
    * measurements contradict each other under the per-mm shift cap, or a
      station's left/right boundaries are geometrically invalid;
    * the actual cuts left no valid (non-degenerate) centre piece.
    """
    blockers: list[dict[str, Any]] = []

    if old_piece is None:
        blockers.append({
            "code": "no_actual_report",
            "message": "该裁单没有实裁记录，无法按实裁边线核验安装。",
        })
        return blockers

    if not points:
        blockers.append({
            "code": "no_measurement",
            "message": "最新测量版本没有任何测点，无法核验。",
        })
        return blockers

    depth = float(depth_mm)
    ys = sorted(float(p["y_mm"]) for p in points)
    y_first, y_last = ys[0], ys[-1]

    # Door-depth ends must carry a reading, otherwise the full-depth guarantee
    # cannot be made and the crew is told exactly which end to re-measure.
    if y_first > MM_EPS:
        blockers.append({
            "code": "missing_reading_at_y0",
            "message": (
                f"门深基准端 y=0 缺少测点读数（现有最早测点 y={_r3(y_first)}mm），"
                "无法保证该端安装合格，请先补测该深度段。"
            ),
            "segments_mm": [[0.0, _r3(y_first)]],
        })
    if depth - y_last > MM_EPS:
        blockers.append({
            "code": "missing_reading_at_ydepth",
            "message": (
                f"门深末端 y={_r3(depth)}mm 缺少测点读数（现有最晚测点 y={_r3(y_last)}mm），"
                "无法保证该端安装合格，请先补测该深度段。"
            ),
            "segments_mm": [[_r3(y_last), _r3(depth)]],
        })

    # Per-station geometric sanity.
    for p in points:
        seq = int(p.get("seq", 0)) or 0
        if float(p["left_x_mm"]) >= float(p["right_x_mm"]) - MM_EPS:
            blockers.append({
                "code": "invalid_station",
                "message": (
                    f"测点（y={_r3(p['y_mm'])}mm）左右边界顺序异常："
                    f"left_x={_r3(p['left_x_mm'])} ≥ right_x={_r3(p['right_x_mm'])}，"
                    "测点互相矛盾，请重新测量。"
                ),
                "segments_mm": [[_r3(p["y_mm"]), _r3(p["y_mm"])]],
                "seq": seq,
            })

    # Consistency with the lateral-shift cap, checked per side on stations
    # adjacent in door depth.  Adjacent-pair consistency implies every pair by
    # the triangle inequality; duplicate y with different values fails here too.
    for side, limit, key, cn in (
        ("left", left_limit, "left_x_mm", "左侧"),
        ("right", right_limit, "right_x_mm", "右侧"),
    ):
        ordered = sorted(points, key=lambda p: float(p["y_mm"]))
        for prev, cur in zip(ordered, ordered[1:]):
            dy = abs(float(cur["y_mm"]) - float(prev["y_mm"]))
            dx = abs(float(cur[key]) - float(prev[key]))
            allowance = float(limit) * dy
            if dx > allowance + MM_EPS:
                blockers.append({
                    "code": "measurements_contradict_shift_cap",
                    "message": (
                        f"{cn}测点在 y={_r3(prev['y_mm'])}mm 与 y={_r3(cur['y_mm'])}mm 之间"
                        f"横移 {_r3(dx)}mm，但按每毫米最多横移 {_r3(limit)}mm 计算"
                        f"该深度段只允许 {_r3(allowance)}mm；测点互相矛盾，没有任何边线能同时满足，"
                        "请现场复核这两个测点。"
                    ),
                    "segments_mm": [
                        [_r3(min(float(prev["y_mm"]), float(cur["y_mm"]))),
                         _r3(max(float(prev["y_mm"]), float(cur["y_mm"])))]
                    ],
                    "side": side,
                    "observed_shift_mm": _r3(dx),
                    "allowed_shift_mm": _r3(allowance),
                })

    # The actual cuts must leave a non-degenerate centre piece.  Two straight
    # lines are ordered over the whole depth iff they are ordered at both ends.
    lp = float(old_piece["left"]["p"])
    lq = float(old_piece["left"]["q"])
    rp = float(old_piece["right"]["p"])
    rq = float(old_piece["right"]["q"])
    if lp >= rp - MM_EPS or lq >= rq - MM_EPS:
        blockers.append({
            "code": "no_valid_center_piece",
            "message": (
                "实裁两刀在门深端交叉或退化（y=0 处左右刀 x 分别为 "
                f"{_r3(lp)} / {_r3(rp)}；y={_r3(depth)} 处为 {_r3(lq)} / {_r3(rq)}），"
                "未留下有效的实裁中件，不能作为安装依据。"
            ),
        })

    return blockers


# ---------------------------------------------------------------------------
# Cone envelopes and per-side verification
# ---------------------------------------------------------------------------


def _anchors(points: Sequence[dict[str, float]], key: str) -> list[Anchor]:
    out: list[Anchor] = []
    seen: set[float] = set()
    for i, p in enumerate(points, start=1):
        y = float(p["y_mm"])
        if y in seen:
            continue
        seen.add(y)
        out.append(Anchor(seq=i, y=y, edge_x=float(p[key])))
    return sorted(out, key=lambda a: a.y)


def _make_envelopes(anchors: Sequence[Anchor], limit: float):
    """Return the tightest admissible upper/lower edge-position functions.

    At a measured station the edge position is known exactly, so the envelope
    is pinned there even though another station's (very loose) cone would
    otherwise widen it beyond the reading.
    """
    at_station = {a.y: a.edge_x for a in anchors}

    def edge_hi(y: float) -> float:
        if y in at_station:
            return at_station[y]
        return min(a.edge_x + limit * abs(y - a.y) for a in anchors)

    def edge_lo(y: float) -> float:
        if y in at_station:
            return at_station[y]
        return max(a.edge_x - limit * abs(y - a.y) for a in anchors)

    return edge_hi, edge_lo


def _scan_grid(depth: float, anchors: Sequence[Anchor]) -> list[float]:
    n = max(1, int(depth / SCAN_STEP_MM) + 1)
    ys = [depth * i / n for i in range(n + 1)]
    ys.extend(a.y for a in anchors)
    ys.extend([0.0, depth])
    return sorted(set(round(y, 9) for y in ys))


def _bisect_root(y_a: float, y_b: float, flag) -> float:
    """Refine the boundary y where the boolean ``flag`` flips, to ~1e-6.

    ``y_a`` and ``y_b`` must bracket one transition (their flags differ);
    either orientation is accepted.
    """
    lo, hi = sorted((y_a, y_b))
    flo, fhi = flag(lo), flag(hi)
    if flo == fhi:
        # No transition inside the bracket; return the end on the flagged side.
        return hi if fhi else lo
    for _ in range(60):
        mid = (lo + hi) / 2.0
        if flag(mid) == flo:
            lo = mid
        else:
            hi = mid
        if hi - lo <= BISECTION_EPS:
            break
    return (lo + hi) / 2.0


def _collect_intervals(grid: list[float], flag, peak_value) -> list[dict[str, Any]]:
    """Merge contiguous flagged grid cells into depth intervals.

    The flag is a continuous piecewise-linear condition, so each grid cell is
    classified by its midpoint; a flagged cell's transition points are then
    refined by bisection against the neighbouring unflagged cell.  This stays
    correct when the condition holds over an entire cell or starts/ends
    exactly at an anchor station.
    """
    flagged_cells: list[tuple[int, float, float]] = []
    for i in range(len(grid) - 1):
        y0, y1 = grid[i], grid[i + 1]
        if flag((y0 + y1) / 2.0):
            flagged_cells.append((i, y0, y1))

    intervals: list[dict[str, Any]] = []
    group: list[tuple[int, float, float]] = []

    def flush(cells: list[tuple[int, float, float]]) -> None:
        if not cells:
            return
        first_i, first_lo, _ = cells[0]
        _, _, last_hi = cells[-1]
        y_from, y_to = first_lo, last_hi
        if first_i > 0:
            # Bracket: previous cell's upper edge (unflagged) -> this cell's
            # lower edge (flagged).
            y_from = _bisect_root(grid[first_i - 1], first_lo, flag)
        last_i = cells[-1][0]
        if last_i + 2 < len(grid):
            # Bracket: flagged cell's upper edge -> next cell's upper edge.
            y_to = _bisect_root(grid[last_i + 1], grid[last_i + 2], flag)
        # Locate the worst value on a fine sample of the refined interval.
        n = max(8, int((y_to - y_from) / (SCAN_STEP_MM / 2.0)) + 1)
        samples = [y_from + (y_to - y_from) * j / n for j in range(n + 1)]
        peak_y = max(samples, key=peak_value)
        intervals.append({
            "y_from_mm": _r3(y_from),
            "y_to_mm": _r3(y_to),
            "peak_gap_mm": _r3(peak_value(peak_y)),
            "peak_at_y_mm": _r3(peak_y),
        })

    for cell in flagged_cells:
        if group and cell[0] != group[-1][0] + 1:
            flush(group)
            group = []
        group.append(cell)
    flush(group)
    return intervals


def verify_side(
    side: str,
    points: Sequence[dict[str, float]],
    cut: CutLine,
    limit: float,
    depth: float,
    gap_min: float,
    gap_max: float,
) -> dict[str, Any]:
    """Verify one side: hard station failures + admissible risk intervals."""
    key = "left_x_mm" if side == "left" else "right_x_mm"
    cn = "左侧" if side == "left" else "右侧"
    anchors = _anchors(points, key)
    edge_hi, edge_lo = _make_envelopes(anchors, float(limit))

    if side == "left":
        # Left seam = cut - edge.  Edge as far right as possible minimises the
        # seam; edge as far left as possible maximises it.
        gap_smallest = lambda y: cut.x_at(y) - edge_hi(y)
        gap_largest = lambda y: cut.x_at(y) - edge_lo(y)
    else:
        # Right seam = edge - cut.
        gap_smallest = lambda y: edge_lo(y) - cut.x_at(y)
        gap_largest = lambda y: edge_hi(y) - cut.x_at(y)

    # Hard evidence: gaps at the actually measured stations.
    measured_stations: list[dict[str, Any]] = []
    measured_violations: list[dict[str, Any]] = []
    for p in points:
        y = float(p["y_mm"])
        edge_x = float(p[key])
        cut_x = cut.x_at(y)
        gap = cut_x - edge_x if side == "left" else edge_x - cut_x
        if gap < gap_min - MM_EPS:
            violation = "gap_too_small"
        elif gap > gap_max + MM_EPS:
            violation = "gap_too_big"
        else:
            violation = None
        row = {
            "seq": int(p.get("seq", 0)) or 0,
            "y_mm": _r3(y),
            "tile_edge_x_mm": _r3(edge_x),
            "actual_cut_x_mm": _r3(cut_x),
            "gap_mm": _r3(gap),
            "gap_ok": violation is None,
            "violation": violation,
        }
        measured_stations.append(row)
        if violation is not None:
            measured_violations.append(row)

    # Possible violations between stations: every admissible edge counts.
    grid = _scan_grid(depth, anchors)
    big_intervals = _collect_intervals(
        grid,
        flag=lambda y: gap_largest(y) > gap_max + MM_EPS,
        peak_value=gap_largest,
    )
    for item in big_intervals:
        item["kind"] = "gap_too_big_risk"
        item["message"] = (
            f"{cn}门深 {item['y_from_mm']}~{item['y_to_mm']}mm 段内，"
            f"存在符合全部实测与横移上限（{_r3(limit)}mm/mm）的地砖边线，"
            f"会使留缝超过允许上限 {_r3(gap_max)}mm（最坏可达约 {item['peak_gap_mm']}mm）。"
        )
    small_intervals = _collect_intervals(
        grid,
        flag=lambda y: gap_smallest(y) < gap_min - MM_EPS,
        peak_value=lambda y: -gap_smallest(y),  # track the tightest seam as peak
    )
    for item in small_intervals:
        item["peak_gap_mm"] = _r3(-item["peak_gap_mm"])
        item["kind"] = "gap_too_small_risk"
        item["message"] = (
            f"{cn}门深 {item['y_from_mm']}~{item['y_to_mm']}mm 段内，"
            f"存在符合全部实测与横移上限（{_r3(limit)}mm/mm）的地砖边线，"
            f"会使留缝小于允许下限 {_r3(gap_min)}mm（最紧可到约 {item['peak_gap_mm']}mm）。"
        )
    risk_intervals = sorted(
        big_intervals + small_intervals, key=lambda d: (d["y_from_mm"], d["kind"])
    )

    return {
        "side": side,
        "limit_mm_per_mm": float(limit),
        "measured_stations": measured_stations,
        "measured_violations": measured_violations,
        "risk_intervals": risk_intervals,
        "passes_full_depth": not measured_violations and not risk_intervals,
    }


def _merge_segments(segments: Sequence[Sequence[float]]) -> list[list[float]]:
    if not segments:
        return []
    ordered = sorted(([float(a), float(b)] for a, b in segments), key=lambda s: s[0])
    merged = [ordered[0]]
    for a, b in ordered[1:]:
        if a <= merged[-1][1] + MM_EPS:
            merged[-1][1] = max(merged[-1][1], b)
        else:
            merged.append([a, b])
    return [[_r3(a), _r3(b)] for a, b in merged]


def verify_installation(
    *,
    order: dict[str, Any],
    points: Sequence[dict[str, float]],
    measurement_version: int,
    old_piece: dict[str, dict[str, float]] | None,
    left_limit: float,
    right_limit: float,
) -> dict[str, Any]:
    """Full installation verification against actual cuts + latest points."""
    depth = float(order["raw_depth_mm"])
    gmin = float(order["gap_min_mm"])
    gmax = float(order["gap_max_mm"])

    blockers = find_blockers(points, depth, old_piece, left_limit, right_limit)

    sides: dict[str, Any] = {}
    if old_piece is not None and points:
        left_cut = CutLine(
            float(old_piece["left"]["p"]), float(old_piece["left"]["q"]), depth
        )
        right_cut = CutLine(
            float(old_piece["right"]["p"]), float(old_piece["right"]["q"]), depth
        )
        sides["left"] = verify_side(
            "left", points, left_cut, left_limit, depth, gmin, gmax
        )
        sides["right"] = verify_side(
            "right", points, right_cut, right_limit, depth, gmin, gmax
        )

    # Re-measurement advice: uncovered ends + every risky/contradicting span.
    advice_segments: list[list[float]] = []
    for b in blockers:
        advice_segments.extend(b.get("segments_mm", []))
    for side_result in sides.values():
        for interval in side_result["risk_intervals"]:
            advice_segments.append([interval["y_from_mm"], interval["y_to_mm"]])
    remeasure_segments = _merge_segments(advice_segments)

    installable = (
        not blockers
        and bool(sides)
        and all(s["passes_full_depth"] for s in sides.values())
    )

    actual_lines_summary = None
    if old_piece is not None:
        actual_lines_summary = {
            "left": {"p_at_y0_mm": _r3(old_piece["left"]["p"]),
                     "q_at_ydepth_mm": _r3(old_piece["left"]["q"])},
            "right": {"p_at_y0_mm": _r3(old_piece["right"]["p"]),
                      "q_at_ydepth_mm": _r3(old_piece["right"]["q"])},
        }

    return {
        "order_id": order["id"],
        "order_code": order["code"],
        "installable": installable,
        "depth_mm": _r3(depth),
        "seam_requirement_mm": {"min": _r3(gmin), "max": _r3(gmax)},
        "measurement_version": int(measurement_version),
        "lateral_shift_limit_mm_per_mm": {
            "left": float(left_limit),
            "right": float(right_limit),
        },
        "actual_lines": actual_lines_summary,
        "blockers": blockers,
        "remeasure_advice": {
            "needed": bool(remeasure_segments) or bool(blockers),
            "depth_segments_mm": remeasure_segments,
            "reason": (
                "请沿门深补测/复核上述深度段后重新核验；补测点照常入账生成新测量版本。"
                if remeasure_segments or blockers
                else "两侧全深均可保证留缝合格，无需补测。"
            ),
        },
        "sides": sides,
    }
