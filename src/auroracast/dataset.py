"""Point-in-time training data: OMNI features joined with the label, split out of time.

The label is the stored (definitive) Kp of [t, t+3h). It is joined here, at training time, and never
stored in the feature table. Splits are by year, never random (leakage rule 1).
"""

import pandas as pd
import psycopg

from auroracast.features import FEATURE_COLUMNS, FEATURE_VERSION

SPLITS = ("train", "validation", "test")


def load_dataset(conn: psycopg.Connection, wind_source: str = "omni") -> pd.DataFrame:
    cols = ", ".join(f"f.{c}" for c in FEATURE_COLUMNS)
    sql = (f"SELECT f.issue_time, {cols}, k.kp AS target FROM features f "
           "JOIN kp k ON k.interval_start = f.issue_time "
           "WHERE f.wind_source = %s AND f.feature_version = %s ORDER BY f.issue_time")
    with conn.cursor() as cur:
        cur.execute(sql, (wind_source, FEATURE_VERSION))
        frame = pd.DataFrame(cur.fetchall(), columns=[d.name for d in cur.description])
    frame["issue_time"] = pd.to_datetime(frame["issue_time"], utc=True)
    numeric = [*FEATURE_COLUMNS, "target"]
    frame[numeric] = frame[numeric].astype(float)
    return frame


def load_kp_series(conn: psycopg.Connection) -> pd.Series:
    """All stored Kp values, indexed by interval start; used for persistence and storm events."""
    with conn.cursor() as cur:
        cur.execute("SELECT interval_start, kp FROM kp ORDER BY interval_start")
        rows = cur.fetchall()
    index = pd.DatetimeIndex(pd.to_datetime([r[0] for r in rows], utc=True))
    return pd.Series([float(r[1]) for r in rows], index=index, name="kp")


def year_span(years: list[int]) -> tuple[pd.Timestamp, pd.Timestamp]:
    first, last = years
    return pd.Timestamp(year=first, month=1, day=1, tz="UTC"), pd.Timestamp(year=last + 1, month=1, day=1, tz="UTC")


def split(frame: pd.DataFrame, cfg: dict) -> dict[str, pd.DataFrame]:
    """Out-of-time split by year; the last `purge_hours` before the end of train and validation are dropped."""
    purge = pd.Timedelta(hours=cfg["split"]["purge_hours"])
    parts = {}
    for name in SPLITS:
        start, end = year_span(cfg["split"][name])
        if name != "test":
            end = end - purge
        parts[name] = frame[(frame["issue_time"] >= start) & (frame["issue_time"] < end)]
    return parts


def features_of(frame: pd.DataFrame) -> pd.DataFrame:
    return frame[list(FEATURE_COLUMNS)].astype(float)
