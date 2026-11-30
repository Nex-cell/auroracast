import lightgbm as lgb
import numpy as np
import pandas as pd

from auroracast.dataset import split
from auroracast.features import FEATURE_COLUMNS
from auroracast.model import KpForecaster

CFG = {"split": {"train": [2018, 2019], "validation": [2020, 2020], "test": [2021, 2021], "purge_hours": 24}}


def test_split_is_out_of_time_with_purge():
    times = pd.date_range("2018-01-01", "2021-12-31 21:00", freq="3h", tz="UTC")
    parts = split(pd.DataFrame({"issue_time": times}), CFG)
    train, val, test = (parts[k]["issue_time"] for k in ("train", "validation", "test"))
    assert train.max() < pd.Timestamp("2019-12-31", tz="UTC")  # last 24h of 2019 purged
    assert val.min() == pd.Timestamp("2020-01-01", tz="UTC")
    assert val.max() < pd.Timestamp("2020-12-31", tz="UTC")
    assert test.min() == pd.Timestamp("2021-01-01", tz="UTC") and test.max().year == 2021
    assert len(set(train) & set(val)) == len(set(val) & set(test)) == 0


def test_forecaster_output():
    rng = np.random.default_rng(0)
    X = pd.DataFrame(rng.normal(size=(200, len(FEATURE_COLUMNS))), columns=list(FEATURE_COLUMNS))
    y = np.clip(3 + 3 * X.iloc[:, 0], 0, 12)  # some targets above 9 to check clipping
    reg = lgb.LGBMRegressor(n_estimators=20, verbose=-1).fit(X, y)
    clf = lgb.LGBMClassifier(n_estimators=20, verbose=-1).fit(X, y >= 5)
    out = KpForecaster(reg, clf, 0.5, FEATURE_COLUMNS).predict(None, X.assign(extra=1.0))
    assert list(out.columns) == ["kp_pred", "p_storm", "storm"]
    assert out["kp_pred"].between(0, 9).all()
    assert (out["storm"] == (out["p_storm"] >= 0.5)).all()
