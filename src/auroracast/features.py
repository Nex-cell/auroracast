"""Shared feature code for history (OMNI backfill) and live runs (RTSW): one module, one set of rules.

Issue time t = start of each Kp interval (00, 03, ..., 21 UTC). Every feature for t uses only data
that was available before t (leakage rules 2 and 3):

* Solar wind. Both sources are aligned on the time a minute was **measured at L1**. OMNI is
  time-shifted to the bow shock, so it is shifted back by its own `timeshift_s`; RTSW time tags
  already are L1 measurement times, from the active spacecraft only. Windows cover the minutes
  measured in [t - margin - w, t - margin). Because the wind still needs ~30-90 min to reach Earth,
  these windows contain the physical lead time without using anything from after t (rule 5).
* Kp. `kp_known_at` returns what was published at t: for intervals observed live, the latest
  revision with seen_at < t; for history, the stored (definitive) value once the interval is
  `visible_after_start_hours` old. The nowcast-vs-definitive difference is the known skew (rule 4).

Usage:
    python -m auroracast.features                              # live: last 24 h of issue times from RTSW
    python -m auroracast.features --backfill omni 1998 2026    # history, year by year
    python -m auroracast.features --backfill rtsw 2026 2026    # RTSW period, for skew comparisons
"""

import argparse
import logging
from datetime import datetime, timezone

import numpy as np
import pandas as pd
import psycopg

from auroracast.config import load_config
from auroracast.db import connect, ensure_schema

log = logging.getLogger(__name__)

FEATURE_VERSION = 1
INTERVAL = pd.Timedelta(hours=3)
WINDOWS_MIN = (60, 180)

# name -> (minute column, statistic); computed for every window, suffixed with _<w>m
WIND_STATS = {
    "v_mean": ("speed", "mean"),
    "v_max": ("speed", "max"),
    "n_mean": ("density", "mean"),
    "bz_mean": ("bz", "mean"),
    "bz_min": ("bz", "min"),
    "bt_mean": ("bt", "mean"),
    "ey_mean": ("ey", "mean"),
    "ey_max": ("ey", "max"),
}
WIND_EXTRA = ("bz_south_frac", "cov_plasma", "cov_imf")
KP_COLUMNS = ("kp_last", "kp_last_age_h", "kp_max_24h", "kp_mean_24h")
TIME_COLUMNS = ("ut_sin", "ut_cos", "doy_sin", "doy_cos")

WIND_COLUMNS = tuple(f"{name}_{w}m" for w in WINDOWS_MIN for name in (*WIND_STATS, *WIND_EXTRA))
FEATURE_COLUMNS = (*WIND_COLUMNS, *KP_COLUMNS, *TIME_COLUMNS)

MINUTE_COLUMNS = ["speed", "density", "bz", "bt", "ey"]


# --- settings ---------------------------------------------------------------------------------

def settings(cfg: dict | None = None) -> dict:
    """Typed settings from config/features.yaml."""
    cfg = cfg or load_config("features.yaml")
    sw, kp = cfg["solar_wind"], cfg["kp"]
    return {
        "margin": pd.Timedelta(minutes=sw["availability_margin_minutes"]),
        "min_coverage": float(sw["min_coverage"]),
        "bz_south": float(sw["bz_south_threshold_nt"]),
        "revisions_from": pd.Timestamp(kp["revisions_valid_from"]).tz_convert("UTC"),
        "visible_after": pd.Timedelta(hours=kp["visible_after_start_hours"]),
        "kp_history": pd.Timedelta(hours=kp["history_hours"]),
    }


def issue_times(start, end) -> pd.DatetimeIndex:
    """All issue times t on the 3-hour grid with start <= t <= end (UTC)."""
    first = pd.Timestamp(start).tz_convert("UTC").ceil("3h")
    return pd.date_range(first, pd.Timestamp(end).tz_convert("UTC"), freq=INTERVAL)


# --- solar wind: one minute frame for both sources --------------------------------------------

