"""Pure-stdlib ridge regression with LOOCV lambda selection.

The design matrix is tiny (meetings x attendees, both < 100), so plain
Gaussian elimination is plenty. The intercept column is not penalized.
"""

from __future__ import annotations


def solve(a: list[list[float]], b: list[float]) -> list[float]:
    """Solve a @ x = b via Gaussian elimination with partial pivoting."""
    n = len(a)
    m = [row[:] + [b[i]] for i, row in enumerate(a)]
    for col in range(n):
        piv = max(range(col, n), key=lambda r: abs(m[r][col]))
        if abs(m[piv][col]) < 1e-12:
            raise ValueError("singular matrix")
        m[col], m[piv] = m[piv], m[col]
        for r in range(n):
            if r != col and m[r][col] != 0.0:
                f = m[r][col] / m[col][col]
                for c in range(col, n + 1):
                    m[r][c] -= f * m[col][c]
    return [m[i][n] / m[i][i] for i in range(n)]


def _xtx_xty(x: list[list[float]], y: list[float]) -> tuple[list[list[float]], list[float]]:
    p = len(x[0])
    xtx = [[sum(row[i] * row[j] for row in x) for j in range(p)] for i in range(p)]
    xty = [sum(row[i] * y[k] for k, row in enumerate(x)) for i in range(p)]
    return xtx, xty


def ridge_fit(x: list[list[float]], y: list[float], lam: float) -> list[float]:
    """Coefficients for [intercept] + features; x rows are feature vectors
    WITHOUT the intercept column (it is added and left unpenalized)."""
    xa = [[1.0] + row for row in x]
    xtx, xty = _xtx_xty(xa, y)
    for i in range(1, len(xtx)):
        xtx[i][i] += lam
    return solve(xtx, xty)


def loocv_error(x: list[list[float]], y: list[float], lam: float) -> float:
    """Leave-one-out CV error via the hat-matrix shortcut:
    e_i = (y_i - yhat_i) / (1 - h_ii)."""
    xa = [[1.0] + row for row in x]
    p = len(xa[0])
    xtx, xty = _xtx_xty(xa, y)
    for i in range(1, p):
        xtx[i][i] += lam
    # inverse of regularized XtX, column by column
    inv_cols = []
    for j in range(p):
        e = [1.0 if i == j else 0.0 for i in range(p)]
        inv_cols.append(solve(xtx, e))
    inv = [[inv_cols[j][i] for j in range(p)] for i in range(p)]
    beta = [sum(inv[i][j] * xty[j] for j in range(p)) for i in range(p)]

    sse = 0.0
    for k, row in enumerate(xa):
        yhat = sum(beta[i] * row[i] for i in range(p))
        # h_kk = row @ inv @ row
        tmp = [sum(inv[i][j] * row[j] for j in range(p)) for i in range(p)]
        h = sum(row[i] * tmp[i] for i in range(p))
        denom = max(1e-6, 1.0 - h)
        sse += ((y[k] - yhat) / denom) ** 2
    return sse / len(y)


def ridge_with_loocv(
    x: list[list[float]], y: list[float], lambdas: list[float]
) -> tuple[list[float], float]:
    """Pick lambda by LOOCV, return (coefficients, chosen_lambda).

    Raises ValueError if every candidate lambda yields a singular design
    matrix (e.g. lambdas=[0] with exactly collinear attendee columns);
    callers degrade gracefully rather than fit a known-singular system.
    """
    best_lam, best_err = None, float("inf")
    for lam in lambdas:
        try:
            err = loocv_error(x, y, lam)
        except ValueError:
            continue
        if err < best_err:
            best_lam, best_err = lam, err
    if best_lam is None:
        raise ValueError("ridge: no non-singular lambda for this design")
    return ridge_fit(x, y, best_lam), best_lam
