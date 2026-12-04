"""OLS with Newey-West (HAC) standard errors, stdlib only.

Used to regress calendar-time portfolio returns on factor returns. The intercept is the
portfolio's alpha. Daily portfolio returns built from overlapping holding windows are
autocorrelated by construction, so plain OLS standard errors would overstate significance.
Newey-West with lag >= the holding period corrects for that.

Sizes are tiny (a few thousand rows × 5 columns), so plain Python lists are fast enough and
keep the core free of numpy.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

Matrix = list[list[float]]


@dataclass(frozen=True)
class Fit:
    coef: list[float]  # coef[0] is the intercept
    se: list[float]
    n: int
    r2: float

    @property
    def t(self) -> list[float]:
        return [c / s if s > 0 else 0.0 for c, s in zip(self.coef, self.se, strict=True)]

    @property
    def p(self) -> list[float]:
        """Two-sided p-values under the normal approximation (fine for n in the hundreds+)."""
        return [math.erfc(abs(t) / math.sqrt(2)) for t in self.t]


def holm(pvals: Sequence[float]) -> list[float]:
    """Holm-Bonferroni adjusted p-values, returned in the input order.

    Controls the family-wise error rate across a grid of tests (horizons × timings × legs),
    without assuming independence. Uniformly more powerful than plain Bonferroni.
    """
    m = len(pvals)
    order = sorted(range(m), key=lambda i: pvals[i])
    adjusted = [0.0] * m
    running = 0.0
    for rank, i in enumerate(order):
        running = max(running, min(1.0, (m - rank) * pvals[i]))  # monotone step-down
        adjusted[i] = running
    return adjusted


def _invert(a: Matrix) -> Matrix:
    """Gauss-Jordan inverse with partial pivoting."""
    k = len(a)
    m = [row[:] + [1.0 if i == j else 0.0 for j in range(k)] for i, row in enumerate(a)]
    for col in range(k):
        pivot = max(range(col, k), key=lambda r: abs(m[r][col]))
        if abs(m[pivot][col]) < 1e-14:
            raise ValueError("singular design matrix (collinear or constant regressors)")
        m[col], m[pivot] = m[pivot], m[col]
        p = m[col][col]
        m[col] = [v / p for v in m[col]]
        for r in range(k):
            if r != col and m[r][col] != 0.0:
                f = m[r][col]
                m[r] = [rv - f * cv for rv, cv in zip(m[r], m[col], strict=True)]
    return [row[k:] for row in m]


def _matmul(a: Matrix, b: Matrix) -> Matrix:
    cols = list(zip(*b, strict=True))
    return [[sum(x * y for x, y in zip(row, col, strict=True)) for col in cols] for row in a]


def ols(y: Sequence[float], x: Sequence[Sequence[float]], nw_lags: int = 0) -> Fit:
    """Regress ``y`` on ``x`` plus an intercept.

    ``x`` holds one row of regressors per observation, without the constant. ``nw_lags=0``
    gives White heteroskedasticity-robust SEs; ``nw_lags=L`` adds Bartlett-weighted
    autocovariances up to lag L (Newey & West 1987). No small-sample df correction.
    """
    n = len(y)
    rows = [[1.0, *map(float, r)] for r in x]
    if len(rows) != n:
        raise ValueError("y and x have different lengths")
    k = len(rows[0]) if rows else 0
    if n <= k:
        raise ValueError(f"need more observations ({n}) than parameters ({k})")

    xtx = [[sum(r[i] * r[j] for r in rows) for j in range(k)] for i in range(k)]
    xtx_inv = _invert(xtx)
    xty = [sum(r[i] * yi for r, yi in zip(rows, y, strict=True)) for i in range(k)]
    beta = [sum(xtx_inv[i][j] * xty[j] for j in range(k)) for i in range(k)]
    resid = [yi - sum(b * v for b, v in zip(beta, r, strict=True))
             for r, yi in zip(rows, y, strict=True)]

    # Score vectors g_t = x_t * u_t; the HAC "meat" is a weighted sum of their autocovariances.
    g = [[v * u for v in r] for r, u in zip(rows, resid, strict=True)]
    meat = [[sum(gt[i] * gt[j] for gt in g) for j in range(k)] for i in range(k)]
    for lag in range(1, min(nw_lags, n - 1) + 1):
        w = 1 - lag / (nw_lags + 1)
        for i in range(k):
            for j in range(k):
                gamma = sum(g[t][i] * g[t - lag][j] for t in range(lag, n))
                gamma_t = sum(g[t - lag][i] * g[t][j] for t in range(lag, n))
                meat[i][j] += w * (gamma + gamma_t)
    cov = _matmul(_matmul(xtx_inv, meat), xtx_inv)
    se = [math.sqrt(max(cov[i][i], 0.0)) for i in range(k)]

    mean_y = sum(y) / n
    sst = sum((yi - mean_y) ** 2 for yi in y)
    ssr = sum(u * u for u in resid)
    r2 = 1 - ssr / sst if sst > 0 else 0.0
    return Fit(beta, se, n, r2)