def _finish_minutes(frame: pd.DataFrame) -> pd.DataFrame:
    frame = frame.copy()
    frame["ey"] = -frame["speed"] * frame["bz"] * 1e-3  # km/s * nT -> mV/m
    return frame[MINUTE_COLUMNS].sort_index()


def omni_to_minutes(omni: pd.DataFrame) -> pd.DataFrame:
    """OMNI rows (time_tag at the bow shock, timeshift_s) -> minutes indexed by L1 measurement time.

    Rows without a timeshift cannot be placed in measurement time and are dropped.
    """
    omni = omni.dropna(subset=["timeshift_s"])
    shift = pd.to_timedelta(omni["timeshift_s"].to_numpy(dtype=float), unit="s")
    measured = pd.DatetimeIndex(omni["time_tag"]) - shift
    frame = pd.DataFrame({
        "speed": omni["flow_speed"].to_numpy(dtype=float),
        "density": omni["density"].to_numpy(dtype=float),
        "bz": omni["bz_gsm"].to_numpy(dtype=float),
        "bt": omni["bt"].to_numpy(dtype=float),
    }, index=measured.rename("measured_at"))
    return _finish_minutes(frame)


def rtsw_to_minutes(wind: pd.DataFrame, mag: pd.DataFrame) -> pd.DataFrame:
    """Active-spacecraft RTSW rows (already filtered) -> minutes indexed by L1 measurement time.

    Time tags are floored to the minute; if several active rows fall in one minute they are averaged.
    """
    def per_minute(df: pd.DataFrame, cols: dict) -> pd.DataFrame:
        df = df.rename(columns=cols)
        df["minute"] = pd.DatetimeIndex(df["time_tag"]).floor("min")
        return df.groupby("minute")[list(cols.values())].mean()

    w = per_minute(wind, {"proton_speed": "speed", "proton_density": "density"})
    m = per_minute(mag, {"bz_gsm": "bz", "bt": "bt"})
    frame = w.join(m, how="outer").astype(float)
    frame.index.name = "measured_at"
    return _finish_minutes(frame)


def wind_features(minutes: pd.DataFrame, t: pd.Timestamp, s: dict) -> dict:
    """Window statistics over minutes measured in [t - margin - w, t - margin), for each window w."""
    end = t - s["margin"]
    idx = minutes.index
    out = {}
    for w in WINDOWS_MIN:
        start = end - pd.Timedelta(minutes=w)
        window = minutes.iloc[idx.searchsorted(start, side="left"): idx.searchsorted(end, side="left")]
        need = s["min_coverage"] * w
        values = {col: window[col].to_numpy(dtype=float) for col in MINUTE_COLUMNS}
        valid = {col: v[~np.isnan(v)] for col, v in values.items()}
        for name, (col, stat) in WIND_STATS.items():
            v = valid[col]
            out[f"{name}_{w}m"] = float(getattr(np, stat)(v)) if len(v) >= need and len(v) else np.nan
        bz = valid["bz"]
        out[f"bz_south_frac_{w}m"] = float(np.mean(bz < s["bz_south"])) if len(bz) >= need and len(bz) else np.nan
        out[f"cov_plasma_{w}m"] = min(len(valid["speed"]) / w, 1.0)
        out[f"cov_imf_{w}m"] = min(len(bz) / w, 1.0)
    return out


# --- Kp: what was published at t ---------------------------------------------------------------

def kp_known_at(t: pd.Timestamp, kp: pd.Series, revisions: pd.DataFrame, s: dict,
                since: pd.Timestamp | None = None) -> pd.Series:
    """Kp values published before t, indexed by interval start (leakage rule 3, editorial point E2).

    kp:        latest stored value per interval (Series indexed by sorted interval_start).
    revisions: kp_revisions rows (interval_start, seen_at, kp).
    Intervals starting before revisions_from use the fixed rule start + visible_after <= t, with the
    stored value. Later intervals use the latest revision with seen_at < t, so a value revised after t
    is reported as it was known at t. `since` limits the result to intervals starting at or after it.
    """
    starts = kp.index
    lo = 0 if since is None else starts.searchsorted(since, side="left")
    hi = min(starts.searchsorted(s["revisions_from"], side="left"),
             starts.searchsorted(t - s["visible_after"], side="right"))
    history = kp.iloc[lo:hi] if hi > lo else kp.iloc[0:0]

    if t <= s["revisions_from"] or revisions.empty:
        return history.astype(float)
    r = revisions[(revisions["seen_at"] < t) & (revisions["interval_start"] >= s["revisions_from"])]
    if since is not None:
        r = r[r["interval_start"] >= since]
    live = r.sort_values("seen_at").groupby("interval_start")["kp"].last()
    if live.empty:
        return history.astype(float)
    return pd.concat([history, live]).sort_index().astype(float)


