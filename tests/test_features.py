import re
from pathlib import Path

import numpy as np
import pandas as pd
import pytest

from auroracast import features as F

T = pd.Timestamp("2024-05-10T21:00:00Z")  # an issue time

CFG = {
    "solar_wind": {"availability_margin_minutes": 5, "min_coverage": 0.5, "bz_south_threshold_nt": -5.0},
    "kp": {"revisions_valid_from": "2026-11-01T00:00:00Z", "visible_after_start_hours": 1.5, "history_hours": 24},
}
S = F.settings(CFG)


def minutes(start, end, speed=400.0, density=5.0, bz=-2.0, bt=6.0):
    idx = pd.date_range(start, end, freq="min", inclusive="left", name="measured_at")
    frame = pd.DataFrame({"speed": speed, "density": density, "bz": bz, "bt": bt}, index=idx)
    return F._finish_minutes(frame)


def kp_series(start, values):
    return pd.Series(values, index=pd.date_range(start, periods=len(values), freq="3h"), dtype=float)


NO_REVISIONS = pd.DataFrame({"interval_start": pd.to_datetime([], utc=True),
                             "seen_at": pd.to_datetime([], utc=True), "kp": []})


# --- schema and grid ---

def test_sql_schema_matches_feature_columns():
    sql = (Path(F.__file__).parent / "sql" / "004_features.sql").read_text()
    declared = set(re.findall(r"^\s+(\w+)\s+DOUBLE PRECISION", sql, flags=re.M))
    assert declared == set(F.FEATURE_COLUMNS)


def test_issue_times_on_three_hour_grid():
    times = F.issue_times(pd.Timestamp("2026-11-30T01:10Z"), pd.Timestamp("2026-11-30T09:00Z"))
    assert list(times.hour) == [3, 6, 9]


# --- solar wind ---

def test_ey_units_and_sign():
    m = minutes(T - pd.Timedelta(hours=1), T, speed=500.0, bz=-10.0)
    assert m["ey"].iloc[0] == pytest.approx(5.0)  # -500 km/s * -10 nT = 5 mV/m


def test_window_statistics_and_south_fraction():
    m = minutes(T - pd.Timedelta(hours=4), T, bz=-2.0)
    m.loc[T - pd.Timedelta(minutes=35): T - pd.Timedelta(minutes=6), "bz"] = -8.0  # 30 strongly southward minutes
    f = F.wind_features(m, T, S)
    assert f["v_mean_60m"] == pytest.approx(400.0)
    assert f["bz_min_60m"] == pytest.approx(-8.0)
    assert f["bz_south_frac_60m"] == pytest.approx(0.5)
    assert f["cov_imf_60m"] == pytest.approx(1.0)


def test_no_leakage_from_data_at_or_after_cutoff():
    m = minutes(T - pd.Timedelta(hours=4), T + pd.Timedelta(hours=2))
    before = F.wind_features(m, T, S)
    late = m.index >= T - S["margin"]
    m.loc[late, ["speed", "density", "bz", "bt", "ey"]] = [2000.0, 99.0, -50.0, 60.0, 100.0]
    assert F.wind_features(m, T, S) == before


def test_low_coverage_gives_nan_but_reports_coverage():
    m = minutes(T - pd.Timedelta(hours=4), T)
    m.loc[T - pd.Timedelta(minutes=50): T, "speed"] = np.nan  # only ~15 of 60 minutes left
    m = F._finish_minutes(m)  # recompute ey, which needs speed
    f = F.wind_features(m, T, S)
    assert np.isnan(f["v_mean_60m"]) and np.isnan(f["ey_mean_60m"])
    assert f["cov_plasma_60m"] == pytest.approx(15 / 60)
    assert not np.isnan(f["bz_mean_60m"])  # IMF still fully covered


