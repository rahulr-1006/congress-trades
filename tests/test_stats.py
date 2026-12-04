import math
import random

import pytest

from congress_trades.backtest.stats import holm, ols


def test_holm_matches_hand_computed_step_down():
    # sorted: 0.01*4=0.04, 0.02*3=0.06, 0.03*2=0.06, 0.5*1=0.5 (monotone), input order kept
    assert holm([0.03, 0.01, 0.5, 0.02]) == pytest.approx([0.06, 0.04, 0.5, 0.06])
    assert holm([0.9, 0.8]) == pytest.approx([1.0, 1.0])  # capped at 1, kept monotone
    assert holm([]) == []


def test_recovers_exact_coefficients_without_noise():
    rng = random.Random(0)
    x = [[rng.gauss(0, 1), rng.gauss(0, 1)] for _ in range(50)]
    y = [0.5 + 2.0 * a - 3.0 * b for a, b in x]
    fit = ols(y, x)
    assert fit.coef == pytest.approx([0.5, 2.0, -3.0])
    assert fit.r2 == pytest.approx(1.0)
    assert all(s == pytest.approx(0.0, abs=1e-9) for s in fit.se)


def test_constant_only_white_se_by_hand():
    # mean 2.5, residuals -1.5 -0.5 0.5 1.5, sum u^2 = 5 -> var = 5 / 4^2
    fit = ols([1.0, 2.0, 3.0, 4.0], [[], [], [], []])
    assert fit.coef == pytest.approx([2.5])
    assert fit.se[0] == pytest.approx(math.sqrt(5 / 16))


def test_constant_only_newey_west_lag1_by_hand():
    # Lag-1 autocovariance of residuals: 0.75 - 0.25 + 0.75 = 1.25, Bartlett weight 1/2.
    # meat = 5 + 2 * 0.5 * 1.25 = 6.25 -> var = 6.25 / 16
    fit = ols([1.0, 2.0, 3.0, 4.0], [[], [], [], []], nw_lags=1)
    assert fit.se[0] == pytest.approx(math.sqrt(6.25 / 16))


def test_newey_west_widens_se_for_autocorrelated_noise():
    rng = random.Random(1)
    x, y, e = [], [], 0.0
    for _ in range(400):
        e = 0.9 * e + rng.gauss(0, 1)  # strongly autocorrelated errors
        xi = rng.gauss(0, 1)
        x.append([xi])
        y.append(1.0 + 0.5 * xi + e)
    assert ols(y, x, nw_lags=20).se[0] > 2 * ols(y, x).se[0]


def test_p_value_and_errors():
    fit = ols([1.0, 2.0, 3.0, 4.0], [[], [], [], []])
    assert 0 < fit.p[0] < 0.01
    with pytest.raises(ValueError, match="singular"):
        ols([1.0, 2.0, 3.0], [[1.0], [1.0], [1.0]])  # x collinear with the intercept
    with pytest.raises(ValueError, match="more observations"):
        ols([1.0, 2.0], [[1.0], [2.0]])