def kp_features(t: pd.Timestamp, kp: pd.Series, revisions: pd.DataFrame, s: dict) -> dict:
    known = kp_known_at(t, kp, revisions, s, since=t - s["kp_history"])
    if known.empty:
        return dict.fromkeys(KP_COLUMNS, np.nan)
    return {
        "kp_last": float(known.iloc[-1]),
        "kp_last_age_h": (t - known.index[-1]) / pd.Timedelta(hours=1),
        "kp_max_24h": float(known.max()),
        "kp_mean_24h": float(known.mean()),
    }


def time_features(t: pd.Timestamp) -> dict:
    ut = 2 * np.pi * (t.hour + t.minute / 60) / 24
    doy = 2 * np.pi * (t.day_of_year - 1) / 365.25
    return {"ut_sin": np.sin(ut), "ut_cos": np.cos(ut), "doy_sin": np.sin(doy), "doy_cos": np.cos(doy)}


def build_features(times: pd.DatetimeIndex, minutes: pd.DataFrame, kp: pd.Series,
                   revisions: pd.DataFrame, s: dict) -> pd.DataFrame:
    """Feature rows for the given issue times. Times without any solar-wind data are left out."""
    rows = []
    for t in times:
        wind = wind_features(minutes, t, s)
        if wind["cov_plasma_180m"] == 0 and wind["cov_imf_180m"] == 0:
            continue
        rows.append({"issue_time": t, **wind, **kp_features(t, kp, revisions, s), **time_features(t)})
    return pd.DataFrame(rows, columns=["issue_time", *FEATURE_COLUMNS])


# --- database ----------------------------------------------------------------------------------

def _frame(conn: psycopg.Connection, sql: str, params: tuple) -> pd.DataFrame:
    with conn.cursor() as cur:
        cur.execute(sql, params)
        cols = [d.name for d in cur.description]
        return pd.DataFrame(cur.fetchall(), columns=cols)


def _utc(series: pd.Series) -> pd.Series:
    return pd.to_datetime(series, utc=True)


def load_minutes(conn: psycopg.Connection, source: str, times: pd.DatetimeIndex, s: dict) -> pd.DataFrame:
    """Solar-wind minutes measured in the span needed for these issue times."""
    start = times[0] - s["margin"] - pd.Timedelta(minutes=max(WINDOWS_MIN))
    end = times[-1]
    if source == "omni":
        # time_tag = measurement time + shift, so read up to 3 h past the last issue time
        df = _frame(conn, "SELECT time_tag, timeshift_s, flow_speed, density, bz_gsm, bt FROM omni_1min "
                          "WHERE time_tag >= %s AND time_tag < %s ORDER BY time_tag",
                    (start, end + pd.Timedelta(hours=3)))
        if df.empty:
            return pd.DataFrame(columns=MINUTE_COLUMNS, index=pd.DatetimeIndex([], tz="UTC"))
        df["time_tag"] = _utc(df["time_tag"])
        return omni_to_minutes(df)
    wind = _frame(conn, "SELECT time_tag, proton_speed, proton_density FROM raw_rtsw_wind "
                        "WHERE active AND time_tag >= %s AND time_tag < %s", (start, end))
    mag = _frame(conn, "SELECT time_tag, bz_gsm, bt FROM raw_rtsw_mag "
                       "WHERE active AND time_tag >= %s AND time_tag < %s", (start, end))
    for df in (wind, mag):
        df["time_tag"] = _utc(df["time_tag"])
    return rtsw_to_minutes(wind, mag)