def test_omni_and_rtsw_align_on_l1_measurement_time():
    """The same L1 minutes give identical features, whichever source they come from (rule 5)."""
    measured = pd.date_range(T - pd.Timedelta(hours=4), T, freq="min", inclusive="left")
    rng = np.random.default_rng(0)
    speed, density = rng.uniform(300, 700, len(measured)), rng.uniform(1, 20, len(measured))
    bz, bt = rng.uniform(-15, 5, len(measured)), rng.uniform(2, 20, len(measured))
    shift_s = (1.45e6 / speed).round()  # OMNI shift to the bow shock, varies with speed
    omni = pd.DataFrame({"time_tag": measured + pd.to_timedelta(shift_s, unit="s"), "timeshift_s": shift_s,
                         "flow_speed": speed, "density": density, "bz_gsm": bz, "bt": bt})
    wind = pd.DataFrame({"time_tag": measured + pd.Timedelta(seconds=4),  # RTSW tags are not whole minutes
                         "proton_speed": speed, "proton_density": density})
    mag = pd.DataFrame({"time_tag": measured, "bz_gsm": bz, "bt": bt})

    from_omni = F.wind_features(F.omni_to_minutes(omni), T, S)
    from_rtsw = F.wind_features(F.rtsw_to_minutes(wind, mag), T, S)
    assert from_omni == pytest.approx(from_rtsw)


# --- Kp known at t (E2) ---

def test_history_rule_publishes_interval_after_fixed_delay():
    kp = kp_series("2024-05-10T12:00Z", [3.0, 4.0, 8.333])  # 12, 15, 18 UTC
    assert list(F.kp_known_at(T, kp, NO_REVISIONS, S)) == [3.0, 4.0, 8.333]  # 18 UTC visible at 19:30
    early = pd.Timestamp("2024-05-10T19:00Z")
    assert list(F.kp_known_at(early, kp, NO_REVISIONS, S)) == [3.0, 4.0]  # 18 UTC not yet visible


def test_history_never_sees_the_target_interval():
    kp = kp_series("2024-05-10T12:00Z", [3.0, 4.0, 5.0, 9.0])  # last one is [T, T+3h)
    assert F.kp_known_at(T, kp, NO_REVISIONS, S).index.max() < T


def test_revisions_rule_uses_latest_value_seen_before_t():
    t = pd.Timestamp("2026-11-20T21:00Z")
    start = pd.Timestamp("2026-11-20T18:00Z")
    kp = kp_series(start, [5.0])  # value stored today, after later revisions
    rev = pd.DataFrame({
        "interval_start": [start] * 3,
        "seen_at": [start + pd.Timedelta(minutes=77), start + pd.Timedelta(minutes=137), t],
        "kp": [3.333, 4.0, 5.0],
    })
    assert F.kp_known_at(t, kp, rev, S).to_dict() == {start: 4.0}  # seen_at == t is not before t
    assert F.kp_known_at(start + pd.Timedelta(minutes=60), kp, rev, S).empty  # nothing seen yet


def test_intervals_before_revisions_from_ignore_late_revisions():
    """Backfilled intervals re-seen by the first live poll must not look unpublished."""
    t = pd.Timestamp("2026-10-20T12:00Z")
    start = pd.Timestamp("2026-10-20T06:00Z")
    rev = pd.DataFrame({"interval_start": [start], "seen_at": [pd.Timestamp("2026-10-31T15:00Z")], "kp": [2.0]})
    assert F.kp_known_at(t, kp_series(start, [2.0]), rev, S).to_dict() == {start: 2.0}


def test_kp_features():
    kp = kp_series(T - pd.Timedelta(hours=27), [9.0, 1.0, 2.0, 3.0, 4.0, 5.0, 6.0, 2.0, 1.0])
    f = F.kp_features(T, kp, NO_REVISIONS, S)
    assert f["kp_last"] == 1.0 and f["kp_last_age_h"] == 3.0
    assert f["kp_max_24h"] == 6.0  # the 9.0 is 27 h old and outside the 24h window


def test_build_features_skips_times_without_wind():
    m = minutes(T - pd.Timedelta(hours=4), T)
    times = pd.DatetimeIndex([T, T + pd.Timedelta(days=2)])
    rows = F.build_features(times, m, kp_series(T - pd.Timedelta(hours=6), [2.0, 3.0]), NO_REVISIONS, S)
    assert list(rows["issue_time"]) == [T]
    assert list(rows.columns) == ["issue_time", *F.FEATURE_COLUMNS]
