"""Tests for whoops.analysis.ridge — Gaussian elimination, ridge fit, LOOCV."""

from __future__ import annotations

import math
import random
import unittest

from whoops.analysis.ridge import loocv_error, ridge_fit, ridge_with_loocv, solve


def _make_synthetic(seed: int = 42, n: int = 60, sigma: float = 0.5):
    """y = 10 + X @ [3, -2, 0.5, 0] + N(0, sigma); deterministic via seed."""
    rng = random.Random(seed)
    true_beta = [3.0, -2.0, 0.5, 0.0]
    intercept = 10.0
    x, y = [], []
    for _ in range(n):
        row = [rng.gauss(0.0, 1.0) for _ in range(len(true_beta))]
        x.append(row)
        y.append(intercept + sum(b * v for b, v in zip(true_beta, row)) + rng.gauss(0.0, sigma))
    return x, y, [intercept] + true_beta


class TestSolve(unittest.TestCase):
    def test_known_2x2_system(self):
        # 2x + y = 5 ; x + 3y = 10  ->  x = 1, y = 3
        x = solve([[2.0, 1.0], [1.0, 3.0]], [5.0, 10.0])
        self.assertAlmostEqual(x[0], 1.0, places=10)
        self.assertAlmostEqual(x[1], 3.0, places=10)

    def test_known_3x3_system(self):
        a = [[1.0, 2.0, 3.0], [0.0, 1.0, 4.0], [5.0, 6.0, 0.0]]
        expected = [2.0, -1.0, 1.5]
        b = [sum(a[i][j] * expected[j] for j in range(3)) for i in range(3)]
        got = solve(a, b)
        for g, e in zip(got, expected):
            self.assertAlmostEqual(g, e, places=9)

    def test_identity_matrix(self):
        b = [7.0, -3.0, 0.25]
        eye = [[1.0 if i == j else 0.0 for j in range(3)] for i in range(3)]
        self.assertEqual(solve(eye, b), b)

    def test_requires_pivoting(self):
        # Leading zero forces a row swap; without partial pivoting this fails.
        a = [[0.0, 1.0], [1.0, 0.0]]
        x = solve(a, [3.0, 4.0])
        self.assertAlmostEqual(x[0], 4.0, places=10)
        self.assertAlmostEqual(x[1], 3.0, places=10)

    def test_singular_matrix_raises(self):
        with self.assertRaises(ValueError):
            solve([[1.0, 2.0], [2.0, 4.0]], [1.0, 2.0])

    def test_does_not_mutate_inputs(self):
        a = [[2.0, 1.0], [1.0, 3.0]]
        b = [5.0, 10.0]
        a_copy = [row[:] for row in a]
        b_copy = b[:]
        solve(a, b)
        self.assertEqual(a, a_copy)
        self.assertEqual(b, b_copy)


class TestRidgeFit(unittest.TestCase):
    def test_lam_zero_equals_ols_exactly_determined(self):
        # Two points, one feature: line through (0, 2) and (1, 5) is y = 2 + 3x.
        x = [[0.0], [1.0]]
        y = [2.0, 5.0]
        beta = ridge_fit(x, y, lam=0.0)
        self.assertAlmostEqual(beta[0], 2.0, places=9)  # intercept
        self.assertAlmostEqual(beta[1], 3.0, places=9)  # slope

    def test_lam_zero_equals_ols_two_features(self):
        # 3 points, 2 features + intercept => exactly determined.
        x = [[1.0, 0.0], [0.0, 1.0], [1.0, 1.0]]
        # y = 1 + 2*x1 - 1*x2
        y = [3.0, 0.0, 2.0]
        beta = ridge_fit(x, y, lam=0.0)
        for got, exp in zip(beta, [1.0, 2.0, -1.0]):
            self.assertAlmostEqual(got, exp, places=9)

    def test_coefficients_shrink_as_lambda_grows(self):
        x, y, _ = _make_synthetic()
        prev_norm = None
        for lam in [0.0, 1.0, 10.0, 100.0, 1000.0]:
            beta = ridge_fit(x, y, lam)
            norm = math.sqrt(sum(c * c for c in beta[1:]))  # intercept unpenalized
            if prev_norm is not None:
                self.assertLess(norm, prev_norm + 1e-9,
                                f"coef norm did not shrink at lam={lam}")
            prev_norm = norm
        # Very large lambda drives the (penalized) coefficients near zero.
        self.assertLess(prev_norm, 0.5)

    def test_huge_lambda_intercept_survives(self):
        # The intercept column is unpenalized: with lam -> inf the fit
        # collapses to roughly the mean of y, not to zero.
        x, y, _ = _make_synthetic()
        beta = ridge_fit(x, y, 1e9)
        mean_y = sum(y) / len(y)
        self.assertAlmostEqual(beta[0], mean_y, delta=0.05)


class TestLoocv(unittest.TestCase):
    def test_loocv_error_finite_positive(self):
        x, y, _ = _make_synthetic()
        for lam in [0.01, 0.1, 1.0, 10.0, 100.0]:
            err = loocv_error(x, y, lam)
            self.assertTrue(math.isfinite(err), f"err not finite at lam={lam}")
            self.assertGreater(err, 0.0, f"err not positive at lam={lam}")

    def test_loocv_error_grows_with_overshrinkage(self):
        # With strong signal and N=60, heavy shrinkage must hurt CV error.
        x, y, _ = _make_synthetic()
        self.assertLess(loocv_error(x, y, 0.1), loocv_error(x, y, 30.0))

    def test_ridge_with_loocv_recovers_planted_coefficients(self):
        x, y, full_beta = _make_synthetic(seed=42, n=60, sigma=0.5)
        lambdas = [0.01, 0.1, 0.3, 1.0, 3.0, 10.0, 30.0]
        beta, lam = ridge_with_loocv(x, y, lambdas)
        self.assertIn(lam, lambdas)
        # Sensible lambda: signal is strong, so CV must not pick heavy shrinkage.
        self.assertLessEqual(lam, 1.0)
        self.assertEqual(len(beta), len(full_beta))
        for got, exp in zip(beta, full_beta):
            self.assertAlmostEqual(got, exp, delta=0.5)

    def test_ridge_with_loocv_skips_singular_lambdas(self):
        # Duplicate feature columns make lam=0 singular; LOOCV must skip it
        # and still return a usable fit from a positive lambda.
        rng = random.Random(7)
        x = []
        y = []
        for _ in range(20):
            v = rng.gauss(0.0, 1.0)
            x.append([v, v])  # perfectly collinear
            y.append(1.0 + 2.0 * v + rng.gauss(0.0, 0.1))
        beta, lam = ridge_with_loocv(x, y, [0.0, 1.0])
        self.assertEqual(lam, 1.0)
        self.assertEqual(len(beta), 3)


if __name__ == "__main__":
    unittest.main()
