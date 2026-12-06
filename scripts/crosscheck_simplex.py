"""Cross-check the hand-written simplex against scipy HiGHS.

Dev-only script: scipy is NOT a runtime dependency (requirements.txt only has
fastapi/uvicorn/pydantic).  Install with ``pip install scipy`` in the dev venv
and run:

    .venv/bin/python scripts/crosscheck_simplex.py

The random LPs are made bounded (explicit upper bounds) and feasible by
construction so the oracle comparison is meaningful.  The geometry LPs used by
the cutting planner are also compared directly.
"""

from __future__ import annotations

import random
import sys

sys.path.insert(0, ".")

import numpy as np
from scipy.optimize import linprog as scipy_linprog

from app.geometry import Station, _build_joint_lp
from app.simplex import SimplexInfeasible, SimplexUnbounded, linprog_min


def compare(name, c, A, b, tol_obj=1e-5, tol_viol=1e-7):
    A_np = np.array(A, dtype=float)
    b_np = np.array(b, dtype=float)
    c_np = np.array(c, dtype=float)
    mine_status = "ok"
    x_mine = f_mine = None
    try:
        x_mine, f_mine = linprog_min(c, A, b)
        viol = float(np.max(A_np @ np.array(x_mine) - b_np))
        if viol > tol_viol:
            raise AssertionError(f"{name}: my solution violates constraints by {viol:.3e}")
    except SimplexInfeasible:
        mine_status = "infeasible"
        viol = None
    except SimplexUnbounded:
        mine_status = "unbounded"

    res = scipy_linprog(c_np, A_ub=A_np, b_ub=b_np, bounds=(0, None), method="highs")
    sci_status = {0: "ok", 2: "infeasible", 3: "unbounded"}.get(res.status, f"status{res.status}")

    print(f"[{name}] mine={mine_status:11s} f={f_mine if f_mine is not None else '-':>12} "
          f"viol={viol if viol is not None else '-'} | scipy={sci_status:11s} f={res.fun if res.success else '-'}")

    if mine_status == "ok" and res.success:
        scale = max(1.0, abs(res.fun))
        assert abs(f_mine - res.fun) < tol_obj * scale, (name, f_mine, res.fun, x_mine, res.x)
    elif mine_status == "infeasible":
        # My phase-1 verdict must agree with a trustworthy oracle on bounded,
        # well-scaled LPs.
        assert res.status == 2, (name, "mine infeasible but scipy", res.status, res.message)
    return mine_status, sci_status


def geometry_cases() -> None:
    ys = [0, 45, 90, 135, 180]
    datasets = {
        "demo-noise-feasible": ([300, 304, 302, 306, 308], [720, 716, 719, 715, 712], 3, 8, None),
        "demo-jagged-infeasible": ([300, 306, 298, 305, 300], [720, 714, 722, 715, 720], 3, 8, None),
        "tight-band": ([300, 302, 301, 304, 305], [700, 698, 699, 696, 695], 2, 4, None),
        "wide-gaps": ([100, 110, 105, 115, 120], [900, 890, 895, 885, 880], 1, 20, None),
    }
    # Re-cut (old piece) domain that forces the left line inward.
    old_piece = {
        "left": {"p": 306.0, "q": 304.0},
        "right": {"p": 714.0, "q": 716.0},
    }
    for name, (Ls, Rs, gmin, gmax, _) in datasets.items():
        stations = [Station(i + 1, y, L, R) for i, (y, L, R) in enumerate(zip(ys, Ls, Rs))]
        c, A, b = _build_joint_lp(stations, 1000.0, 180.0, gmin, gmax, None)
        compare("geo-" + name, c, A, b)
        c2, A2, b2 = _build_joint_lp(stations, 1000.0, 180.0, gmin, gmax, old_piece)
        compare("geo-oldpiece-" + name, c2, A2, b2)


def random_bounded_lps(trials: int = 500) -> None:
    rng = random.Random(20261206)
    for t in range(trials):
        n = rng.randint(1, 6)
        m = rng.randint(1, 10)
        A = [[rng.uniform(-2.0, 2.0) for _ in range(n)] for _ in range(m)]
        x_star = [rng.uniform(0.0, 6.0) for _ in range(n)]
        slack = [rng.uniform(0.0, 8.0) for _ in range(m)]
        b = [sum(A[i][j] * x_star[j] for j in range(n)) + slack[i] for i in range(m)]
        # Explicit upper bounds keep every random LP bounded.
        for j in range(n):
            row = [0.0] * n
            row[j] = 1.0
            A.append(row)
            b.append(20.0)
        c = [rng.uniform(-2.0, 2.0) for _ in range(n)]
        compare(f"rand-{t}", c, A, b)
    print(f"random bounded cross-check passed ({trials} LPs)")


def main() -> None:
    geometry_cases()
    random_bounded_lps()
    print("ALL CROSS-CHECKS PASSED")


if __name__ == "__main__":
    main()
