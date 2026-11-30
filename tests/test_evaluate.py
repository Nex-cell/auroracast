import numpy as np
import pandas as pd
import pytest

from auroracast.baseline import count_storm_events
from auroracast.evaluate import bootstrap_ci, choose_threshold, event_hits, score, storm_event_ids

CFG = {"storm_kp": 5.0, "event_gap_hours": 24, "bootstrap_samples": 500, "seed": 42}
GAP = pd.Timedelta(hours=24)


def kp_series(start, values):
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq="3h", tz="UTC"), dtype=float)


def test_choose_threshold_highest_recall_at_min_precision():
    is_storm = np.array([0, 0, 0, 1, 0, 1, 1, 1], dtype=bool)
    p = np.array([0.1, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8])
    chosen = choose_threshold(is_storm, p, 0.5)
    # threshold 0.4 flags 5 intervals, 4 storms: recall 1.0 at precision 0.8
    assert chosen == {"threshold": 0.4, "recall": 1.0, "precision": 0.8, "rule_met": True}
    assert choose_threshold(is_storm, p, 0.9)["threshold"] == 0.6  # recall 0.75 at precision 1.0


def test_choose_threshold_reports_when_rule_cannot_be_met():
    chosen = choose_threshold(np.array([1, 0, 0, 0], dtype=bool), np.array([0.1, 0.9, 0.8, 0.7]), 0.5)
    assert chosen["rule_met"] is False


def test_storm_events_match_baseline_count():
    values = [6, 5, 1, 1, 1, 1, 1, 1, 1, 1, 1, 6] + [1] * 20 + [7]  # storms at 0h, 3h, 33h, 96h
    kp = kp_series("2024-01-01", values)
    ids = storm_event_ids(kp, 5.0, GAP)
    assert ids.nunique() == count_storm_events(kp, GAP) == 3
    assert list(ids) == [0, 0, 1, 2]


def test_event_hits_and_onsets():
    kp = kp_series("2024-01-01", [6, 6, 1] + [1] * 10 + [6])
    ids = storm_event_ids(kp, 5.0, GAP)  # event 0: two intervals, event 1: one interval
    flagged = pd.Series([False, True], index=ids.index[:2])  # only the 2nd interval of event 0 flagged
    per_event = event_hits(ids, flagged)
    assert list(per_event["hit"]) == [True, False]
    assert list(per_event["onset"]) == [False, False]


def test_bootstrap_ci_brackets_the_rate():
    low, high = bootstrap_ci(np.array([1, 1, 1, 0, 0, 1, 0, 1, 1, 0], dtype=bool), 2000, seed=1)
    assert low < 0.6 < high
    assert bootstrap_ci(np.array([1, 1, 1], dtype=bool), 100, seed=1) == (1.0, 1.0)


def test_score_compares_model_with_both_persistence_variants():
    kp = kp_series("2024-01-01", [2, 3, 6, 6, 2, 1, 1, 1])
    rows = pd.DataFrame({"issue_time": kp.index[2:], "target": kp.iloc[2:].to_numpy()})
    perfect = rows["target"].to_numpy()
    p_storm = (perfect >= 5).astype(float)
    out = score(rows, perfect, p_storm, 0.5, kp, [2024, 2024], CFG)
    assert out["model_mae"] == 0 and out["model_recall"] == 1 and out["model_precision"] == 1
    assert out["lag1_mae"] == pytest.approx(np.mean([3, 0, 4, 1, 0, 0]))
    assert out["events"] == 1 and out["model_event_onsets"] == 1
    assert out["lag1_event_hits"] == 1 and out["lag1_event_onsets"] == 0  # persistence only catches the 2nd interval
    assert out["lag2_event_hits"] == 0
