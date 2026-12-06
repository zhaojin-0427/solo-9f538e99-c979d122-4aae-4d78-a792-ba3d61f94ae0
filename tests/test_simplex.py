"""Unit tests for the hand-written two-phase simplex."""

import pytest

from app.simplex import SimplexInfeasible, SimplexUnbounded, linprog_min


def test_min_with_upper_bound_origin_optimal():
    # min x  s.t. x <= 5, x >= 0  -> x = 0
    x, f = linprog_min([1.0], [[1.0]], [5.0])
    assert x[0] == pytest.approx(0.0, abs=1e-9)
    assert f == pytest.approx(0.0, abs=1e-9)


def test_min_negative_cost_pushes_to_bound():
    # min -x  s.t. x <= 5 -> x = 5, f = -5
    x, f = linprog_min([-1.0], [[1.0]], [5.0])
    assert x[0] == pytest.approx(5.0, abs=1e-8)
    assert f == pytest.approx(-5.0, abs=1e-8)


def test_negative_rhs_forces_artificial_phase():
    # min t  s.t. x >= 3 (-x <= -3), x <= 10, t >= x (x - t <= 0)
    # Variables [x, t].  Optimum x=3, t=3.
    c = [0.0, 1.0]
    A = [[-1.0, 0.0], [1.0, 0.0], [1.0, -1.0]]
    b = [-3.0, 10.0, 0.0]
    x, f = linprog_min(c, A, b)
    assert x[0] == pytest.approx(3.0, abs=1e-7)
    assert x[1] == pytest.approx(3.0, abs=1e-7)
    assert f == pytest.approx(3.0, abs=1e-7)


def test_infeasible_detection():
    # x >= 10 (-x <= -10) and x <= 3 -> infeasible.
    with pytest.raises(SimplexInfeasible):
        linprog_min([1.0], [[-1.0], [1.0]], [-10.0, 3.0])


def test_unbounded_detection():
    # min -x with no effective upper bound and no constraints rows would be
    # handled separately; here a constraint that does not bound x in the
    # improving direction: min -x s.t. x - y <= 0 with y free? y is >=0...
    # Use min -x s.t. -x + y <= 1 with x,y>=0: direction x=t,y=0 gives
    # -t <= 1 always -> objective -t unbounded.
    with pytest.raises(SimplexUnbounded):
        linprog_min([-1.0, 0.0], [[-1.0, 1.0]], [1.0])


def test_two_variable_fit_matches_analytic():
    # Minimax line fit for boundary points B = [10, 12, 10] at u = 0, .5, 1
    # with non-negative gaps g_i = x(u_i) - B_i and t = max(g_i).
    # Symmetric optimum p = q = 12 -> end gaps 2, middle gap 0 -> t = 2.
    c = [0.0, 0.0, 1.0]
    A = [
        [1.0, 0.0, -1.0],    # g_end0 = p - 10 <= t
        [0.5, 0.5, -1.0],    # g_mid  = .5p+.5q - 12 <= t
        [0.0, 1.0, -1.0],    # g_end1 = q - 10 <= t
        [-1.0, 0.0, 0.0],    # p >= 10
        [-0.5, -0.5, 0.0],   # .5p + .5q >= 12
        [0.0, -1.0, 0.0],    # q >= 10
        [1.0, 0.0, 0.0],     # p <= 100
        [0.0, 1.0, 0.0],     # q <= 100
    ]
    b = [10.0, 12.0, 10.0, -10.0, -12.0, -10.0, 100.0, 100.0]
    x, f = linprog_min(c, A, b)
    assert x[0] == pytest.approx(12.0, abs=1e-6)
    assert x[1] == pytest.approx(12.0, abs=1e-6)
    assert f == pytest.approx(2.0, abs=1e-6)
