import math

import pandas as pd

from signalscout.stats.signals import disproportionality, flag

CFG = {"min_cases": 3, "evans": {"prr": 2.0, "chi2": 4.0}, "ror_lo": 1.0, "ic025": 0.0, "min_methods": 2}


def test_known_values():
    df = disproportionality(pd.DataFrame({"a": [20], "b": [80], "c": [100], "d": [9800]}))
    r = df.iloc[0]
    assert math.isclose(r.prr, (20 / 100) / (100 / 9900), rel_tol=1e-9)
    assert math.isclose(r.ror, (20 * 9800) / (80 * 100), rel_tol=1e-9)
    assert r.ror_lo > 1 and r.ic025 > 0


def test_zero_cells_do_not_crash():
    df = disproportionality(pd.DataFrame({"a": [5], "b": [0], "c": [0], "d": [100]}))
    assert pd.isna(df.iloc[0].ror)


def test_two_of_three_rule_and_min_count():
    df = flag(disproportionality(pd.DataFrame(
        {"a": [20, 2, 10], "b": [80, 98, 990], "c": [100, 100, 1000], "d": [9800, 9800, 98000]})), CFG)
    assert list(df.is_signal) == [True, False, False]