def load_kp(conn: psycopg.Connection, times: pd.DatetimeIndex, s: dict) -> tuple[pd.Series, pd.DataFrame]:
    start, end = times[0] - s["kp_history"] - INTERVAL, times[-1]
    kp = _frame(conn, "SELECT interval_start, kp FROM kp WHERE interval_start >= %s AND interval_start < %s "
                      "ORDER BY interval_start", (start, end))
    rev = _frame(conn, "SELECT interval_start, seen_at, kp FROM kp_revisions "
                       "WHERE interval_start >= %s AND interval_start < %s AND seen_at < %s", (start, end, end))
    kp_series = pd.Series(kp["kp"].to_numpy(dtype=float), index=pd.DatetimeIndex(_utc(kp["interval_start"])))
    rev = pd.DataFrame({"interval_start": _utc(rev["interval_start"]), "seen_at": _utc(rev["seen_at"]),
                        "kp": rev["kp"].astype(float)})
    return kp_series, rev


def upsert(conn: psycopg.Connection, rows: pd.DataFrame, wind_source: str) -> int:
    if rows.empty:
        return 0
    cols = ["issue_time", "wind_source", "feature_version", *FEATURE_COLUMNS]
    updates = ", ".join(f"{c} = EXCLUDED.{c}" for c in cols[2:])
    sql = (f"INSERT INTO features ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) "
           f"ON CONFLICT (issue_time, wind_source) DO UPDATE SET {updates}, computed_at = now()")
    values = rows.astype(object).where(rows.notna(), None)
    params = [(r["issue_time"].to_pydatetime(), wind_source, FEATURE_VERSION, *(r[c] for c in FEATURE_COLUMNS))
              for _, r in values.iterrows()]
    with conn.cursor() as cur:
        cur.executemany(sql, params)
    conn.commit()
    return len(params)


def compute(conn: psycopg.Connection, source: str, times: pd.DatetimeIndex, s: dict) -> int:
    if len(times) == 0:
        return 0
    minutes = load_minutes(conn, source, times, s)
    kp, rev = load_kp(conn, times, s)
    return upsert(conn, build_features(times, minutes, kp, rev, s), source)


# --- pipelines ---------------------------------------------------------------------------------

def run_once(cfg: dict | None = None, now: datetime | None = None, lookback_hours: int = 24) -> int:
    """Live: (re)compute RTSW features for the issue times of the last `lookback_hours`."""
    s = settings(cfg)
    now = pd.Timestamp(now or datetime.now(timezone.utc))
    times = issue_times(now - pd.Timedelta(hours=lookback_hours), now)
    with connect() as conn:
        n = compute(conn, "rtsw", times, s)
    log.info("features live: %d rows for %s .. %s", n, times[0] if len(times) else None,
             times[-1] if len(times) else None)
    return n


def backfill(source: str, first_year: int, last_year: int, cfg: dict | None = None) -> int:
    """History in yearly chunks; one load and one commit per year."""
    s = settings(cfg)
    now = pd.Timestamp.now(tz="UTC")
    total = 0
    with connect() as conn:
        for year in range(first_year, last_year + 1):
            start = pd.Timestamp(year=year, month=1, day=1, tz="UTC")
            end = min(pd.Timestamp(year=year, month=12, day=31, hour=21, tz="UTC"), now)
            if start > now:
                break
            n = compute(conn, source, issue_times(start, end), s)
            total += n
            log.info("features backfill %s %d: %d rows", source, year, n)
    return total


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--backfill", nargs=3, metavar=("SOURCE", "FIRST_YEAR", "LAST_YEAR"),
                        help="compute history: SOURCE is omni or rtsw, years inclusive")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")

    with connect() as conn:
        ensure_schema(conn)
    if args.backfill:
        source, first, last = args.backfill
        if source not in ("omni", "rtsw"):
            parser.error("SOURCE must be omni or rtsw")
        backfill(source, int(first), int(last))
    else:
        run_once()


if __name__ == "__main__":
    main()
