"""Pure-Python two-phase simplex LP solver.

Only supports the form needed by the cutting planner:

    minimize   c^T x
    subject to A_ub @ x <= b_ub
               x >= 0

The implementation is intentionally small and deterministic (Bland's rule) so
the cutting geometry has no heavy third-party solver dependency.  It is
cross-checked against scipy.optimize.linprog in ``scripts/crosscheck_simplex.py``
during development.
"""

from __future__ import annotations

from typing import Sequence

EPS = 1e-9
PIVOT_EPS = 1e-12
ENTER_EPS = 1e-8
RATIO_EPS = 1e-10
# Canonical tableau RHS values must be non-negative; only floating-point
# residue (typically ~1e-12 relative) may appear slightly negative.
NEG_RHS_TOL = 1e-8


class SimplexError(RuntimeError):
    """Base class for simplex failures."""


class SimplexInfeasible(SimplexError):
    """The LP has no feasible solution."""


class SimplexUnbounded(SimplexError):
    """The LP objective is unbounded below."""


def _row_sub(row: list[float], factor: float, pivot: Sequence[float]) -> list[float]:
    if factor == 0.0:
        return row
    for j in range(len(row)):
        row[j] -= factor * pivot[j]
    return row


def _pivot(
    rows: list[list[float]],
    obj: list[float],
    basis: list[int],
    r: int,
    c: int,
    m: int,
) -> None:
    pivot_row = rows[r]
    pivot = pivot_row[c]
    if abs(pivot) < PIVOT_EPS:
        raise SimplexError(f"cannot pivot on near-zero element {pivot!r}")
    inv = 1.0 / pivot
    for j in range(len(pivot_row)):
        pivot_row[j] *= inv

    for i in range(m):
        if i == r:
            continue
        factor = rows[i][c]
        if abs(factor) > PIVOT_EPS:
            _row_sub(rows[i], factor, pivot_row)

    factor = obj[c]
    if abs(factor) > PIVOT_EPS:
        _row_sub(obj, factor, pivot_row)

    basis[r] = c


def _run_phase(
    rows: list[list[float]],
    obj: list[float],
    basis: list[int],
    m: int,
    eligible: Sequence[int],
) -> str:
    """Run simplex with the tableau convention used here.

    The objective row is initialised as ``-c`` (equation
    ``z + obj_j * var_j = rhs``).  For a minimisation a non-basic column is
    improving when its objective coefficient is positive.  Bland's rule is
    used for both entering and leaving choices.
    """
    width = len(obj)
    while True:
        enter = -1
        for j in eligible:  # eligible is expected sorted ascending (Bland)
            if 0 <= j < width and obj[j] > ENTER_EPS:
                enter = j
                break
        if enter == -1:
            return "optimal"

        leave = -1
        best_ratio = float("inf")
        for i in range(m):
            aij = rows[i][enter]
            if aij <= PIVOT_EPS:
                continue
            rhs = rows[i][-1]
            if rhs < -NEG_RHS_TOL:
                # A genuinely negative canonical RHS means the basis drifted;
                # such a row cannot be the leaving row for a feasible pivot.
                continue
            # Treat tiny negative floating residue as zero (degenerate row).
            rhs_eff = rhs if rhs > 0.0 else 0.0
            ratio = rhs_eff / aij
            if ratio < best_ratio - RATIO_EPS:
                best_ratio = ratio
                leave = i
            elif abs(ratio - best_ratio) <= RATIO_EPS:
                # Bland tie-break: leave the row whose basic variable is smallest.
                if leave == -1 or basis[i] < basis[leave]:
                    leave = i
        if leave == -1:
            return "unbounded"

        _pivot(rows, obj, basis, leave, enter, m)


def linprog_min(
    c: Sequence[float],
    A_ub: Sequence[Sequence[float]],
    b_ub: Sequence[float],
) -> tuple[list[float], float]:
    """Solve ``min c·x`` with ``A_ub x <= b_ub`` and ``x >= 0``.

    Returns ``(x, fun)`` where ``fun`` is the objective value at the optimum.
    Raises :class:`SimplexInfeasible` / :class:`SimplexUnbounded`.
    """
    n = len(c)
    m = len(b_ub)
    if m == 0:
        # No constraints: the origin is optimal when all costs are non-negative.
        if any(ci < -EPS for ci in c):
            raise SimplexUnbounded("objective has negative cost with no constraints")
        x = [0.0] * n
        return x, 0.0
    if len(A_ub) != m or any(len(row) != n for row in A_ub):
        raise SimplexError("malformed LP dimensions")

    negative_rows = [i for i in range(m) if float(b_ub[i]) < 0.0]
    k = len(negative_rows)
    nv = n + m + k  # original + slack + artificial columns
    width = nv + 1  # plus RHS column

    rows: list[list[float]] = []
    basis: list[int] = [0] * m
    art_cols: set[int] = set()
    art_next = n + m

    for i in range(m):
        row = [0.0] * width
        bi = float(b_ub[i])
        if bi >= 0.0:
            for j in range(n):
                row[j] = float(A_ub[i][j])
            row[n + i] = 1.0  # slack
            row[-1] = bi
            basis[i] = n + i
        else:
            # Multiply the equality ``A x + s = b`` by -1 so RHS > 0, then
            # add an artificial variable with a +1 column as the initial basis.
            for j in range(n):
                row[j] = -float(A_ub[i][j])
            row[n + i] = -1.0  # slack column flips sign
            ac = art_next
            art_next += 1
            row[ac] = 1.0
            row[-1] = -bi
            basis[i] = ac
            art_cols.add(ac)
        rows.append(row)

    # ---- Phase 1: minimise sum of artificial variables ---------------------
    obj1 = [0.0] * width
    for ac in art_cols:
        obj1[ac] = -1.0  # objective coefficients c1 = +1 on artificials -> row -c1
    for i in range(m):
        bc = basis[i]
        factor = obj1[bc]
        if abs(factor) > EPS:
            _row_sub(obj1, factor, rows[i])

    phase1_eligible = list(range(nv))
    status = _run_phase(rows, obj1, basis, m, phase1_eligible)
    if status == "unbounded":
        # Phase 1 objective (sum of artificials >= 0) cannot be unbounded below.
        raise SimplexError("phase 1 reported unbounded (internal error)")

    phase1_value = obj1[-1]
    if phase1_value > 1e-6 * max(1.0, max(abs(float(b)) for b in b_ub)):
        raise SimplexInfeasible(
            f"phase 1 could not drive artificial variables to zero (w={phase1_value:.6g})"
        )

    # ---- Drive any still-basic artificial out of the basis -----------------
    redundant_rows: list[int] = []
    for i in range(m):
        if basis[i] not in art_cols:
            continue
        moved = False
        for j in range(n + m):  # real variables and slacks only
            if abs(rows[i][j]) > 1e-10:
                _pivot(rows, obj1, basis, i, j, m)
                moved = True
                break
        if not moved:
            # Row is 0 = 0 with an artificial at zero: redundant.
            redundant_rows.append(i)

    if redundant_rows:
        keep = [i for i in range(m) if i not in set(redundant_rows)]
        rows = [rows[i] for i in keep]
        basis = [basis[i] for i in keep]
        m = len(rows)

    # ---- Phase 2: original objective ---------------------------------------
    obj2 = [0.0] * width
    for j in range(n):
        obj2[j] = -float(c[j])
    for i in range(m):
        bc = basis[i]
        factor = obj2[bc]
        if abs(factor) > EPS:
            _row_sub(obj2, factor, rows[i])

    real_eligible = list(range(n + m))  # never enter an artificial column
    status = _run_phase(rows, obj2, basis, m, real_eligible)
    if status == "unbounded":
        raise SimplexUnbounded("LP is unbounded")

    x = [0.0] * n
    for i in range(m):
        bc = basis[i]
        if bc < n:
            val = rows[i][-1]
            x[bc] = max(0.0, val) if abs(val) < 1e-7 else val

    fun = sum(float(c[j]) * x[j] for j in range(n))
    return x, fun
